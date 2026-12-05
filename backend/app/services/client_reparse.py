"""Reparse live online/offline catalogs using current resource IDs and production JSON.

Never retries a delete automatically. Persist the delete/upload boundary so a
worker interruption cannot silently restart a destructive operation.
"""
from __future__ import annotations

import copy
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.database import SyncSessionLocal
from app.models import ClientReparseItem, ClientReparseRun, TaskExecution, TaskStatus, TestClientData, TestTask
from app.services.client_reparse_guard import ACTIVE, expire_stale, reparse_gate
from app.services.execution_phase import COMPARE_OPEN
from app.services.platform_runtime_settings import decrypt_secret, encrypt_secret
from app.services.private_http import host_scope, https_request
from app.services.comparison_environment import MISSING_DATA, environment_revision, selected_environment, sources as environment_sources
from app.services.schedule_timing import shanghai_now
from app.services.schedule_guard import is_client_upload
from app.services.execution_snapshot import bind_task_catalog, clear_task_catalog

logger = logging.getLogger(__name__)
PAGE_SIZE = 200
MAX_PAGES = 1000


class ReparseError(ValueError):
    pass


class ReparseTransportError(ReparseError):
    """No definitive response was received; mutation effects may already exist."""


def source_settings():
    result = environment_sources()
    for source in result:
        if not source["token"] or not source["pid"]:
            raise ReparseError(f"{source['label']}未配置目录访问令牌或目录 ID，请先检查基础设置")
    return result


def request_json(source, method, url, body=None, *, auth=True, timeout=60):
    headers = {"Accept": "application/json", "Accept-Encoding": "identity", "Connection": "close"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if auth:
        headers["X-Access-Token"] = source["token"]
    try:
        with host_scope(source.get("hosts", {})):
            status, _content_type, raw, _peer = https_request(url, method=method,
                data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
                headers=headers, timeout=timeout)
    except Exception as exc:
        raise ReparseTransportError("服务请求未收到明确响应，请核实实际结果") from exc
    if status != 200:
        raise ReparseError(f"服务返回 HTTP {status}，请检查连接及访问权限")
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise ReparseError("服务响应不是有效 JSON") from None
    if not isinstance(data, dict):
        raise ReparseError("服务响应结构无效")
    if auth and (data.get("success") is not True or data.get("code") not in (200, "200")):
        raise ReparseError(f"服务未成功处理请求（code={str(data.get('code', 'unknown'))[:30]}），请检查令牌和参数")
    return data


def live_catalog(source):
    """Read all pages, including unpaired files, without falling back to caches."""
    entries, seen_pages = {}, set()
    for page in range(1, MAX_PAGES + 1):
        url = source["data_url"].split("?", 1)[0] + "?" + urlencode({"pageNumber": page, "pageSize": PAGE_SIZE, "currentApp": "shanshe2"})
        response = request_json(source, "POST", url, {"conditionRelationship": "or", "conditions": [
            {"includeAllChildren": False, "pid": source["pid"], "types": ["file", "folder"]}],
            "sortVo": {"orderBy": "businessSort", "sort": "desc"}})
        rows = response.get("result")
        if not isinstance(rows, list):
            raise ReparseError(f"{source['label']}目录返回的 result 不是文件数组")
        fingerprint = tuple(str(row.get("id")) for row in rows if isinstance(row, dict))
        if rows and fingerprint in seen_pages:
            raise ReparseError(f"{source['label']}目录分页未前进，无法保证已读取全部文件")
        seen_pages.add(fingerprint)
        for row in rows:
            if isinstance(row, dict) and row.get("type") == "file" and row.get("id") is not None:
                entries[str(row["id"])] = row
        if not rows:
            return list(entries.values())
    raise ReparseError(f"{source['label']}目录超过分页上限，请拆分目录后重试")


def production_path(row):
    return str(row.get("projectPart_production_json") or row.get("projectParty_production_json") or "").strip()


def skip_reason(row):
    if not production_path(row):
        return "缺少生产 JSON，无法重新入库，已保留原文件"
    if str(row.get("projectPart_convert_result") or "").lower() in ("0", "1", "uploading", "running", "converting"):
        return "文件正在上传或转换，已跳过"
    if not row.get("pid"):
        return "缺少父目录 ID，已保留原文件"
    return None


def prepare():
    sources = source_settings()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(live_catalog, source) for source in sources]
        catalogs = [future.result() for future in futures]
    return sources, catalogs


