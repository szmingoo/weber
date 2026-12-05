from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SyncSessionLocal
from app.models import CatalogRun, ScheduledTask, TaskExecution, TaskStatus, TestClientData, TestTask
from app.services.dingtalk_notify import notify_catalog_round
from app.services.client_reparse_guard import compare_gate
from app.services.execution_phase import COMPARE_OPEN
from app.services.pair_queue import dispatch_next_for_pair
from app.services.redis_locks import LOCK_NS, redis_client
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)

_OPEN = COMPARE_OPEN
_PENDING_TTL = 86400


def _pending_key(schedule_id: int) -> str:
    return f"{LOCK_NS}:catalog:pending:{schedule_id}"


def _processing_key(schedule_id: int) -> str:
    return f"{LOCK_NS}:catalog:processing:{schedule_id}"


def _fill_lock_key(schedule_id: int) -> str:
    return f"{LOCK_NS}:catalog:fill:{schedule_id}"


def catalog_window() -> int:
    lanes = (
        int(settings.json_lane_small_concurrency),
        int(settings.json_lane_medium_concurrency),
        int(settings.json_lane_large_concurrency),
    )
    return max(1, sum(max(1, item) for item in lanes))


def catalog_pending_count(schedule_id: int) -> int:
    client = redis_client()
    return int(client.llen(_pending_key(schedule_id)) or 0) + int(client.llen(_processing_key(schedule_id)) or 0)


def clear_catalog_queue(schedule_id: int) -> None:
    redis_client().delete(_pending_key(schedule_id), _processing_key(schedule_id), _fill_lock_key(schedule_id))


def _open_count(db: Session, schedule_id: int) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(TaskExecution)
            .where(TaskExecution.schedule_id == schedule_id, _OPEN)
        )
        or 0
    )


def _all_open_stale(db: Session, schedule_id: int) -> bool:
    """当前 schedule 下是否还有“仍在正常进行中”的 open 执行。

    用于轮次收尾判定：待派发队列已空、但仍有 open 执行时，如果全部都已超过超时
    阈值（即卡死、将由 close_stale 兜底关闭），则视为本轮可结束并推送通知，
    而不是无限期等待永远不结束的卡死执行（“轮次未跑完就不发通知”的兜底）。
    """
    cutoff = shanghai_now() - timedelta(seconds=max(60, int(settings.stale_execution_seconds)))
    live = db.scalar(
        select(func.count())
        .select_from(TaskExecution)
        .where(TaskExecution.schedule_id == schedule_id, _OPEN, TaskExecution.execution_time >= cutoff)
    )
    return int(live or 0) == 0


def notify_round_once(db: Session, schedule_id: int, run_id: int | None) -> bool:
    """本轮收尾时推送钉钉通知，且每个轮次只推一次。

    幂等哨兵是 catalog_runs.notified_at，而不是 task.status 的状态跃迁：
    workers.tasks._mark_completed_if_ready / execution_guard.refresh_running_tasks 会在最后一个
    execution 完成时抢先把 status 写成 COMPLETED，使「跃迁」在通知分支读到之前就被消费掉，
    结果是客户端上传轮次永远推不出通知。

    notified_at 只在真正投递成功后才写：webhook 未配置或被机器人拒收时保持 NULL，
    配置修好后任何一次后续收尾（或 close_stale_executions 兜底）会自动补发。
    """
    if run_id is None:
        return False
    run = db.get(CatalogRun, run_id)
    if run is None or run.notified_at is not None:
        return False
    try:
        sent = notify_catalog_round(db, schedule_id, run_id)
    except Exception:
        logger.exception("catalog notify crashed schedule=%s run=%s", schedule_id, run_id)
        return False
    if not sent:
        return False
    # 重新取值：notify 内部有查询，避免拿到过期实例
    fresh = db.get(CatalogRun, run_id)
    if fresh is None:
        return False
    fresh.notified_at = shanghai_now()
    db.commit()
    logger.info("catalog round notified schedule=%s run=%s", schedule_id, run_id)
    return True


def _claim_pending(client, schedule_id: int) -> str | None:
    pending = _pending_key(schedule_id)
    processing = _processing_key(schedule_id)
    raw = client.lmove(pending, processing, "LEFT", "RIGHT")
    if raw:
        client.expire(processing, _PENDING_TTL)
        client.expire(pending, _PENDING_TTL)
    return raw


