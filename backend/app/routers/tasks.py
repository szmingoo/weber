import asyncio
import logging
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models import (
    CLIENT_UPLOAD_SUB_TYPES,
    ScheduleTarget,
    ScheduledTask,
    TaskExecution,
    TaskStatus,
    TaskType,
    TestClientData,
    TestTask,
    UploadSubType,
)
from app.services.capability import CAPABILITY_NOT_OPEN, task_capability_open
from app.services.catalog_run import clear_catalog_queue
from app.services.client_reparse_guard import BUSY as REPARSE_BUSY, compare_gate_async
from app.services.execution_guard import (
    TASK_ABORT_ERROR,
    TASK_BUSY,
    TASK_BUSY_EDIT,
    TASK_BUSY_ENTRY,
    fail_close_execution,
    has_open_execution_async,
    resolve_catalog_row,
)
from app.services.execution_snapshot import bind_task_catalog, clear_task_catalog
from app.services.execution_phase import (
    COMPARE_FINISHED,
    COMPARE_OPEN,
    execution_compare_finished,
    report_unavailable_detail,
)
from app.services.pair_queue import dispatch_next_for_pair, release_aborted_pair
from app.services.schedule_guard import is_client_upload, is_model_upload
from app.services.schedule_timing import shanghai_now
from app.services.comparison_environment import MISSING_DATA, PREPARE_REQUIRED, selection, selected_labels
from app.services.client_json_artifacts import comparison_availability, prepared_pair_run, validate_prepared_pair
from app.workers.data_sync import ensure_catalog, sync_catalog
from app.schemas import (
    AvailableDataListOut,
    ExecuteIn,
    ExecuteOut,
    ExecutionOut,
    TaskCreate,
    TaskListOut,
    TaskOut,
    TaskReportOut,
    SelectDataIn,
    TaskUpdate,
)
from app.workers.tasks import execute_test_task

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

logger = logging.getLogger(__name__)

_STATUS_VALUES = frozenset(item.value for item in TaskStatus)
_TYPE_VALUES = frozenset(item.value for item in ScheduleTarget)


def _apply_type_filter(query, type_value: str):
    if type_value == ScheduleTarget.CLIENT_UPLOAD.value:
        return query.where(
            TestTask.type == TaskType.DATA_UPLOAD,
            TestTask.sub_type.in_(tuple(CLIENT_UPLOAD_SUB_TYPES)),
        )
    if type_value == ScheduleTarget.CLOUD_UPLOAD.value:
        return query.where(
            TestTask.type == TaskType.DATA_UPLOAD,
            TestTask.sub_type == UploadSubType.CLOUD_UPLOAD.value,
        )
    if type_value == ScheduleTarget.PROJECTION.value:
        return query.where(TestTask.type == TaskType.PROJECTION)
    if type_value == ScheduleTarget.EXPORT.value:
        return query.where(TestTask.type == TaskType.EXPORT)
    return query


def _apply_updated_at_range(query, start_date: date | None, end_date: date | None):
    if start_date is not None:
        query = query.where(TestTask.updated_at >= datetime.combine(start_date, time.min))
    if end_date is not None:
        query = query.where(TestTask.updated_at < datetime.combine(end_date + timedelta(days=1), time.min))
    return query


def _reject_system_owned(task: TestTask) -> None:
    if task.system_owned:
        raise HTTPException(status_code=400, detail="系统任务不可操作")


async def _latest_execution(db: AsyncSession, task_id: int) -> TaskExecution | None:
    return await db.scalar(
        select(TaskExecution)
        .where(TaskExecution.task_id == task_id, COMPARE_FINISHED)
        .order_by(TaskExecution.id.desc())
        .limit(1)
    )


async def _get_task_or_404(db: AsyncSession, task_id: int) -> TestTask:
    result = await db.execute(select(TestTask).where(TestTask.id == task_id, TestTask.delete.is_(False)))
    task = result.scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


async def _lock_task_or_404(db: AsyncSession, task_id: int) -> TestTask:
    result = await db.execute(
        select(TestTask).where(TestTask.id == task_id, TestTask.delete.is_(False)).with_for_update()
    )
    task = result.scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


async def _list_task_executions(db: AsyncSession, task_id: int) -> list[TaskExecution]:
    result = await db.execute(
        select(TaskExecution).where(TaskExecution.task_id == task_id).order_by(TaskExecution.id.desc())
    )
    return list(result.scalars().all())


