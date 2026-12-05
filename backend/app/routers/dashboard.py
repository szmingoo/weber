from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models import (
    ApiCaseRun,
    ApiInterface,
    ApiTestCase,
    PerfReport,
    ScheduledTask,
    TaskExecution,
    TaskStatus,
    TestTask,
)
from app.schemas import (
    DashboardStatsOut,
    UpcomingScheduleOut,
    TrendDayOut,
    TrendRecentOut,
    schedule_rule_text,
)
from app.services.execution_phase import COMPARE_FINISHED, execution_result_label
from app.services.schedule_catalog import schedule_label
from app.services.schedule_timing import next_run_at, shanghai_now

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

# Current-task cards hide system holder tasks (catalog schedule).
# Execution history / trends must still count those runs.
_USER_VISIBLE_TASK = (TestTask.delete.is_(False)) & (TestTask.system_owned.is_(False))
_COUNTED_EXECUTION_TASK = TestTask.delete.is_(False)
_HAS_COMPARE = TaskExecution.compare_json_result.is_not(None) & (TaskExecution.compare_json_result != "")
_PASSED_COMPARE = TaskExecution.compare_json_result.contains('"result": "通过"')
# Same as /api/executions?result=不通过：已完成且有对比结果、且不是通过。
_FAILED_COMPARE = COMPARE_FINISHED & _HAS_COMPARE & ~_PASSED_COMPARE


def include_in_execution_stats(*, deleted: bool, system_owned: bool) -> bool:
    # Catalog schedule runs hang off system_owned holders; still count them.
    _ = system_owned
    return not deleted


def include_in_current_task_stats(*, deleted: bool, system_owned: bool) -> bool:
    return not deleted and not system_owned


def _execution_status(execution: TaskExecution) -> str:
    label = execution_result_label(execution)
    if label == "通过":
        return "passed"
    if label == "不通过":
        return "failed"
    return "other"


async def _upcoming_schedules(db: AsyncSession, now) -> list[UpcomingScheduleOut]:
    rows = (
        await db.execute(
            select(ScheduledTask)
            .where(ScheduledTask.enabled.is_(True), ScheduledTask.delete.is_(False))
            .options(
                selectinload(ScheduledTask.task),
            )
        )
    ).scalars().all()
    items: list[UpcomingScheduleOut] = []
    for row in rows:
        task = row.task
        if task is None or task.delete:
            continue
        nxt = next_run_at(row, now)
        items.append(
            UpcomingScheduleOut(
                id=row.id,
                task_name=schedule_label(row),
                rule=schedule_rule_text(
                    row.schedule_type, row.hour, row.minute, row.weekday, row.interval_hours
                ),
                last_run_at=row.last_run_at,
                next_run_at=nxt,
                overdue=nxt is not None and nxt <= now,
            )
        )
    items.sort(key=lambda item: (item.next_run_at is None, item.next_run_at or now, item.id))
    return items[:20]