def _ack_processing(client, schedule_id: int, raw: str) -> None:
    client.lrem(_processing_key(schedule_id), 1, raw)


def _reclaim_processing(db: Session, schedule_id: int) -> None:
    client = redis_client()
    processing = _processing_key(schedule_id)
    pending = _pending_key(schedule_id)
    items = client.lrange(processing, 0, -1) or []
    for raw in items:
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            client.lrem(processing, 1, raw)
            continue
        if not isinstance(item, dict):
            client.lrem(processing, 1, raw)
            continue
        online_id = str(item.get("online") or "")
        offline_id = str(item.get("offline") or "")
        exists = db.execute(
            select(TaskExecution.id).where(
                TaskExecution.schedule_id == schedule_id,
                _OPEN,
                TaskExecution.online_engineering_id == online_id,
                TaskExecution.offline_engineering_id == offline_id,
            ).limit(1)
        ).first()
        if exists:
            client.lrem(processing, 1, raw)
            continue
        pipe = client.pipeline()
        pipe.lrem(processing, 1, raw)
        pipe.lpush(pending, raw)
        pipe.expire(pending, _PENDING_TTL)
        pipe.execute()


def _resolve_catalog_run_id(db: Session, schedule_id: int, now: datetime, create: bool) -> int | None:
    """取该 schedule 最近一轮 catalog_run 的 id；没有时按需新建（用于延续窗口）。"""
    run = db.execute(
        select(CatalogRun).where(CatalogRun.schedule_id == schedule_id).order_by(CatalogRun.id.desc())
    ).scalars().first()
    if run is not None:
        return run.id
    if not create:
        return None
    run = CatalogRun(schedule_id=schedule_id, started_at=now)
    db.add(run)
    db.flush()
    return run.id


def start_catalog_run(db: Session, schedule_id: int, task: TestTask, now: datetime) -> dict[str, int]:
    if not compare_gate(db):
        return {"queued": 0, "dispatched": 0, "reparse_busy": 1}
    data_rows = db.execute(
        select(TestClientData).order_by(TestClientData.id.asc()).execution_options(populate_existing=True)
    ).scalars().all()
    client = redis_client()
    pending = _pending_key(schedule_id)
    client.delete(pending, _processing_key(schedule_id))
    # 每次定时触发建一条新轮次记录，作为本次报告的边界。
    run = CatalogRun(schedule_id=schedule_id, started_at=now)
    db.add(run)
    db.flush()
    run_id = run.id
    payloads = []
    for data in data_rows:
        if not data.online_engineering_id or not data.offline_engineering_id:
            continue
        payloads.append(
            json.dumps(
                {
                    "name": data.name,
                    "online": data.online_engineering_id,
                    "offline": data.offline_engineering_id,
                },
                ensure_ascii=False,
            )
        )
    if payloads:
        client.rpush(pending, *payloads)
        client.expire(pending, _PENDING_TTL)
    if not payloads:
        logger.warning("schedule %s due but test_client_data is empty", schedule_id)
        task.status = TaskStatus.COMPLETED
        return {"queued": 0, "dispatched": 0}
    task.status = TaskStatus.RUNNING
    db.commit()
    return fill_catalog_window(db, schedule_id, task, now, run_id=run_id)


