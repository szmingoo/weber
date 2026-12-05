"""Prepare immutable environment/run JSON snapshots, then compare without HTTP."""
import hashlib
import json
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select

from app.config import settings
from app.models import ClientReparseItem, ClientReparseRun, TestClientData
from app.services.comparison_environment import MISSING_DATA, PREPARE_REQUIRED, environment_revision, selected_environment
from app.services.client_reparse_guard import ACTIVE, BUSY
from app.services.schedule_guard import is_client_upload
from app.services.private_http import host_scope, https_stream_to_path


def artifact_root(run_id):
    return Path(settings.client_json_local_dir) / "prepared" / str(int(run_id))


def artifact_dir(run_id, side, engineering_id):
    if side not in ("online", "offline"):
        raise ValueError("环境侧无效")
    return artifact_root(run_id) / side / hashlib.sha256(str(engineering_id).encode()).hexdigest()


def oss_filename(relative):
    return hashlib.sha256(relative.strip().lstrip("/").encode()).hexdigest() + ".json"


def read_dtf(source, engineering_id):
    from app.services.client_reparse import ReparseError, request_json
    records, pages = [], set()
    for number in range(1, 1001):
        body = request_json(source, "POST", source["dtf_url"], {"filter": {"taskCategory": "PROCESS", "engineeringId": str(engineering_id)},
                           "page": {"pageNumber": number, "pageSize": 200}}, auth=False, timeout=20)
        data = body.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("records"), list):
            raise ReparseError("DTF 返回的任务列表无效")
        rows = data["records"]
        if not rows:
            return {"data": {"records": records, "total": len(records)}}
        if any(not isinstance(row, dict) or str(row.get("engineeringId")) != str(engineering_id) for row in rows):
            raise ReparseError("DTF 返回了其他数模的任务，已拒绝保存")
        fingerprint = tuple(str(row.get("id")) for row in rows)
        if fingerprint in pages:
            raise ReparseError("DTF 分页未前进，无法保存完整 JSON")
        pages.add(fingerprint); records.extend(rows)
        total = data.get("total")
        if isinstance(total, int) and total > 0 and len(records) >= total:
            return {"data": {"records": records, "total": len(records)}}
    raise ReparseError("DTF 任务列表超过分页上限")


def _cache_oss(source, folder, records):
    from app.compare.json_compare import _load_json_file, list_record_oss_rels
    from app.services.json_lanes import enforce_parse_limit
    seen = set()
    pending = list_record_oss_rels(records)
    while pending:
        relative = pending.pop().strip().lstrip("/")
        if relative in seen:
            continue
        # A variable is an OSS object key, never an arbitrary download URL.
        if urlsplit(relative).scheme or relative.startswith("/") or ".." in relative.split("/"):
            raise ValueError("OSS JSON 地址无效")
        seen.add(relative)
        if len(seen) > 100000:
            raise ValueError("关联 JSON 数量超过上限")
        dest = folder / "oss-cache" / source["side"] / oss_filename(relative)
        with host_scope(source.get("hosts", {})):
            https_stream_to_path(source["oss_base"].rstrip("/") + "/" + relative, dest)
        enforce_parse_limit(dest.stat().st_size)
        value = _load_json_file(dest)
        stack = [value]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                for key, child in node.items():
                    if key in ("featureCollect", "projectPartTree") and isinstance(child, str) and child.strip():
                        pending.append(child)
                    elif isinstance(child, (dict, list)):
                        stack.append(child)
            elif isinstance(node, list):
                stack.extend(node)


def prepare_item_json(run_id, source, new_ids):
    """Return None while parsing; only publish a snapshot after workflow completion."""
    from app.compare.json_compare import load_task_records
    from app.services.client_reparse import ReparseError, request_json
    bodies, summary = {}, {}
    for identifier in new_ids:
        body = read_dtf(source, identifier)
        records = body["data"]["records"]
        if not records:
            continue  # Assembly child IDs may not own PROCESS workflows.
        statuses = {str(row.get("status") or row.get("state") or "").upper() for row in records}
        if statuses & {"FAILED", "CANCELLED", "TERMINATED"}:
            raise ReparseError("DTF 解析失败或已取消，未生成可对比的 JSON")
        if statuses != {"COMPLETED"}:
            return None
        instances = sorted({str(row.get("processInstanceId") or row.get("processInstanceKey")) for row in records if row.get("processInstanceId") or row.get("processInstanceKey")})
        if not instances:
            return None
        for instance_id in instances:
            instance = request_json(source, "GET", source["dtf_url"].rsplit("/tasks", 1)[0] + "/instances/" + instance_id, auth=False, timeout=20)
            instance_data = (instance.get("data") or {}).get("instance") or {}
            state = str(instance_data.get("status") or instance_data.get("state") or "").upper()
            if state in ("FAILED", "CANCELLED", "TERMINATED"):
                raise ReparseError("DTF 流程失败或已取消，未生成可对比的 JSON")
            if state != "COMPLETED":
                return None
        bodies[str(identifier)] = body
        summary[str(identifier)] = {"task_count": len(records), "instance_ids": instances}
    if not bodies:
        return None
    for identifier, body in bodies.items():
        folder = artifact_dir(run_id, source["side"], identifier)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "tasks.json"
        path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        _cache_oss(source, folder, load_task_records(path))
        # Written last: incomplete downloads can never become executable inputs.
        (folder / "ready.json").write_text(json.dumps({"run_id": run_id, "environment": source.get("environment", "production"), "engineering_id": identifier}), encoding="utf-8")
    return summary


