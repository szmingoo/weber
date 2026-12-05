from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models import (
    CLIENT_UPLOAD_SUB_TYPES,
    ScheduleTarget,
    TaskExecution,
    TaskType,
    TestTask,
    UploadSubType,
)
from app.schemas import ExecutionListItem, ExecutionListOut, TaskReportOut
from app.services.execution_phase import (
    COMPARE_FINISHED,
    COMPARE_OPEN,
    RESULT_FILTER_VALUES,
    execution_compare_finished,
    execution_result_label,
    open_phase_filter_value,
    report_unavailable_detail,
)
from app.services.schedule_catalog import execution_task_name

router = APIRouter(prefix="/api/executions", tags=["executions"])

_HAS_COMPARE = TaskExecution.compare_json_result.is_not(None) & (TaskExecution.compare_json_result != "")
_NO_COMPARE = or_(TaskExecution.compare_json_result.is_(None), TaskExecution.compare_json_result == "")
_PASSED = TaskExecution.compare_json_result.contains('"result": "通过"')
_TARGET_VALUES = frozenset(item.value for item in ScheduleTarget)
_SOURCE_VALUES = frozenset({"schedule", "manual"})
_NAME_ALIASES = ("定时巡检", "定时计划", "定时任务")


def _name_search_terms(raw: str) -> list[str]:
    text = raw.strip()
    if not text:
        return []
    terms = {text}
    for src in _NAME_ALIASES:
        if src not in text:
            continue
        for dst in _NAME_ALIASES:
            if dst != src:
                terms.add(text.replace(src, dst))
    return list(terms)


def _apply_result_filter(query, result: str):
    phase = open_phase_filter_value(result)
    if phase is not None:
        return query.where(COMPARE_OPEN, TaskExecution.phase == phase)
    if result == "执行中":
        return query.where(COMPARE_OPEN)
    if result == "通过":
        return query.where(COMPARE_FINISHED, _PASSED)
    if result == "不通过":
        return query.where(COMPARE_FINISHED, _HAS_COMPARE, ~_PASSED)
    if result == "已完成":
        return query.where(COMPARE_FINISHED, _NO_COMPARE)
    return query


def _apply_target_filter(query, target: str):
    if target == ScheduleTarget.CLIENT_UPLOAD.value:
        return query.where(
            TestTask.type == TaskType.DATA_UPLOAD,
            TestTask.sub_type.in_(tuple(CLIENT_UPLOAD_SUB_TYPES)),
        )
    if target == ScheduleTarget.CLOUD_UPLOAD.value:
        return query.where(
            TestTask.type == TaskType.DATA_UPLOAD,
            TestTask.sub_type == UploadSubType.CLOUD_UPLOAD.value,
        )
    if target == ScheduleTarget.PROJECTION.value:
        return query.where(TestTask.type == TaskType.PROJECTION)
    if target == ScheduleTarget.EXPORT.value:
        return query.where(TestTask.type == TaskType.EXPORT)
    return query


def _apply_execution_time_range(query, start_date: date | None, end_date: date | None):
    if start_date is not None:
        query = query.where(TaskExecution.execution_time >= datetime.combine(start_date, time.min))
    if end_date is not None:
        # 含 end_date 整天：execution_time < 次日 00:00
        query = query.where(TaskExecution.execution_time < datetime.combine(end_date + timedelta(days=1), time.min))
    return query


def _apply_source_filter(query, source: str):
    if source == "schedule":
        return query.where(TaskExecution.schedule_id.is_not(None))
    if source == "manual":
        return query.where(TaskExecution.schedule_id.is_(None))
    return query


@router.get("", response_model=ExecutionListOut)
async def list_all_executions(
    name: str = Query(default=""),
    result: str = Query(default=""),
    target: str = Query(default=""),
    source: str = Query(default=""),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    task_id: int | None = Query(default=None, ge=1),
    schedule_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    if result and result not in RESULT_FILTER_VALUES:
        raise HTTPException(status_code=400, detail="执行结果筛选无效")
    target_value = target.strip()
    if target_value and target_value not in _TARGET_VALUES:
        raise HTTPException(status_code=400, detail="任务类型筛选无效")
    source_value = source.strip()
    if source_value and source_value not in _SOURCE_VALUES:
        raise HTTPException(status_code=400, detail="任务来源筛选无效")
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=400, detail="执行时间范围无效")

    query = select(TaskExecution, TestTask).join(TestTask, TestTask.id == TaskExecution.task_id).where(
        TestTask.delete.is_(False),
    )
    count_query = (
        select(func.count())
        .select_from(TaskExecution)
        .join(TestTask, TestTask.id == TaskExecution.task_id)
        .where(TestTask.delete.is_(False))
    )
    if name.strip():
        likes = [f"%{term}%" for term in _name_search_terms(name)]
        name_clause = or_(*[TestTask.name.ilike(like) for like in likes])
        query = query.where(name_clause)
        count_query = count_query.where(name_clause)
    if result:
        query = _apply_result_filter(query, result)
        count_query = _apply_result_filter(count_query, result)
    if target_value:
        query = _apply_target_filter(query, target_value)
        count_query = _apply_target_filter(count_query, target_value)
    if source_value:
        query = _apply_source_filter(query, source_value)
        count_query = _apply_source_filter(count_query, source_value)
    if start_date is not None or end_date is not None:
        query = _apply_execution_time_range(query, start_date, end_date)
        count_query = _apply_execution_time_range(count_query, start_date, end_date)
    if task_id is not None:
        query = query.where(TaskExecution.task_id == task_id)
        count_query = count_query.where(TaskExecution.task_id == task_id)
    if schedule_id is not None:
        query = query.where(TaskExecution.schedule_id == schedule_id)
        count_query = count_query.where(TaskExecution.schedule_id == schedule_id)

    total = int(await db.scalar(count_query) or 0)
    rows = await db.execute(
        query.order_by(TaskExecution.id.desc()).offset((page - 1) * page_size).limit(page_size)
    )
    items = [
        ExecutionListItem(
            id=execution.id,
            task_id=task.id,
            task_name=execution_task_name(task),
            type=task.type,
            sub_type=task.sub_type,
            execution_time=execution.execution_time,
            data_name=execution.data_name,
            compare_result=execution_result_label(execution),
            has_report=execution_compare_finished(execution),
        )
        for execution, task in rows.all()
    ]
    return ExecutionListOut(items=items, total=total, page=page, page_size=page_size)


@router.get("/{execution_id}/report", response_model=TaskReportOut)
async def get_execution_report(execution_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(TaskExecution)
        .where(TaskExecution.id == execution_id)
        .options(selectinload(TaskExecution.task).selectinload(TestTask.test_data))
    )
    execution = result.scalar_one_or_none()
    if execution is None or execution.task is None:
        raise HTTPException(status_code=404, detail="执行记录不存在")
    task = execution.task
    if not execution_compare_finished(execution):
        raise HTTPException(status_code=400, detail=report_unavailable_detail(execution))

    out = TaskReportOut(task=task, execution=execution, executions=[])
    shown = execution_task_name(task)
    if shown != task.name:
        out.task.name = shown
    return out