def _task_selection(task_id, db=None, *, lock=False):
    if db is None:
        with SyncSessionLocal() as session:
            return _task_selection(task_id, session)
    query = select(TestTask).where(TestTask.id == task_id, TestTask.delete.is_(False), TestTask.system_owned.is_(False))
    if lock:
        query = query.with_for_update()
    task = db.scalar(query.execution_options(populate_existing=True))
    if task is None:
        raise ReparseError("任务不存在")
    if not is_client_upload(task):
        raise ReparseError("仅数模上传任务支持重新解析")
    if task.status == TaskStatus.RUNNING or db.scalar(select(TaskExecution.id).where(TaskExecution.task_id == task_id, COMPARE_OPEN).limit(1)):
        raise ReparseError("任务对比中，请完成后再重新解析")
    name = (task.data_name or "").strip()
    if not name:
        raise ReparseError(MISSING_DATA)
    return {"task_id": task.id, "data_name": name, "online_id": task.online_engineering_id, "offline_id": task.offline_engineering_id}


def _scoped_catalogs(sources, catalogs, selected):
    if selected is None:
        return catalogs
    scoped = []
    for source, rows in zip(sources, catalogs):
        matches = [row for row in rows if str(row.get("name") or "") == selected["data_name"]]
        current_id = selected[source["side"] + "_id"]
        exact = [row for row in matches if str(row["id"]) == str(current_id)]
        if exact:
            matches = exact
        if not matches:
            raise ReparseError(MISSING_DATA)
        if len(matches) != 1:
            raise ReparseError(f"{source['label']}存在同名文件，无法确认所选测试数据，请重新选择")
        reason = skip_reason(matches[0])
        if reason:
            raise ReparseError(f"{source['label']}：{reason}")
        scoped.append(matches)
    return scoped


def preview(task_id=None):
    selected = _task_selection(task_id) if task_id is not None else None
    sources, catalogs = prepare()
    catalogs = _scoped_catalogs(sources, catalogs, selected)
    return {"task_id": task_id, "data_name": selected["data_name"] if selected else None,
        "environment": sources[0].get("environment", selected_environment()), "revision": sources[0].get("environment_revision", environment_revision()), "sources": [{"side": source["side"], "label": source["label"], "url": source["data_url"],
        "pid": source["pid"], "total": len(rows), "eligible": sum(not skip_reason(row) for row in rows),
        "skipped": sum(bool(skip_reason(row)) for row in rows)} for source, rows in zip(sources, catalogs)],
        "total": sum(map(len, catalogs))}


def start_run(actor, expected_environment=None, expected_revision=None, task_id=None, expected_data_name=None):
    selected = _task_selection(task_id) if task_id is not None else None
    if selected and expected_data_name is not None and expected_data_name != selected["data_name"]:
        raise ReparseError("任务所选测试数据已变更，请重新确认后再解析")
    sources, catalogs = prepare()  # Both sides must be readable before any mutation.
    catalogs = _scoped_catalogs(sources, catalogs, selected)
    environment = sources[0].get("environment", selected_environment())
    revision = sources[0].get("environment_revision", environment_revision())
    if expected_environment is not None and expected_environment != environment:
        raise ReparseError("对比环境已切换，请重新确认后再执行")
    if expected_revision is not None and expected_revision != revision:
        raise ReparseError("对比环境已切换，请重新确认后再执行")
    if not any(not skip_reason(row) for rows in catalogs for row in rows):
        raise ReparseError("两边目录没有可重解析的文件，请检查生产 JSON 和转换状态")
    encrypted = [{**{key: value for key, value in source.items() if key != "token"},
                  "token_encrypted": encrypt_secret(source["token"])} for source in sources]
    now = shanghai_now()
    with SyncSessionLocal() as db:
        expire_stale(db)
        if not reparse_gate(db, task_id, selected["data_name"] if selected else None):
            raise ReparseError("该任务或同一测试数据正在解析，或已有一键重解析正在进行" if selected else "已有任务正在重新解析，请完成后再启动一键重解析")
        if selected_environment(db) != environment or environment_revision(db) != revision:
            raise ReparseError("对比环境已切换，请重新读取目录后再执行")
        if db.scalar(select(TaskExecution.id).where(COMPARE_OPEN).limit(1)):
            raise ReparseError("数据对比任务正在排队或执行，请结束后再启动重解析")
        if selected:
            if _task_selection(task_id, db, lock=True) != selected:
                raise ReparseError("任务所选测试数据已变更，请重新确认后再解析")
            task = db.get(TestTask, task_id)
            task.status, task.updated_at = TaskStatus.PENDING, now.replace(microsecond=0)
        run = ClientReparseRun(lock_key=f"client-task:{task_id}" if selected else "client-upload", created_by=actor, status="queued", environment=environment, environment_revision=revision,
            environment_labels={source["side"]: source["label"] for source in sources},
            task_id=task_id, data_name=selected["data_name"] if selected else None,
            source_configs=encrypted, cancel_requested=False, created_at=now, heartbeat_at=now)
        db.add(run); db.flush()
        for source, rows in zip(sources, catalogs):
            for row in rows:
                reason = skip_reason(row)
                db.add(ClientReparseItem(run_id=run.id, side=source["side"], name=str(row.get("name") or "")[:512],
                    original_id=str(row["id"]), parent_id=str(row.get("pid") or source["pid"]),
                    production_json=production_path(row), status="skipped" if reason else "pending",
                    error=reason, new_ids=[], response={}, dtf={}, delete_succeeded=False,
                    finished_at=now if reason else None))
        try:
            db.commit()
        except IntegrityError:
            db.rollback(); raise ReparseError("该任务正在重新解析，请勿重复提交") from None
        run_id = run.id
    try:
        from app.workers.client_reparse import reparse_clients_job
        reparse_clients_job.apply_async(args=[run_id], queue="client_reparse", retry=False)
    except Exception:
        with SyncSessionLocal() as db:
            db.execute(update(ClientReparseRun).where(ClientReparseRun.id == run_id).values(
                status="failed", error="无法提交后台任务，请检查执行服务", source_configs=[], finished_at=shanghai_now()))
            db.execute(update(ClientReparseItem).where(ClientReparseItem.run_id == run_id, ClientReparseItem.status == "pending").values(
                status="cancelled", error="后台任务未能提交，未发送删除请求", finished_at=shanghai_now()))
            db.commit()
        raise ReparseError("无法提交后台任务，请检查执行服务") from None
    return run_id