def prepared_pair_run(db, environment, online_id, offline_id):
    online = ClientReparseItem.__table__.alias("prepared_online")
    offline = ClientReparseItem.__table__.alias("prepared_offline")
    query = (select(ClientReparseRun.id)
        .join(online, online.c.run_id == ClientReparseRun.id)
        .join(offline, offline.c.run_id == ClientReparseRun.id)
        .where(ClientReparseRun.environment == environment, ClientReparseRun.environment_revision == environment_revision(db), ClientReparseRun.status.in_(["completed", "partial"]),
               online.c.side == "online", offline.c.side == "offline", online.c.status == "ready", offline.c.status == "ready",
               online.c.new_ids.contains([str(online_id)]), offline.c.new_ids.contains([str(offline_id)]))
        .order_by(ClientReparseRun.id.desc()).limit(1))
    return db.scalar(query)


def validate_prepared_pair(run_id, environment, online_id, offline_id):
    if not run_id:
        raise ValueError(PREPARE_REQUIRED)
    for side, identifier in (("online", online_id), ("offline", offline_id)):
        folder = artifact_dir(run_id, side, identifier)
        try:
            marker = json.loads((folder / "ready.json").read_text(encoding="utf-8"))
            if marker["environment"] != environment or marker["run_id"] != run_id or str(marker["engineering_id"]) != str(identifier) or not (folder / "tasks.json").is_file():
                raise ValueError(PREPARE_REQUIRED)
        except (OSError, ValueError, KeyError):
            raise ValueError(PREPARE_REQUIRED) from None


def comparison_availability(db, tasks):
    """Report availability from committed snapshots; never query DTF or OSS."""
    active = db.scalar(select(ClientReparseRun.id).where(ClientReparseRun.status.in_(ACTIVE)).limit(1))
    if active is not None:
        return {task.id: (False, BUSY) for task in tasks}
    environment = selected_environment(db)
    revision = environment_revision(db)
    names = {(task.data_name or "").strip() for task in tasks if task.data_name}
    data_by_name = {}
    latest_attempts = {}
    if names:
        for data in db.scalars(select(TestClientData).where(TestClientData.name.in_(names)).order_by(TestClientData.id)):
            data_by_name.setdefault(data.name, data)
        attempts = db.execute(select(ClientReparseItem.name, ClientReparseRun.id)
            .join(ClientReparseRun, ClientReparseRun.id == ClientReparseItem.run_id)
            .where(ClientReparseRun.environment == environment, ClientReparseRun.environment_revision == revision, ClientReparseItem.name.in_(names))
            .order_by(ClientReparseRun.id.desc()))
        for name, run_id in attempts:
            latest_attempts.setdefault(name, run_id)
    result = {}
    for task in tasks:
        if task.type == "data_upload" and task.sub_type == "cloud_upload":
            result[task.id] = (False, "云上传解析和对比功能暂未开放")
            continue
        data = data_by_name.get((task.data_name or "").strip())
        if not is_client_upload(task) or data is None:
            result[task.id] = (False, MISSING_DATA)
            continue
        run_id = prepared_pair_run(db, environment, data.online_engineering_id, data.offline_engineering_id)
        if latest_attempts.get(data.name, run_id) != run_id:
            result[task.id] = (False, PREPARE_REQUIRED)
            continue
        try:
            validate_prepared_pair(run_id, environment, data.online_engineering_id, data.offline_engineering_id)
        except ValueError:
            result[task.id] = (False, PREPARE_REQUIRED)
        else:
            result[task.id] = (True, None)
    return result


def copy_prepared_pair(execution_id, run_id, environment, online_id, offline_id):
    from app.services.execution_snapshot import execution_dir, execution_json_paths
    validate_prepared_pair(run_id, environment, online_id, offline_id)
    dest = execution_dir(execution_id)
    dest.mkdir(parents=True, exist_ok=True)
    paths = execution_json_paths(execution_id)
    for (side, identifier), path in zip((("online", online_id), ("offline", offline_id)), paths):
        source = artifact_dir(run_id, side, identifier)
        shutil.copyfile(source / "tasks.json", path)
        oss = source / "oss-cache" / side
        if oss.is_dir():
            shutil.copytree(oss, dest / "oss-cache" / side, dirs_exist_ok=True)
    return paths
