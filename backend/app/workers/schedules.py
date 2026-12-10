from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from app.database import SyncSessionLocal
from app.models import ScheduledTask, TaskExecution
from app.services.execution_guard import (
    STALE_EXECUTION_ERROR,
    close_stale_open_executions,
    fail_close_execution,
)
from app.services.execution_phase import COMPARE_OPEN
from app.services.execution_snapshot import purge_stale_execution_json as purge_execution_json
from app.services.api_test_case_files import ALL_REFERENCED_PATHS_SQL
from app.services.api_test_file_storage import cleanup_uploads
from app.services.schedule_catalog import is_api_cases_run
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import celery_app

import logging

logger = logging.getLogger(__name__)


@celery_app.task(name="recycle_api_test_uploads")
def recycle_api_test_uploads() -> dict[str, int | bool | str]:
    """每日兜底回收接口测试的上传文件。

    删除对象：
    - staging/ 下超过 TTL 的临时文件（上传后没被任何用例引用）
    - 已经不再被任何接口 / 用例配置引用的孤儿文件
    """
    ttl_hours = 24.0
    try:
        with SyncSessionLocal() as db:
            rows = db.execute(ALL_REFERENCED_PATHS_SQL).fetchall()
            referenced = {str(row[0]) for row in rows if row and row[0]}
    except Exception:
        logger.exception("collect referenced api-test files failed")
        return {"ok": False, "reason": "collect_failed"}
    stats = cleanup_uploads(referenced, max_age_hours=ttl_hours, apply=True)
    cleaned = len(stats["staging_removed"]) + len(stats["orphan_removed"])
    if cleaned:
        logger.info(
            "recycled api-test uploads: staging=%s orphan=%s freed=%s bytes",
            len(stats["staging_removed"]),
            len(stats["orphan_removed"]),
            stats["freed_bytes"],
        )
    return {
        "ok": True,
        "referenced": len(referenced),
        "staging_removed": len(stats["staging_removed"]),
        "orphan_removed": len(stats["orphan_removed"]),
        "freed_bytes": int(stats["freed_bytes"]),
    }


@celery_app.task(name="purge_stale_execution_json")
def purge_stale_execution_json() -> dict[str, int]:
    """清掉已结束执行留下的 JSON。"""
    return purge_execution_json()


@celery_app.task(name="close_stale_executions")
def close_stale_executions() -> dict[str, int]:
    """关闭超时的未结束执行（接口自动化定时巡检的执行收尾）。"""
    with SyncSessionLocal() as db:
        closed, _ = close_stale_open_executions(db)
    return {"closed": int(closed or 0)}


@celery_app.task(name="run_scheduled_task")
def run_scheduled_task(schedule_id: int) -> dict[str, int | str | bool]:
    # 有接口的用例正被占用（生成/执行/增删）时，定时任务滞后（本轮跳过，等下一次调度）
    from app.services.case_gen_lock import any_cases_busy

    now = shanghai_now()
    with SyncSessionLocal() as db:
        row = db.execute(
            select(ScheduledTask)
            .where(ScheduledTask.id == schedule_id)
            .options(selectinload(ScheduledTask.task))
        ).scalar_one_or_none()
        if row is None or not row.enabled or row.delete:
            return {"ok": False, "reason": "missing"}
        task = row.task
        if task is None or task.delete:
            row.enabled = False
            row.updated_at = now
            db.commit()
            return {"ok": False, "reason": "deleted"}
        is_api = is_api_cases_run(row)
        row_id = row.id

    try:
        if any_cases_busy():
            _advance_clock(row, now)
            return {"ok": False, "reason": "cases_busy"}
        if is_api:
            from app.services.api_case_runner import run_all_api_cases
            from app.services.dingtalk_notify import notify_api_cases_run

            stats = run_all_api_cases(row_id)
            _advance_clock(row, now)
            # 仅定时触发的轮次推送钉钉通知（手动执行走 run_all_api_cases(None)，不经过这里）
            notify_api_cases_run(row, stats)
            return {"ok": True, **stats}
        _disable_schedule(row, now)
        _advance_clock(row, now)
        return {"ok": False, "reason": "unsupported"}
    except Exception:
        logger.exception("scheduled task %s crashed; advancing clock", schedule_id)
        _advance_clock(row, now)
        return {"ok": False, "reason": "error"}


def _advance_clock(row: ScheduledTask, now: datetime) -> None:
    """Consume the current scheduled slot, including skipped and failed runs."""
    row.last_run_at = now
    row.updated_at = now
    try:
        with SyncSessionLocal() as db:
            db.execute(
                update(ScheduledTask)
                .where(ScheduledTask.id == row.id)
                .values(last_run_at=now, updated_at=now)
            )
            db.commit()
    except Exception:
        logger.exception("failed to advance clock for schedule %s", row.id)


def _disable_schedule(row: ScheduledTask, now: datetime) -> None:
    row.enabled = False
    row.updated_at = now
    try:
        with SyncSessionLocal() as db:
            db.execute(
                update(ScheduledTask)
                .where(ScheduledTask.id == row.id)
                .values(enabled=False, updated_at=now)
            )
            db.commit()
    except Exception:
        logger.exception("failed to disable schedule %s", schedule_id)