MODEL_TASK_NAME_ONLY = "客户端上传任务只能修改任务名称，任务类型和测试数据不支持修改"


def _associated_client_tasks(data_id, data_name):
    return select(TestTask.id).where(
        TestTask.delete.is_(False), TestTask.system_owned.is_(False),
        TestTask.type == TaskType.DATA_UPLOAD,
        TestTask.sub_type.in_(CLIENT_UPLOAD_SUB_TYPES),
        or_(TestTask.test_client_data_id == data_id, and_(data_name != "", TestTask.data_name == data_name)),
    )


@router.get("", response_model=TaskListOut)
async def list_tasks(
    name: str = Query(default=""),
    status: int | None = Query(default=None),
    type: str = Query(default=""),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    if status is not None and status not in _STATUS_VALUES:
        raise HTTPException(status_code=400, detail="任务状态筛选无效")
    type_value = type.strip()
    if type_value and type_value not in _TYPE_VALUES:
        raise HTTPException(status_code=400, detail="任务类型筛选无效")
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=400, detail="更新时间范围无效")

    query = select(TestTask).where(TestTask.delete.is_(False), TestTask.system_owned.is_(False))
    count_query = select(func.count()).select_from(TestTask).where(TestTask.delete.is_(False), TestTask.system_owned.is_(False))
    if name.strip():
        like = f"%{name.strip()}%"
        query = query.where(TestTask.name.ilike(like))
        count_query = count_query.where(TestTask.name.ilike(like))
    if status is not None:
        query = query.where(TestTask.status == status)
        count_query = count_query.where(TestTask.status == status)
    if type_value:
        query = _apply_type_filter(query, type_value)
        count_query = _apply_type_filter(count_query, type_value)
    if start_date is not None or end_date is not None:
        query = _apply_updated_at_range(query, start_date, end_date)
        count_query = _apply_updated_at_range(count_query, start_date, end_date)

    total = int(await db.scalar(count_query) or 0)
    result = await db.execute(query.order_by(TestTask.id.desc()).offset((page - 1) * page_size).limit(page_size))
    tasks = list(result.scalars().all())
    availability = await db.run_sync(lambda session: comparison_availability(session, tasks))
    items = [TaskOut.model_validate(task).model_copy(update={"comparison_ready": availability[task.id][0], "comparison_block_reason": availability[task.id][1]}) for task in tasks]
    return TaskListOut(items=items, total=total, page=page, page_size=page_size)


@router.get("/available-data", response_model=AvailableDataListOut)
async def list_available_data(
    name: str = Query(default=""),
    file_type: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
):
    stale = False
    notice: str | None = None
    try:
        synced = await asyncio.to_thread(sync_catalog, force=False, wait=False)
    except Exception as exc:
        stale = True
        notice = "目录同步失败，已显示上次名单"
        synced = {"reason": str(exc)}
    else:
        reason = str(synced.get("reason") or "")
        if reason == "fetch_failed":
            stale = True
            notice = "目录同步失败，已显示上次名单"
        elif reason in {"locked", "lock_timeout"}:
            stale = True
            notice = "数据正在更新，已显示当前名单"

    associated = _associated_client_tasks(TestClientData.id, TestClientData.name).exists()
    query = select(TestClientData, associated.label("is_associated")).order_by(TestClientData.name.asc())
    if name.strip():
        query = query.where(TestClientData.name.ilike(f"%{name.strip()}%"))
    if file_type.strip():
        query = query.where(TestClientData.project_part_file_type == file_type.strip())

    result = await db.execute(query)
    items = [
        {
            "id": item.id,
            "online_engineering_id": item.online_engineering_id,
            "offline_engineering_id": item.offline_engineering_id,
            "name": item.name,
            "projectPart_file_type": item.project_part_file_type,
            "is_associated": is_associated,
        }
        for item, is_associated in result.all()
    ]
    if not items and stale:
        raise HTTPException(status_code=502, detail=notice or "同步文件列表失败")
    return AvailableDataListOut(items=items, stale=stale, message=notice)