async def _trend(db: AsyncSession, now) -> tuple[list[TrendDayOut], list[TrendRecentOut]]:
    start = (now - timedelta(days=9)).replace(hour=0, minute=0, second=0, microsecond=0)
    # 趋势只展示定时巡检：接口定时巡检与数据对比巡检都落在 task_executions.schedule_id 非空。
    _scheduled = TaskExecution.schedule_id.is_not(None)
    day_rows = (
        await db.execute(
            select(TaskExecution)
            .join(TestTask, TestTask.id == TaskExecution.task_id)
            .where(TaskExecution.execution_time >= start, _COUNTED_EXECUTION_TASK, _scheduled)
        )
    ).scalars().all()
    by_date = {
        (now - timedelta(days=offset)).date().isoformat(): TrendDayOut(
            date=(now - timedelta(days=offset)).date().isoformat(),
            passed=0,
            failed=0,
        )
        for offset in range(9, -1, -1)
    }
    for execution in day_rows:
        if execution.execution_time is None:
            continue
        key = execution.execution_time.date().isoformat()
        bucket = by_date.get(key)
        if bucket is None:
            continue
        status = _execution_status(execution)
        if status == "passed":
            bucket.passed += 1
        elif status == "failed":
            bucket.failed += 1

    # 接口自动化定时巡检：记录在 api_case_runs。整轮只要有一个 case 失败就算失败，否则成功。
    api_runs = (
        await db.execute(
            select(ApiCaseRun)
            .where(ApiCaseRun.schedule_id.is_not(None), ApiCaseRun.ran_at >= start)
        )
    ).scalars().all()
    for run in api_runs:
        bucket = by_date.get(run.ran_at.date().isoformat())
        if bucket is None:
            continue
        if run.failed and run.failed > 0:
            bucket.failed += 1
        else:
            bucket.passed += 1

    exec_recent = (
        await db.execute(
            select(TaskExecution)
            .join(TestTask, TestTask.id == TaskExecution.task_id)
            .where(_COUNTED_EXECUTION_TASK, _scheduled)
            .order_by(TaskExecution.id.desc())
            .limit(50)
        )
    ).scalars().all()
    api_recent = (
        await db.execute(
            select(ApiCaseRun)
            .where(ApiCaseRun.schedule_id.is_not(None))
            .order_by(ApiCaseRun.id.desc())
            .limit(50)
        )
    ).scalars().all()
    # 合并两类定时巡检，按执行时间倒序取最近 50 条。
    combined: list[tuple] = []
    for e in exec_recent:
        combined.append((e.execution_time, e.id, _execution_status(e), "execution", e.schedule_id))
    for r in api_recent:
        st = "failed" if (r.failed or 0) > 0 else "passed"
        combined.append((r.ran_at, r.id, st, "api_case", r.schedule_id))
    combined.sort(key=lambda x: (x[0] is not None, x[0] or datetime.min), reverse=True)
    combined = combined[:50]
    recent = [
        TrendRecentOut(id=c[1], execution_time=c[0], status=c[2], kind=c[3], schedule_id=c[4])
        for c in reversed(combined)
    ]
    return list(by_date.values()), recent


@router.get("/stats", response_model=DashboardStatsOut)
async def dashboard_stats(db: AsyncSession = Depends(get_db)):
    now = shanghai_now()
    current_rows = await db.execute(
        select(TestTask.status, func.count())
        .where(_USER_VISIBLE_TASK)
        .group_by(TestTask.status)
    )
    current_by_status = {int(status): int(count) for status, count in current_rows.all()}
    current_total = sum(current_by_status.values())

    # 总执行数：与通过/不通过同一口径（含定时巡检挂在 system_owned 上的执行）。
    history_total = int(
        await db.scalar(
            select(func.count(TaskExecution.id))
            .join(TestTask, TestTask.id == TaskExecution.task_id)
            .where(_COUNTED_EXECUTION_TASK)
        )
        or 0
    )
    history_completed = history_total
    history_passed = int(
        await db.scalar(
            select(func.count())
            .select_from(TaskExecution)
            .join(TestTask, TestTask.id == TaskExecution.task_id)
            .where(_COUNTED_EXECUTION_TASK, COMPARE_FINISHED, _PASSED_COMPARE)
        )
        or 0
    )
    history_failed = int(
        await db.scalar(
            select(func.count())
            .select_from(TaskExecution)
            .join(TestTask, TestTask.id == TaskExecution.task_id)
            .where(_COUNTED_EXECUTION_TASK, _FAILED_COMPARE)
        )
        or 0
    )
    interface_total = int(
        await db.scalar(select(func.count(ApiInterface.id)).where(ApiInterface.delete.is_(False))) or 0
    )
    case_total = int(
        await db.scalar(select(func.count(ApiTestCase.id)).where(ApiTestCase.delete.is_(False))) or 0
    )
    task_total = int(
        await db.scalar(
            select(func.count(TestTask.id)).where(TestTask.delete.is_(False), TestTask.system_owned.is_(False))
        )
        or 0
    )
    perf_total = int(
        await db.scalar(
            select(func.count(PerfReport.id))
            .select_from(PerfReport)
            .join(ApiInterface, ApiInterface.id == PerfReport.interface_id)
            .where(ApiInterface.delete.is_(False))
        )
        or 0
    )
    upcoming = await _upcoming_schedules(db, now)
    trend_days, trend_recent = await _trend(db, now)

    return DashboardStatsOut(
        current_total=current_total,
        current_running=current_by_status.get(TaskStatus.RUNNING, 0),
        current_completed=current_by_status.get(TaskStatus.COMPLETED, 0),
        current_failed=0,
        history_total=history_total,
        history_completed=history_completed,
        history_passed=history_passed,
        history_failed=history_failed,
        interface_total=interface_total,
        case_total=case_total,
        task_total=task_total,
        perf_total=perf_total,
        upcoming_schedules=upcoming,
        trend_days=trend_days,
        trend_recent=trend_recent,
    )