def confirm_dtf(source, new_ids):
    result = {}
    for engineering_id in new_ids:
        response = request_json(source, "POST", source["dtf_url"], {"filter": {
            "taskCategory": "PROCESS", "engineeringId": str(engineering_id)}, "page": {"pageNumber": 1, "pageSize": 20}}, auth=False, timeout=20)
        records = response.get("data", {}).get("records", [])
        matching = [row for row in records if isinstance(row, dict) and str(row.get("engineeringId")) == str(engineering_id)]
        if matching:
            result[str(engineering_id)] = {"task_count": len(matching), "instance_ids": sorted({str(row.get("processInstanceId")) for row in matching if row.get("processInstanceId")})}
    # Assembly uploads can return child IDs as well as the root engineering ID;
    # the PROCESS workflow belongs to the root rather than every child.
    return result or None


def update_item(item_id, **values):
    with SyncSessionLocal() as db:
        db.execute(update(ClientReparseItem).where(ClientReparseItem.id == item_id).values(**values)); db.commit()


def prepare_side_json(run_id, source, cancelled, stop):
    from app.services.client_json_artifacts import prepare_item_json
    deadline = time.monotonic() + settings.client_parse_wait_seconds
    while not cancelled():
        with SyncSessionLocal() as db:
            pending = [(row.id, list(row.new_ids)) for row in db.scalars(select(ClientReparseItem).where(
                ClientReparseItem.run_id == run_id, ClientReparseItem.side == source["side"], ClientReparseItem.status == "confirming"))]
        if not pending:
            return
        for item_id, ids in pending:
            if cancelled():
                return
            try:
                ready = prepare_item_json(run_id, source, ids)
                if ready:
                    update_item(item_id, status="ready", dtf=ready, error=None, finished_at=shanghai_now())
            except Exception as exc:
                update_item(item_id, status="failed", error=f"JSON 准备失败：{str(exc)[:700]}", finished_at=shanghai_now())
        if time.monotonic() >= deadline:
            break
        stop.wait(settings.client_parse_poll_seconds)


