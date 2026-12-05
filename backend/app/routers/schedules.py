from datetime import datetime
import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models import ScheduleTarget, ScheduledTask, TaskExecution, TestTask
from app.services.capability import CAPABILITY_NOT_OPEN, schedule_target_open
from app.services.catalog_run import catalog_pending_count, clear_catalog_queue
from app.services.execution_guard import (
    SCHEDULE_ABORT_ERROR,
    fail_close_execution,
)
from app.services.execution_phase import COMPARE_OPEN
from app.services.pair_queue import release_aborted_pair
from app.services.schedule_catalog import (
    SUPPORTED_CATALOG_TARGETS,
    ensure_client_upload_task,
    is_api_cases_run,
    is_catalog_run,
    schedule_label,
)
from app.services.schedule_timing import timing_changed
from app.schemas import (
    ScheduleCreate,
    ScheduleListOut,
    ScheduleOut,
    ScheduleUpdate,
    schedule_rule_text,
)

router = APIRouter(prefix="/api/schedules", tags=["schedules"])

logger = logging.getLogger(__name__)

SCHEDULE_TIMING_BUSY = "定时巡检执行中，不能修改定时方式"


def _shanghai_now() -> datetime:
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)


async def _round_started(db: AsyncSession, schedule_id: int) -> bool:
    if await asyncio.to_thread(catalog_pending_count, schedule_id):
        return True
    open_id = await db.scalar(
        select(TaskExecution.id).where(TaskExecution.schedule_id == schedule_id, COMPARE_OPEN).limit(1)
    )
    return open_id is not None


def _task_options():
    return (
        selectinload(ScheduledTask.task).selectinload(TestTask.test_data),
    )


def _to_out(row: ScheduledTask) -> ScheduleOut:
    task = row.task
    deleted = task is None or bool(task.delete)
    return ScheduleOut(
        id=row.id,
        task_id=row.task_id,
        task_name=schedule_label(row),
        task_deleted=deleted,
        catalog_run=bool(is_catalog_run(row)),
        target=row.target,
        schedule_type=row.schedule_type,
        hour=row.hour,
        minute=row.minute,
        weekday=row.weekday,
        interval_hours=row.interval_hours,
        enabled=bool(row.enabled),
        rule=schedule_rule_text(row.schedule_type, row.hour, row.minute, row.weekday, row.interval_hours),
        last_run_at=row.last_run_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _get_or_404(db: AsyncSession, schedule_id: int) -> ScheduledTask:
    result = await db.execute(
        select(ScheduledTask)
        .where(ScheduledTask.id == schedule_id, ScheduledTask.delete.is_(False))
        .options(*_task_options())
    )
    row = result.scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="定时巡检不存在")
    return row


async def _load_schedules(db: AsyncSession) -> list[ScheduledTask]:
    result = await db.execute(
        select(ScheduledTask)
        .where(ScheduledTask.delete.is_(False))
        .options(*_task_options())
        .order_by(ScheduledTask.id.asc())
    )
    return list(result.scalars().all())


async def _assert_unique_catalog_target(
    db: AsyncSession,
    target: str,
    exclude_id: int | None = None,
) -> None:
    for row in await _load_schedules(db):
        if exclude_id is not None and row.id == exclude_id:
            continue
        if is_catalog_run(row) and row.target == target:
            raise HTTPException(status_code=400, detail="存在同样的定时巡检")


def _require_supported_target(target: str) -> None:
    if target not in SUPPORTED_CATALOG_TARGETS or not schedule_target_open(target):
        raise HTTPException(status_code=400, detail=CAPABILITY_NOT_OPEN)