@router.post("/{task_id}/data", response_model=TaskOut)
async def select_task_data(task_id: int, payload: SelectDataIn, db: AsyncSession = Depends(get_db)):
    if not await compare_gate_async(db):
        raise HTTPException(status_code=409, detail=REPARSE_BUSY)
    task = await _lock_task_or_404(db, task_id)
    _reject_system_owned(task)
    if not is_model_upload(task):
        raise HTTPException(status_code=400, detail="仅数模上传任务支持录入数据")
    if task.status == TaskStatus.RUNNING or await has_open_execution_async(db, task.id):
        raise HTTPException(status_code=400, detail=TASK_BUSY_ENTRY)
    if is_client_upload(task):
        raise HTTPException(status_code=400, detail=MODEL_TASK_NAME_ONLY)
    data = await resolve_catalog_row(db, payload.test_client_data_id, payload.name)
    if data is None:
        raise HTTPException(status_code=404, detail="数据不存在")
    bind_task_catalog(task, data)
    task.updated_at = shanghai_now().replace(microsecond=0)
    await db.commit()
    await db.refresh(task)
    return task


@router.post("", response_model=TaskOut, status_code=201)
async def create_task(payload: TaskCreate, db: AsyncSession = Depends(get_db)):
    if payload.test_client_data_id is not None and not await compare_gate_async(db):
        raise HTTPException(status_code=409, detail=REPARSE_BUSY)
    sub_type = payload.sub_type.value if payload.sub_type else None
    if payload.type != TaskType.DATA_UPLOAD or sub_type not in (*CLIENT_UPLOAD_SUB_TYPES, UploadSubType.CLOUD_UPLOAD.value):
        raise HTTPException(status_code=400, detail=CAPABILITY_NOT_OPEN)
    now = shanghai_now().replace(microsecond=0)
    task = TestTask(
        name=payload.name.strip(),
        type=payload.type,
        status=TaskStatus.PENDING,
        sub_type=sub_type,
        config={"type": payload.type.value, "sub_type": sub_type},
        created_at=now,
        updated_at=now,
    )
    if payload.test_client_data_id is not None:
        await _bind_selected_data(db, task, payload.test_client_data_id, payload.data_name)
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return task


@router.put("/{task_id}", response_model=TaskOut)
async def update_task(task_id: int, payload: TaskUpdate, db: AsyncSession = Depends(get_db)):
    if payload.model_fields_set - {"name"} and not await compare_gate_async(db):
        raise HTTPException(status_code=409, detail=REPARSE_BUSY)
    task = await _lock_task_or_404(db, task_id)
    _reject_system_owned(task)
    if task.status == TaskStatus.RUNNING or await has_open_execution_async(db, task.id):
        raise HTTPException(status_code=400, detail=TASK_BUSY_EDIT)
    if is_client_upload(task) or (task.status == TaskStatus.COMPLETED and not is_model_upload(task)):
        if payload.model_fields_set - {"name"}:
            raise HTTPException(status_code=400, detail=MODEL_TASK_NAME_ONLY if is_client_upload(task) else "任务已执行，只能修改任务名称")
        if payload.name is None or not payload.name.strip():
            raise HTTPException(status_code=400, detail="请输入任务名称")
        task.name = payload.name.strip()
    else:
        if payload.name is not None:
            task.name = payload.name.strip()
        previous_type = (task.type, task.sub_type)
        if payload.type is not None:
            task.type = payload.type
        if task.type == TaskType.DATA_UPLOAD and payload.sub_type is not None:
            task.sub_type = payload.sub_type.value
        elif payload.type is not None and task.type != TaskType.DATA_UPLOAD:
            task.sub_type = None
        if not is_model_upload(task):
            raise HTTPException(status_code=400, detail=CAPABILITY_NOT_OPEN)
        if previous_type != (task.type, task.sub_type):
            task.status = TaskStatus.PENDING
        task.config = {"type": task.type.value, "sub_type": task.sub_type}
        if payload.test_client_data_id is not None:
            await _bind_selected_data(db, task, payload.test_client_data_id, payload.data_name)
        elif is_client_upload(task) and task.test_client_data_id is not None:
            await _bind_selected_data(db, task, task.test_client_data_id, task.data_name)
    task.updated_at = shanghai_now().replace(microsecond=0)
    await db.commit()
    await db.refresh(task)
    return task


