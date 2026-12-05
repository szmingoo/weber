import logging
import time

from celery.exceptions import MaxRetriesExceededError, Retry
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.compare.json_compare import (
    compare_json_files,
    format_compare_json_result,
    oss_fetch_stats,
)
from app.database import SyncSessionLocal
from app.models import ExecutionPhase, TaskExecution, TaskStatus, TestTask
from app.services.catalog_run import continue_catalog_run
from app.services.execution_guard import (
    execution_is_finished,
    fail_close_execution,
    has_open_execution,
)
from app.services.execution_snapshot import (
    execution_json_paths,
    finalize_execution_json,
    refresh_execution_engineering_ids,
)
from app.services.json_lanes import (
    OversizedJson,
    RerouteLane,
    decide_route,
    lane_ceiling,
    lane_ceiling_scope,
    lane_for_bytes,
    save_pair_bytes,
)
from app.services.json_measure import measure_pair
from app.services.pair_queue import release_and_dispatch, release_and_dispatch_ids
from app.services.redis_locks import pair_lock_heartbeat, touch_pair_run
from app.services.capability import CAPABILITY_NOT_OPEN
from app.services.schedule_guard import is_client_upload
from app.workers.celery_app import celery_app
from app.services.client_json_artifacts import copy_prepared_pair, prepared_pair_run
from app.services.comparison_environment import MISSING_DATA, selected_environment

logger = logging.getLogger(__name__)


def _has_compare_result(execution: TaskExecution) -> bool:
    return bool(execution.compare_json_result and execution.compare_json_result.strip())


def _closed_kind(execution: TaskExecution, *, is_client: bool) -> str | None:
    """已终态执行的类型：failed=已被关闭（删除中止/超时/失败），done=已完成；未终态返回 None。"""
    if not execution_is_finished(execution, is_client=is_client):
        return None
    return "failed" if (execution.phase or "").strip() == ExecutionPhase.FAILED.value else "done"


def _mark_completed_if_ready(db, task: TestTask, execution: TaskExecution) -> None:
    if task.delete:
        return
    if not execution_is_finished(execution, is_client=is_client_upload(task)):
        return
    if is_client_upload(task) and not _has_compare_result(execution):
        return
    if has_open_execution(db, task.id, execution.id):
        return
    task.status = TaskStatus.COMPLETED


def _snapshot_ids(task: TestTask, execution: TaskExecution) -> tuple[str, str] | None:
    online_id = execution.online_engineering_id or task.online_engineering_id
    offline_id = execution.offline_engineering_id or task.offline_engineering_id
    if online_id and offline_id:
        return str(online_id), str(offline_id)
    return None


def _release_pair_locks(execution: TaskExecution, orig_ids: tuple[str, str] | None) -> None:
    release_and_dispatch(execution)
    current = _snapshot_ids(execution.task, execution) if execution.task is not None else None
    if current is None and execution.online_engineering_id and execution.offline_engineering_id:
        current = (str(execution.online_engineering_id), str(execution.offline_engineering_id))
    if orig_ids and orig_ids != current:
        release_and_dispatch_ids(*orig_ids)


def _current_queue(task) -> str | None:
    request = getattr(task, "request", None)
    info = getattr(request, "delivery_info", None) or {}
    if not isinstance(info, dict):
        return None
    queue = info.get("routing_key") or info.get("queue")
    if not queue:
        return None
    return str(queue)


def _reroute(execution_id: int, queue: str) -> str:
    result = celery_app.send_task(
        "execute_test_task",
        args=[execution_id],
        kwargs={"skip_download": True},
        queue=queue,
    )
    with SyncSessionLocal() as db:
        execution = db.get(TaskExecution, execution_id)
        if execution is not None:
            execution.celery_task_id = result.id or ""
            db.commit()
    return result.id or ""