def execute_side(run_id, source, items, cancelled, stop):
    """Run one environment independently, retaining sequential per-file mutation boundaries."""
    for item in items:
        if cancelled():
            break
        # Re-read the live directory. A copied/stale resource ID must never be
        # accepted just because deleteAllResourceByIds returns 'success'.
        try:
            current = next((row for row in live_catalog(source) if str(row["id"]) == item["original_id"]), None)
            if current is None:
                raise ReparseError("资源 ID 已变化或文件已不存在，已保留当前文件，请刷新目录后重新提交")
            reason = skip_reason(current)
            if reason:
                update_item(item["id"], status="skipped", error=reason, finished_at=shanghai_now()); continue
            if cancelled():
                break
            path, pid = production_path(current), str(current["pid"])
            update_item(item["id"], production_json=path, parent_id=pid, status="deleting")
            base = source["api_base"] + "/doMistServer/"
            deleted = request_json(source, "DELETE", base + "mistResource/deleteAllResourceByIds?" + urlencode({"ids": item["original_id"], "currentApp": "shanshe2"}), {"ids": [item["original_id"]]})
            update_item(item["id"], delete_succeeded=True, status="uploading", response={"delete_code": deleted.get("code")})
            # Finish the upload even when cancellation arrives after deletion.
            uploaded = request_json(source, "POST", base + "mistProjectPart/uploadProjectResourceBatch?currentApp=shanshe2",
                {"pid": pid, "projectPartTree": [path]})
            mapping = uploaded.get("result")
            if not isinstance(mapping, dict) or not mapping:
                raise ReparseError("重新入库返回空 result，未确认触发解析；原资源已删除，请使用保存的生产 JSON 核实或补提交")
            new_ids = list(dict.fromkeys(str(value) for value in mapping.values() if value))
            if not new_ids or item["original_id"] in new_ids:
                raise ReparseError("入库未返回新的数模 ID，未确认触发解析")
            update_item(item["id"], new_ids=new_ids, status="confirming", response={"delete_code": deleted.get("code"), "upload_code": uploaded.get("code"), "result": mapping})
        except Exception as exc:
            update_item(item["id"], status="failed", error=str(exc)[:1000] if isinstance(exc, ReparseError) else "执行异常，请核实删除及入库结果", finished_at=shanghai_now())
    if not cancelled():
        prepare_side_json(run_id, source, cancelled, stop)


def execute_run(run_id):
    with SyncSessionLocal() as db:
        claimed = db.execute(update(ClientReparseRun).where(ClientReparseRun.id == run_id,
            ClientReparseRun.status == "queued").values(status="running", started_at=shanghai_now(), heartbeat_at=shanghai_now())).rowcount
        db.commit()
        if not claimed:
            return
        configs = copy.deepcopy(db.get(ClientReparseRun, run_id).source_configs)
        items = [dict(id=row.id, side=row.side, original_id=row.original_id, parent_id=row.parent_id,
                      production_json=row.production_json, name=row.name) for row in db.scalars(
                          select(ClientReparseItem).where(ClientReparseItem.run_id == run_id, ClientReparseItem.status == "pending").order_by(ClientReparseItem.id)).all()]
    stop = threading.Event()
    def heartbeat():
        while not stop.wait(10):
            try:
                with SyncSessionLocal() as db:
                    db.execute(update(ClientReparseRun).where(ClientReparseRun.id == run_id, ClientReparseRun.status == "running").values(heartbeat_at=shanghai_now())); db.commit()
            except Exception:
                logger.exception("reparse heartbeat failed run=%s", run_id)
    thread = threading.Thread(target=heartbeat, daemon=True); thread.start()
    def cancelled():
        with SyncSessionLocal() as db:
            row = db.get(ClientReparseRun, run_id)
            if row is not None and row.data_name is not None:
                task = db.get(TestTask, row.task_id) if row.task_id is not None else None
                if task is None or task.delete:
                    row.cancel_requested = True
                    db.commit()
            return row is None or row.cancel_requested or row.status != "running"
    sources = {}
    try:
        for config in configs:
            config["token"] = decrypt_secret(config.pop("token_encrypted")); sources[config["side"]] = config
        # Each environment owns its item sequence and JSON wait. A slow environment
        # cannot delay submission or readiness updates in the other environment.
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(execute_side, run_id, source,
                [item for item in items if item["side"] == side], cancelled, stop)
                for side, source in sources.items()]
            for future in futures:
                future.result()
        with SyncSessionLocal() as db:
            db.execute(update(ClientReparseItem).where(ClientReparseItem.run_id == run_id, ClientReparseItem.status == "pending").values(status="cancelled", error="已停止，未发送删除请求", finished_at=shanghai_now()))
            db.execute(update(ClientReparseItem).where(ClientReparseItem.run_id == run_id, ClientReparseItem.status == "confirming").values(status="unconfirmed", error="DTF 解析或 JSON 准备尚未完成，请核实流程状态后重试", finished_at=shanghai_now()))
            db.commit()
        # New engineering IDs must replace stale catalog bindings before comparison.
        sync_error = None
        try:
            from app.workers.data_sync import sync_catalog
            sync_result = sync_catalog(force=True)
            if sync_result.get("reason") in ("fetch_failed", "lock_timeout"):
                sync_error = "文件已处理，但目录同步失败；下次对比前请重新同步目录"
        except Exception:
            sync_error = "文件已处理，但目录同步失败；下次对比前请重新同步目录"
        with SyncSessionLocal() as db:
            run = db.get(ClientReparseRun, run_id)
            if run is not None and run.task_id is not None:
                task = db.get(TestTask, run.task_id)
                if task is not None and not task.delete:
                    data = db.scalar(select(TestClientData).where(TestClientData.name == run.data_name).limit(1))
                    if data is not None:
                        bind_task_catalog(task, data)
                    else:
                        clear_task_catalog(task)
                        task.data_name = run.data_name
                    task.status, task.updated_at = TaskStatus.PENDING, shanghai_now().replace(microsecond=0)
            bad = db.scalar(select(func.count()).select_from(ClientReparseItem).where(ClientReparseItem.run_id == run_id, ClientReparseItem.status.in_(["failed", "unconfirmed"])))
            if run is not None and run.status == "running":
                run.status = "cancelled" if run.cancel_requested else "partial" if bad or sync_error else "completed"
                run.error, run.finished_at, run.source_configs = sync_error, shanghai_now(), []
                db.commit()
    except Exception:
        logger.exception("client reparse execution interrupted run=%s", run_id)
        with SyncSessionLocal() as db:
            run = db.get(ClientReparseRun, run_id)
            if run is not None and run.status == "running":
                run.status, run.error, run.finished_at, run.source_configs = "failed", "后台执行异常，请核实未完成文件后再重试", shanghai_now(), []
                db.execute(update(ClientReparseItem).where(ClientReparseItem.run_id == run_id, ClientReparseItem.status.in_(["pending", "deleting", "uploading", "confirming"])).values(status="failed", error=run.error, finished_at=shanghai_now()))
                db.commit()
    finally:
        stop.set(); thread.join(timeout=1)
        try:
            from app.models import ScheduledTask
            from app.services.catalog_run import catalog_pending_count, continue_catalog_run
            with SyncSessionLocal() as db:
                schedule_ids = list(db.scalars(select(ScheduledTask.id).where(ScheduledTask.delete.is_(False), ScheduledTask.enabled.is_(True), ScheduledTask.catalog_run.is_(True))))
            for schedule_id in schedule_ids:
                if catalog_pending_count(schedule_id):
                    continue_catalog_run(schedule_id)
        except Exception:
            logger.exception("resume catalog windows after reparse failed run=%s", run_id)