async def _bind_selected_data(db: AsyncSession, task: TestTask, data_id: int, data_name: str | None) -> None:
    if not is_model_upload(task):
        raise HTTPException(status_code=400, detail="仅数模上传任务支持录入数据")
    data = await resolve_catalog_row(db, data_id, data_name)
    if data is None:
        raise HTTPException(status_code=404, detail="所选数据已不存在，请刷新文件列表后重新选择")
    # create_task holds the reparse/catalog advisory gate until commit. The check and
    # binding are serialized with other creates, including stale-ID rematches by name.
    associated = _associated_client_tasks(data.id, data.name)
    if task.id is not None:
        associated = associated.where(TestTask.id != task.id)
    if is_client_upload(task) and await db.scalar(associated.limit(1)) is not None:
        raise HTTPException(status_code=409, detail="该测试数据已关联其他客户端上传任务，请选择其他数据")
    bind_task_catalog(task, data)


@router.delete("/{task_id}", status_code=204)
async def delete_task(task_id: int, db: AsyncSession = Depends(get_db)):
    # 删除与任何状态不互斥；唯一处理：正在执行的任务立即中止其未完成执行
    # （标记失败关闭，worker 在下一个检查点静默退出，不强杀进程、不影响其他任务）
    # 两段式：先锁任务行软删（补窗口/手动执行都必须先持任务行锁，天然串行化），
    # 再扫执行中止——「补窗口与删除赛跑」晚提交的窗口执行也会被扫到，不会留下幽灵轮次。
    task = await _lock_task_or_404(db, task_id)
    _reject_system_owned(task)
    task.delete = True
    task.status = TaskStatus.PENDING
    clear_task_catalog(task)
    schedules = await db.execute(select(ScheduledTask).where(ScheduledTask.task_id == task.id))
    schedule_rows = list(schedules.scalars().all())
    for row in schedule_rows:
        row.enabled = False
    await db.commit()

    # 中止尚未完成的执行（本段只锁执行行、不锁任务行，避免与 worker 收尾交叉死锁）
    open_result = await db.execute(
        select(TaskExecution)
        .where(TaskExecution.task_id == task_id, COMPARE_OPEN)
        .with_for_update()
    )
    aborted = list(open_result.scalars().all())
    pairs: dict[tuple[str, str], int] = {}
    for execution in aborted:
        fail_close_execution(execution, TASK_ABORT_ERROR)
        if execution.online_engineering_id and execution.offline_engineering_id:
            pair = (str(execution.online_engineering_id), str(execution.offline_engineering_id))
            # 同一对只保留一个代表：优先已派发（持锁）的执行
            if execution.celery_task_id or pair not in pairs:
                pairs[pair] = execution.id
    if aborted:
        await db.commit()

    # 提交后再收尾：清空该任务排期的巡检队列；释放仍属于中止执行的 pair 锁并链式派发下一单
    pair_items = list(pairs.items())
    if pair_items or schedule_rows:
        await asyncio.to_thread(_post_delete_cleanup, pair_items, [row.id for row in schedule_rows])


def _post_delete_cleanup(pairs: list[tuple[tuple[str, str], int]], schedule_ids: list[int]) -> None:
    """删除任务后的收尾：清空其排期的巡检队列；对中止的执行释放 pair 锁并链式派发下一单。"""
    for schedule_id in schedule_ids:
        clear_catalog_queue(schedule_id)
    seen: set[tuple[str, str]] = set()
    for (online_id, offline_id), execution_id in pairs:
        if (online_id, offline_id) in seen:
            continue
        seen.add((online_id, offline_id))
        try:
            release_aborted_pair(online_id, offline_id, execution_id)
        except Exception:
            logger.exception("release aborted pair failed online=%s offline=%s", online_id, offline_id)