@router.get("", response_model=ScheduleListOut)
async def list_schedules(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    rows = await _load_schedules(db)
    total = len(rows)
    display = sorted(rows, key=lambda item: item.id, reverse=True)
    page_rows = display[(page - 1) * page_size : page * page_size]
    items = [_to_out(row) for row in page_rows]
    return ScheduleListOut(items=items, total=total, page=page, page_size=page_size)


@router.post("", response_model=ScheduleOut, status_code=201)
async def create_schedule(payload: ScheduleCreate, db: AsyncSession = Depends(get_db)):
    now = _shanghai_now()
    target = payload.target.value
    task = await ensure_client_upload_task(db)
    if target == ScheduleTarget.API_CASES.value:
        # 接口自动化测试：跑全部未删用例；全局仅允许一个
        if any(row.target == target for row in await _load_schedules(db)):
            raise HTTPException(status_code=400, detail="已存在接口自动化测试定时巡检")
        catalog_run = False
    else:
        _require_supported_target(target)
        await _assert_unique_catalog_target(db, target)
        catalog_run = True
    row = ScheduledTask(
        task_id=task.id,
        schedule_type=payload.schedule_type,
        hour=payload.hour,
        minute=payload.minute if payload.minute is not None else 0,
        weekday=payload.weekday,
        interval_hours=payload.interval_hours,
        enabled=bool(payload.enabled),
        catalog_run=catalog_run,
        target=target,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail="存在同样的定时巡检") from exc
    await db.commit()
    result = await db.execute(
        select(ScheduledTask).where(ScheduledTask.id == row.id).options(*_task_options())
    )
    return _to_out(result.scalar_one())


@router.put("/{schedule_id}", response_model=ScheduleOut)
async def update_schedule(schedule_id: int, payload: ScheduleUpdate, db: AsyncSession = Depends(get_db)):
    row = await _get_or_404(db, schedule_id)
    data = payload.model_dump(exclude_unset=True)
    reset_clock = timing_changed(row, data)
    if reset_clock and await _round_started(db, row.id):
        raise HTTPException(status_code=400, detail=SCHEDULE_TIMING_BUSY)
    if "target" in data and data["target"] is not None:
        new_target = data["target"].value if isinstance(data["target"], ScheduleTarget) else str(data["target"])
        task = await ensure_client_upload_task(db)
        row.task = task
        row.task_id = task.id
        row.target = new_target
        row.online_engineering_id = None
        row.offline_engineering_id = None
        row.data_name = None
        if new_target == ScheduleTarget.API_CASES.value:
            row.catalog_run = False
            if data.get("enabled", row.enabled) and any(
                r.target == new_target and r.id != row.id for r in await _load_schedules(db)
            ):
                raise HTTPException(status_code=400, detail="已存在接口自动化测试定时巡检")
        else:
            _require_supported_target(new_target)
            row.catalog_run = True
            if data.get("enabled", row.enabled):
                await _assert_unique_catalog_target(db, new_target, exclude_id=row.id)
    if data.get("enabled"):
        task = row.task
        if task is None or task.delete:
            raise HTTPException(status_code=400, detail="测试任务已删除，不能启用")
        if not row.target:
            raise HTTPException(status_code=400, detail="请选择测试任务")
        if is_api_cases_run(row):
            if any(r.target == row.target and r.id != row.id for r in await _load_schedules(db)):
                raise HTTPException(status_code=400, detail="已存在接口自动化测试定时巡检")
        else:
            if not is_catalog_run(row):
                raise HTTPException(status_code=400, detail="该定时巡检已不支持")
            _require_supported_target(row.target)
            await _assert_unique_catalog_target(db, row.target, exclude_id=row.id)
    for key, value in data.items():
        if key == "target":
            continue
        setattr(row, key, value)
    now = _shanghai_now()
    row.updated_at = now
    if reset_clock:
        row.last_run_at = None
        row.schedule_anchor_at = now
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail="存在同样的定时巡检") from exc
    await db.commit()
    row = await _get_or_404(db, schedule_id)
    return _to_out(row)


@router.delete("/{schedule_id}", status_code=204)
async def delete_schedule(schedule_id: int, db: AsyncSession = Depends(get_db)):
    # 删除排期不与任何互斥；唯一处理：正在巡检中 → 立即中止本轮未完成执行。
    # 两段式：先锁排期行软删（补窗口复核也持该行锁，天然串行化），
    # 再扫执行中止——「补窗口与删除赛跑」晚提交的窗口执行也会被扫到，不会留下幽灵轮次。
    locked = await db.execute(
        select(ScheduledTask)
        .where(ScheduledTask.id == schedule_id, ScheduledTask.delete.is_(False))
        .with_for_update()
    )
    row = locked.scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="定时巡检不存在")
    row.delete = True
    row.enabled = False
    row.updated_at = _shanghai_now()
    await db.commit()

    # 中止该排期尚未完成的执行（本段只锁执行行、不锁排期行，避免与 worker 收尾交叉死锁）
    open_result = await db.execute(
        select(TaskExecution)
        .where(TaskExecution.schedule_id == schedule_id, COMPARE_OPEN)
        .with_for_update()
    )
    aborted = list(open_result.scalars().all())
    pairs: dict[tuple[str, str], int] = {}
    for execution in aborted:
        fail_close_execution(execution, SCHEDULE_ABORT_ERROR)
        if execution.online_engineering_id and execution.offline_engineering_id:
            pair = (str(execution.online_engineering_id), str(execution.offline_engineering_id))
            # 同一对只保留一个代表：优先已派发（持锁）的执行
            if execution.celery_task_id or pair not in pairs:
                pairs[pair] = execution.id
    if aborted:
        await db.commit()

    # 提交后再收尾：清空该排期的巡检余量队列；释放仍属于中止执行的 pair 锁并链式派发下一单
    await asyncio.to_thread(_post_schedule_delete_cleanup, schedule_id, list(pairs.items()))


def _post_schedule_delete_cleanup(schedule_id: int, pairs: list[tuple[tuple[str, str], int]]) -> None:
    """排期删除后的收尾：清空巡检余量队列；安全释放 pair 锁并链式派发下一单。"""
    clear_catalog_queue(schedule_id)
    for (online_id, offline_id), execution_id in pairs:
        try:
            release_aborted_pair(online_id, offline_id, execution_id)
        except Exception:
            logger.exception("release aborted pair failed online=%s offline=%s", online_id, offline_id)