def run_state():
    with SyncSessionLocal() as db:
        expire_stale(db); db.commit()
        active = list(db.scalars(select(ClientReparseRun).where(ClientReparseRun.status.in_(ACTIVE)).order_by(ClientReparseRun.id)))
        environment, revision = selected_environment(db), environment_revision(db)
        latest_batch = db.scalar(select(ClientReparseRun).where(ClientReparseRun.environment == environment,
            ClientReparseRun.environment_revision == revision, ClientReparseRun.task_id.is_(None), ClientReparseRun.data_name.is_(None))
            .order_by(ClientReparseRun.id.desc()).limit(1))
        def summary(run):
            return {"id": run.id, "task_id": run.task_id, "data_name": run.data_name, "status": run.status}
        return {"active": [summary(run) for run in active], "latest_batch": summary(latest_batch) if latest_batch else None}


def run_view(run_id=None, environment=None):
    with SyncSessionLocal() as db:
        expire_stale(db); db.commit()
        query = select(ClientReparseRun).order_by(ClientReparseRun.id.desc()).limit(1)
        if environment:
            query = query.where(ClientReparseRun.environment == environment, ClientReparseRun.environment_revision == environment_revision(db))
        run = db.get(ClientReparseRun, run_id) if run_id is not None else db.scalar(query)
        if run is None:
            return None
        rows = db.scalars(select(ClientReparseItem).where(ClientReparseItem.run_id == run.id).order_by(ClientReparseItem.id)).all()
        counts = {status: sum(row.status == status for row in rows) for status in ("pending", "deleting", "uploading", "confirming", "confirmed", "ready", "unconfirmed", "failed", "skipped", "cancelled")}
        return {"id": run.id, "task_id": run.task_id, "data_name": run.data_name, "environment": run.environment, "environment_labels": run.environment_labels, "status": run.status, "cancel_requested": run.cancel_requested, "error": run.error,
            "created_by": run.created_by, "created_at": run.created_at.isoformat(),
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "total": len(rows), "counts": counts,
            "items": [{"id": row.id, "side": row.side, "name": row.name, "original_id": row.original_id,
                "parent_id": row.parent_id, "production_json": row.production_json, "new_ids": row.new_ids,
                "status": row.status, "delete_succeeded": row.delete_succeeded, "error": row.error, "dtf": row.dtf} for row in rows]}