@router.post("/{task_id}/execute", response_model=ExecuteOut)
async def execute_task(task_id: int, payload: ExecuteIn | None = None, db: AsyncSession = Depends(get_db)):
    if not await compare_gate_async(db):
        raise HTTPException(status_code=409, detail=REPARSE_BUSY)
    task = await _lock_task_or_404(db, task_id)
    _reject_system_owned(task)
    if not is_client_upload(task):
        raise HTTPException(status_code=400, detail=CAPABILITY_NOT_OPEN)
    if await has_open_execution_async(db, task.id):
        raise HTTPException(status_code=400, detail=TASK_BUSY)
    bound_name = (task.data_name or "").strip()
    if not bound_name:
        raise HTTPException(status_code=400, detail=MISSING_DATA)
    environment, revision = await db.run_sync(selection)
    await db.commit()

    try:
        synced = await asyncio.to_thread(ensure_catalog)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="数据同步失败，请稍后重试") from exc
    sync_reason = str(synced.get("reason") or "")
    if sync_reason == "lock_timeout":
        raise HTTPException(status_code=400, detail="数据正在更新，请稍后重试")
    if sync_reason == "fetch_failed":
        raise HTTPException(status_code=400, detail="数据同步失败，请稍后重试")
    if sync_reason == "environment_changed":
        raise HTTPException(status_code=409, detail="对比环境已切换，请重新执行")

    if not await compare_gate_async(db):
        raise HTTPException(status_code=409, detail=REPARSE_BUSY)
    if await db.run_sync(selection) != (environment, revision):
        raise HTTPException(status_code=409, detail="对比环境已切换，请重新执行")
    task = await _lock_task_or_404(db, task_id)
    if await has_open_execution_async(db, task.id):
        raise HTTPException(status_code=400, detail=TASK_BUSY)
    selected = await db.scalar(select(TestClientData).where(TestClientData.name == bound_name).limit(1))
    if selected is None:
        clear_task_catalog(task)
        await db.commit()
        await db.refresh(task)
        raise HTTPException(status_code=400, detail=MISSING_DATA)
    bind_task_catalog(task, selected)
    availability = await db.run_sync(lambda session: comparison_availability(session, [task]))
    ready, reason = availability[task.id]
    if not ready:
        raise HTTPException(status_code=400, detail=reason or PREPARE_REQUIRED)
    source_run_id = await db.run_sync(lambda session: prepared_pair_run(session, environment, selected.online_engineering_id, selected.offline_engineering_id))
    try:
        validate_prepared_pair(source_run_id, environment, selected.online_engineering_id, selected.offline_engineering_id)
    except ValueError:
        raise HTTPException(status_code=400, detail=PREPARE_REQUIRED) from None

    now = shanghai_now().replace(microsecond=0)
    task.status = TaskStatus.RUNNING
    task.updated_at = now
    execution = TaskExecution(
        task_id=task.id,
        execution_time=now,
        data_name=task.data_name,
        online_engineering_id=task.online_engineering_id,
        offline_engineering_id=task.offline_engineering_id,
        comparison_environment=environment,
        environment_labels=await db.run_sync(selected_labels),
        json_source_run_id=source_run_id,
    )
    db.add(execution)
    await db.flush()
    await db.refresh(execution)
    await db.commit()
    await db.refresh(task)
    await db.refresh(execution)

    if execution.online_engineering_id and execution.offline_engineering_id:
        await asyncio.to_thread(
            dispatch_next_for_pair,
            str(execution.online_engineering_id),
            str(execution.offline_engineering_id),
        )
        await db.refresh(execution)
    else:
        async_result = execute_test_task.delay(execution.id)
        execution.celery_task_id = async_result.id or ""
        await db.commit()
        await db.refresh(execution)
    return ExecuteOut(task=task, execution_id=execution.id)


@router.get("/{task_id}/report", response_model=TaskReportOut)
async def get_task_report(
    task_id: int,
    execution_id: int | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(TestTask)
        .where(TestTask.id == task_id, TestTask.delete.is_(False))
        .options(selectinload(TestTask.test_data))
    )
    task = result.scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    if execution_id is not None:
        selected = await db.scalar(
            select(TaskExecution).where(TaskExecution.id == execution_id, TaskExecution.task_id == task.id)
        )
        if selected is None:
            raise HTTPException(status_code=404, detail="执行记录不存在")
        if not execution_compare_finished(selected):
            raise HTTPException(status_code=400, detail=report_unavailable_detail(selected))
        latest = selected
    else:
        latest = await _latest_execution(db, task.id)
        if latest is None:
            if task.status == TaskStatus.RUNNING:
                raise HTTPException(status_code=400, detail="任务执行中，暂不能查看报告")
            raise HTTPException(status_code=400, detail="任务未执行，暂不能查看报告")

    executions = await _list_task_executions(db, task.id)
    return TaskReportOut(task=task, execution=latest, executions=executions)


@router.get("/{task_id}/executions", response_model=list[ExecutionOut])
async def list_executions(task_id: int, db: AsyncSession = Depends(get_db)):
    await _get_task_or_404(db, task_id)
    return await _list_task_executions(db, task_id)