@celery_app.task(name="execute_test_task", bind=True, max_retries=2)
def execute_test_task(self, execution_id: int, skip_download: bool = False) -> dict:
    should_cleanup = False
    started = time.perf_counter()
    timing: dict[str, float] = {}
    orig_ids: tuple[str, str] | None = None
    ids: tuple[str, str] | None = None
    try:
        with SyncSessionLocal() as db:
            execution = db.execute(
                select(TaskExecution)
                .where(TaskExecution.id == execution_id)
                .options(selectinload(TaskExecution.task))
            ).scalar_one_or_none()
            if execution is None or execution.task is None:
                return {"ok": False, "reason": "execution_not_found"}
            task = execution.task
            if not is_client_upload(task):
                fail_close_execution(execution, CAPABILITY_NOT_OPEN)
                locked_task = db.execute(
                    select(TestTask).where(TestTask.id == task.id).with_for_update()
                ).scalar_one()
                _mark_completed_if_ready(db, locked_task, execution)
                db.commit()
                return {"ok": False, "reason": "capability_closed", "execution_id": execution.id}
            is_client = True
            closed = _closed_kind(execution, is_client=is_client)
            if closed == "failed":
                # 已被失败关闭（任务删除中止/超时）：静默退出，不覆盖状态、不推送总结
                return {"ok": False, "reason": "already_closed", "execution_id": execution.id}
            if closed == "done":
                execution.phase = ExecutionPhase.DONE.value
                locked_task = db.execute(
                    select(TestTask).where(TestTask.id == task.id).with_for_update()
                ).scalar_one()
                _mark_completed_if_ready(db, locked_task, execution)
                db.commit()
                should_cleanup = True
                release_and_dispatch(execution)
                return {"ok": True, "reason": "already_done", "execution_id": execution.id}
            orig_ids = _snapshot_ids(task, execution) if is_client else None
            ids = orig_ids if execution.comparison_environment else refresh_execution_engineering_ids(db, execution)
            environment = execution.comparison_environment or selected_environment(db)
            source_run_id = execution.json_source_run_id
            if source_run_id is None and ids is not None:
                source_run_id = prepared_pair_run(db, environment, *ids)
            if source_run_id is not None:
                execution.comparison_environment = environment
                execution.json_source_run_id = source_run_id
            if ids is not None:
                touch_pair_run(*ids)
                if orig_ids and orig_ids != ids:
                    touch_pair_run(*orig_ids)
            execution.phase = (
                ExecutionPhase.DOWNLOADING.value if is_client and ids is not None else ExecutionPhase.SUMMARIZING.value
            )
            db.commit()

        download_error = None
        online_path = None
        offline_path = None
        lane_name = None
        heartbeat_pairs: list[tuple[str, str]] = []
        if ids is not None:
            heartbeat_pairs.append(ids)
        if orig_ids and orig_ids != ids:
            heartbeat_pairs.append(orig_ids)
        with pair_lock_heartbeat(heartbeat_pairs):
            if is_client and ids is not None:
                online_id, offline_id = ids
                mark = time.perf_counter()
                try:
                    if skip_download:
                        online_path, offline_path = execution_json_paths(execution_id)
                        if not online_path.exists() or not offline_path.exists():
                            online_path, offline_path = copy_prepared_pair(execution_id, source_run_id, environment, online_id, offline_id)
                    else:
                        online_path, offline_path = copy_prepared_pair(execution_id, source_run_id, environment, online_id, offline_id)
                    nbytes = measure_pair(online_path, offline_path, local_only=True)
                    save_pair_bytes(online_id, offline_id, nbytes)
                    timing["json_bytes"] = nbytes
                    route = decide_route(_current_queue(self), nbytes)
                    if route == "reject":
                        online_path.unlink(missing_ok=True)
                        offline_path.unlink(missing_ok=True)
                        download_error = f"JSON 超过上限 {nbytes} 字节，已拒绝解析"
                    elif route:
                        task_id = _reroute(execution_id, route)
                        logger.info(
                            "reroute execution_id=%s bytes=%s queue=%s",
                            execution_id,
                            nbytes,
                            route,
                        )
                        return {
                            "ok": True,
                            "reason": "reroute",
                            "queue": route,
                            "bytes": nbytes,
                            "celery_task_id": task_id,
                        }
                    else:
                        lane_name = lane_for_bytes(nbytes)
                except RerouteLane:
                    raise
                except OversizedJson:
                    raise
                except Exception as exc:
                    download_error = str(exc)
                timing["download_json"] = round(time.perf_counter() - mark, 3)

            with SyncSessionLocal() as db:
                execution = db.execute(
                    select(TaskExecution)
                    .where(TaskExecution.id == execution_id)
                    .options(selectinload(TaskExecution.task))
                ).scalar_one_or_none()
                if execution is None or execution.task is None:
                    return {"ok": False, "reason": "execution_not_found"}
                task = execution.task
                if is_client and _closed_kind(execution, is_client=True) is not None:
                    # 拉取期间已被中止（任务删除/超时）：不再对比、不写回
                    return {"ok": False, "reason": "aborted", "execution_id": execution_id}
                if is_client:
                    if ids is None:
                        compare = {"passed": False, "diffCount": 0, "diffs": [], "error": MISSING_DATA}
                        execution.compare_json_result = format_compare_json_result(compare)
                    elif download_error:
                        detail = (
                            download_error
                            if str(download_error).startswith("JSON 超过上限")
                            else f"本地 JSON 准备失败: {download_error}"
                        )
                        compare = {
                            "passed": False,
                            "diffCount": 0,
                            "diffs": [],
                            "error": detail,
                        }
                        execution.compare_json_result = format_compare_json_result(compare)
                    elif online_path is not None and offline_path is not None and offline_path.exists():
                        execution.phase = ExecutionPhase.COMPARING.value
                        db.commit()
                        db.refresh(execution)
                        online_id, offline_id = ids
                        mark = time.perf_counter()
                        try:
                            with lane_ceiling_scope(lane_ceiling(lane_name or "small")):
                                compare = compare_json_files(
                                    online_path,
                                    offline_path,
                                    online_engineering_id=online_id,
                                    offline_engineering_id=offline_id,
                                    execution_id=execution_id,
                                    local_only=True,
                                )
                        except RerouteLane as exc:
                            save_pair_bytes(online_id, offline_id, exc.nbytes)
                            route = decide_route(_current_queue(self), exc.nbytes)
                            if route and route != "reject":
                                task_id = _reroute(execution_id, route)
                                return {
                                    "ok": True,
                                    "reason": "reroute",
                                    "queue": route,
                                    "bytes": exc.nbytes,
                                    "celery_task_id": task_id,
                                }
                            compare = {
                                "passed": False,
                                "diffCount": 0,
                                "diffs": [],
                                "error": f"JSON 超过上限 {exc.nbytes} 字节，已拒绝解析",
                            }
                        except OversizedJson as exc:
                            compare = {
                                "passed": False,
                                "diffCount": 0,
                                "diffs": [],
                                "error": str(exc),
                            }
                        timing["compare"] = round(time.perf_counter() - mark, 3)
                        timing.update(oss_fetch_stats())
                        # 对比期间可能已被中止（任务删除/超时）：重读后丢弃本次结果
                        db.refresh(execution)
                        if _closed_kind(execution, is_client=True) is not None:
                            return {"ok": False, "reason": "aborted", "execution_id": execution_id}
                        if compare.get("typeCounts") and not compare.get("error"):
                            execution.type_counts = compare["typeCounts"]
                        execution.compare_json_result = format_compare_json_result(compare)
                    execution.phase = ExecutionPhase.DONE.value
                    db.flush()
                    locked_task = db.execute(
                        select(TestTask).where(TestTask.id == task.id).with_for_update()
                    ).scalar_one()
                    _mark_completed_if_ready(db, locked_task, execution)
                    db.commit()
                    should_cleanup = True
                    _release_pair_locks(execution, orig_ids)
                    continue_catalog_run(execution.schedule_id)
                    timing["total"] = round(time.perf_counter() - started, 3)
                    logger.info("execute timing execution_id=%s %s", execution_id, timing)
                    return {"ok": True, "execution_id": execution.id, "timing": timing}
    except Retry:
        raise
    except Exception as exc:
        try:
            raise self.retry(exc=exc, countdown=5)
        except MaxRetriesExceededError:
            failed_row = None
            with SyncSessionLocal() as db:
                failed = db.execute(
                    select(TaskExecution)
                    .where(TaskExecution.id == execution_id)
                    .options(selectinload(TaskExecution.task))
                ).scalar_one_or_none()
                if failed is not None:
                    is_client_failed = is_client_upload(failed.task)
                    if not execution_is_finished(failed, is_client=is_client_failed):
                        fail_close_execution(failed, str(exc))
                        db.flush()
                    if failed.task is not None:
                        locked_task = db.execute(
                            select(TestTask).where(TestTask.id == failed.task.id).with_for_update()
                        ).scalar_one()
                        _mark_completed_if_ready(db, locked_task, failed)
                    failed_row = failed
                    db.commit()
            should_cleanup = True
            if failed_row is not None:
                _release_pair_locks(failed_row, orig_ids)
                continue_catalog_run(failed_row.schedule_id)
            return {"ok": False, "reason": str(exc)}
    finally:
        if should_cleanup:
            mark = time.perf_counter()
            finalize_execution_json(execution_id)
            logger.info(
                "execute cleanup execution_id=%s finalize=%.3fs",
                execution_id,
                time.perf_counter() - mark,
            )