def fill_catalog_window(
    db: Session,
    schedule_id: int,
    task: TestTask,
    now: datetime | None = None,
    run_id: int | None = None,
) -> dict[str, int]:
    if not compare_gate(db):
        return {"queued": 0, "dispatched": 0, "reparse_busy": 1}
    now = now or shanghai_now()
    if run_id is None:
        # 延续窗口：复用当前轮次；不存在则补建一条，保证 execution 都能挂到轮次上。
        run_id = _resolve_catalog_run_id(db, schedule_id, now, create=True)
    client = redis_client()
    lock_key = _fill_lock_key(schedule_id)
    if not client.set(lock_key, "1", nx=True, ex=30):
        return {"queued": 0, "dispatched": 0}
    try:
        # 复核任务未被删除：删除会锁任务行，这里 FOR UPDATE 与其串行化，
        # 避免「删除刚提交、本侧又补出新执行」的幽灵轮次
        fresh_task = db.execute(
            select(TestTask)
            .where(TestTask.id == task.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if fresh_task is None or fresh_task.delete:
            clear_catalog_queue(schedule_id)
            return {"queued": 0, "dispatched": 0}
        task = fresh_task
        # 复核排期未被删除：删除排期会先锁排期行再软删；这里 FOR UPDATE 与其串行化，
        # 避免「排期刚删除、本侧又补出新执行」的幽灵轮次
        fresh_schedule = db.execute(
            select(ScheduledTask)
            .where(ScheduledTask.id == schedule_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if fresh_schedule is None or fresh_schedule.delete:
            clear_catalog_queue(schedule_id)
            return {"queued": 0, "dispatched": 0}
        _reclaim_processing(db, schedule_id)
        need = catalog_window() - _open_count(db, schedule_id)
        if need <= 0:
            return {"queued": 0, "dispatched": 0}
        claimed: list[tuple[str, dict]] = []
        for _ in range(need):
            raw = _claim_pending(client, schedule_id)
            if not raw:
                break
            try:
                item = json.loads(raw)
            except json.JSONDecodeError:
                _ack_processing(client, schedule_id, raw)
                continue
            if isinstance(item, dict):
                claimed.append((raw, item))
            else:
                _ack_processing(client, schedule_id, raw)
        if not claimed:
            open_count = _open_count(db, schedule_id)
            if open_count == 0:
                if task.status != TaskStatus.COMPLETED:
                    task.status = TaskStatus.COMPLETED
                    db.commit()
                # 本轮巡检已完成：推送钉钉通知（幂等见 notify_round_once，不再依赖 task.status 跃迁）
                notify_round_once(db, schedule_id, run_id)
            elif _all_open_stale(db, schedule_id):
                # 轮次已无待派发任务，剩余 open 执行均已超时卡死（将由 close_stale
                # 兜底关闭），提前推送本轮通知，避免“卡住就不发通知”。
                notify_round_once(db, schedule_id, run_id)
            return {"queued": 0, "dispatched": 0}
        task.status = TaskStatus.RUNNING
        pairs: set[tuple[str, str]] = set()
        for _raw, item in claimed:
            online_id = str(item.get("online") or "")
            offline_id = str(item.get("offline") or "")
            from app.services.comparison_environment import selected_environment, selected_labels
            from app.services.client_json_artifacts import prepared_pair_run
            environment = selected_environment(db)
            execution = TaskExecution(
                task_id=task.id,
                execution_time=now,
                data_name=item.get("name"),
                online_engineering_id=online_id or None,
                offline_engineering_id=offline_id or None,
                schedule_id=schedule_id,
                catalog_run_id=run_id,
                comparison_environment=environment,
                environment_labels=selected_labels(db),
                json_source_run_id=prepared_pair_run(db, environment, online_id, offline_id),
            )
            db.add(execution)
            db.flush()
            if online_id and offline_id:
                pairs.add((online_id, offline_id))
        db.commit()
        for raw, _item in claimed:
            _ack_processing(client, schedule_id, raw)
        dispatched = 0
        for online_id, offline_id in pairs:
            try:
                if dispatch_next_for_pair(online_id, offline_id):
                    dispatched += 1
            except Exception:
                logger.exception(
                    "catalog schedule %s failed to dispatch pair %s / %s",
                    schedule_id,
                    online_id,
                    offline_id,
                )
        return {"queued": len(claimed), "dispatched": dispatched}
    finally:
        client.delete(lock_key)


def continue_catalog_run(schedule_id: int | None) -> dict[str, int] | None:
    if not schedule_id:
        return None
    with SyncSessionLocal() as db:
        execution = db.execute(
            select(TaskExecution)
            .where(TaskExecution.schedule_id == schedule_id)
            .order_by(TaskExecution.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        task = db.get(TestTask, execution.task_id) if execution is not None else None
        schedule = db.get(ScheduledTask, schedule_id)
        if task is None or task.delete or schedule is None or schedule.delete:
            pending = catalog_pending_count(schedule_id)
            if pending:
                logger.warning(
                    "catalog schedule %s has %s pending but task/schedule is gone/deleted", schedule_id, pending
                )
                clear_catalog_queue(schedule_id)
            return None
        return fill_catalog_window(db, schedule_id, task)
