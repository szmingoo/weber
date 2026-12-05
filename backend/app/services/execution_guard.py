from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, selectinload

from app.compare.json_compare import format_compare_json_result
from app.config import settings
from app.models import ExecutionPhase, TaskExecution, TaskStatus, TestClientData, TestTask
from app.services.execution_phase import COMPARE_OPEN, execution_compare_finished
from app.services.pair_queue import release_and_dispatch_ids
from app.services.schedule_timing import shanghai_now

TASK_BUSY = "任务执行中"
TASK_BUSY_ENTRY = "任务执行中，不能录入数据"
TASK_BUSY_EDIT = "任务执行中，不能编辑"
TASK_ABORT_ERROR = "任务已删除，执行已中止"
SCHEDULE_ABORT_ERROR = "定时巡检已删除，执行已中止"
CATALOG_BUSY = "目录更新中，请稍后重试"
STALE_EXECUTION_ERROR = "执行超时"

_OPEN = COMPARE_OPEN


def execution_is_finished(execution: TaskExecution, *, is_client: bool = False) -> bool:
    finished = execution_compare_finished(execution)
    if not finished or not is_client:
        return finished
    phase = (execution.phase or "").strip()
    if phase in {ExecutionPhase.DONE.value, ExecutionPhase.FAILED.value}:
        return True
    return bool(execution.compare_json_result and execution.compare_json_result.strip())


def fail_close_execution(execution: TaskExecution, message: str) -> None:
    # 失败原因只落在 compare_json_result.error，不再写 AI 总结列
    execution.compare_json_result = format_compare_json_result(
        {"passed": False, "diffCount": 0, "diffs": [], "error": message}
    )
    execution.phase = ExecutionPhase.FAILED.value


def _open_execution_query(task_id: int, except_id: int | None = None):
    query = select(TaskExecution.id).where(TaskExecution.task_id == task_id, _OPEN)
    if except_id is not None:
        query = query.where(TaskExecution.id != except_id)
    return query.limit(1)


def has_open_execution(db: Session, task_id: int, except_id: int | None = None) -> bool:
    return db.execute(_open_execution_query(task_id, except_id)).first() is not None


async def has_open_execution_async(db: AsyncSession, task_id: int, except_id: int | None = None) -> bool:
    return (await db.scalar(_open_execution_query(task_id, except_id))) is not None


def refresh_running_tasks(db: Session) -> None:
    tasks = db.execute(select(TestTask).where(TestTask.status == TaskStatus.RUNNING, TestTask.delete.is_(False))).scalars().all()
    for task in tasks:
        task.status = TaskStatus.RUNNING if has_open_execution(db, task.id) else TaskStatus.COMPLETED


def close_stale_open_executions_for_task(db: Session, task_id: int) -> int:
    """关闭某任务下已过期的 OPEN 执行（execution_time 早于 stale_execution_seconds）。

    仅清理“卡死超时”的执行；未过期的进行中执行保持 OPEN，仍会被 has_open_execution
    判为 busy，不会误杀。供定时巡检 _run_catalog 在 busy 判定前自净，避免上一轮遗留的
    卡死执行长时间把本轮堵在 busy（=“今早没跑”）。

    不提交事务，由调用方统一提交。
    """
    ttl = max(60, int(settings.stale_execution_seconds))
    cutoff = shanghai_now() - timedelta(seconds=ttl)
    rows = (
        db.execute(
            select(TaskExecution)
            .where(
                TaskExecution.task_id == task_id,
                _OPEN,
                TaskExecution.execution_time.is_not(None),
                TaskExecution.execution_time < cutoff,
            )
        )
        .scalars()
        .all()
    )
    for execution in rows:
        fail_close_execution(execution, STALE_EXECUTION_ERROR)
    db.flush()
    return len(rows)


def close_stale_open_executions(db: Session) -> tuple[int, list[int]]:
    ttl = max(60, int(settings.stale_execution_seconds))
    cutoff = shanghai_now() - timedelta(seconds=ttl)
    rows = (
        db.execute(
            select(TaskExecution)
            .where(_OPEN, TaskExecution.execution_time.is_not(None), TaskExecution.execution_time < cutoff)
            .options(selectinload(TaskExecution.task))
        )
        .scalars()
        .all()
    )
    closed = 0
    pairs: list[tuple[str, str]] = []
    schedule_ids: list[int] = []
    for execution in rows:
        fail_close_execution(execution, STALE_EXECUTION_ERROR)
        if execution.schedule_id:
            schedule_ids.append(execution.schedule_id)
        if execution.online_engineering_id and execution.offline_engineering_id:
            pairs.append((str(execution.online_engineering_id), str(execution.offline_engineering_id)))
        closed += 1
    db.flush()
    refresh_running_tasks(db)
    db.commit()
    seen: set[tuple[str, str]] = set()
    for pair in pairs:
        if pair in seen:
            continue
        seen.add(pair)
        release_and_dispatch_ids(*pair)
    return closed, schedule_ids


async def resolve_catalog_row(db: AsyncSession, data_id: int | None, name: str | None = None) -> TestClientData | None:
    if data_id is not None:
        data = await db.get(TestClientData, data_id)
        if data is not None:
            return data
    if name and name.strip():
        return await db.scalar(select(TestClientData).where(TestClientData.name == name.strip()).limit(1))
    return None
