from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models import CLIENT_UPLOAD_SUB_TYPES, ScheduleTarget, ScheduledTask, TaskStatus, TaskType, TestTask, UploadSubType
from app.services.schedule_timing import shanghai_now

CLIENT_UPLOAD_TASK_NAME = "定时巡检-客户端上传校验"
SCHEDULED_CLIENT_UPLOAD_NAME = "定时巡检-数模上传"
_LEGACY_NAME_PREFIXES = ("定时任务", "定时计划")

SCHEDULE_TARGET_LABELS = {
    ScheduleTarget.CLIENT_UPLOAD.value: "数模上传",
    ScheduleTarget.CLOUD_UPLOAD.value: "云解析上传",
    ScheduleTarget.PROJECTION.value: "投图",
    ScheduleTarget.EXPORT.value: "导出",
    ScheduleTarget.API_CASES.value: "接口自动化测试",
}

SUPPORTED_CATALOG_TARGETS = frozenset({ScheduleTarget.CLIENT_UPLOAD.value})


def is_catalog_run(row: ScheduledTask) -> bool:
    return bool(row.catalog_run)


def is_api_cases_run(row: ScheduledTask) -> bool:
    return row.target == ScheduleTarget.API_CASES.value


def schedule_label(row: ScheduledTask) -> str:
    if row.target == ScheduleTarget.API_CASES.value:
        return SCHEDULE_TARGET_LABELS.get(row.target, "接口自动化测试")
    if is_catalog_run(row) and row.target:
        return SCHEDULE_TARGET_LABELS.get(row.target, row.target)
    if row.task is not None:
        return execution_task_name(row.task)
    return f"任务#{row.task_id}"


def _modernize_task_name(name: str) -> str:
    text = name or ""
    for old in _LEGACY_NAME_PREFIXES:
        if text.startswith(old):
            return "定时巡检" + text[len(old) :]
    return text


def execution_task_name(task: TestTask) -> str:
    if task.system_owned and (task.sub_type or "") in CLIENT_UPLOAD_SUB_TYPES:
        return SCHEDULED_CLIENT_UPLOAD_NAME
    return _modernize_task_name(task.name)


def _new_holder_task(now: datetime) -> TestTask:
    return TestTask(
        name=CLIENT_UPLOAD_TASK_NAME,
        type=TaskType.DATA_UPLOAD,
        sub_type=UploadSubType.CLIENT.value,
        status=TaskStatus.PENDING,
        delete=False,
        config={"type": TaskType.DATA_UPLOAD.value, "sub_type": UploadSubType.CLIENT.value},
        system_owned=True,
        created_at=now,
        updated_at=now,
    )


def _normalize_holder(task: TestTask) -> TestTask:
    if task.name != CLIENT_UPLOAD_TASK_NAME:
        task.name = CLIENT_UPLOAD_TASK_NAME
    if task.type != TaskType.DATA_UPLOAD:
        task.type = TaskType.DATA_UPLOAD
    if task.sub_type != UploadSubType.CLIENT.value:
        task.sub_type = UploadSubType.CLIENT.value
    task.config = {"type": TaskType.DATA_UPLOAD.value, "sub_type": UploadSubType.CLIENT.value}
    return task


async def ensure_client_upload_task(db: AsyncSession) -> TestTask:
    result = await db.execute(
        select(TestTask)
        .where(
            TestTask.system_owned.is_(True),
            TestTask.delete.is_(False),
            TestTask.type == TaskType.DATA_UPLOAD,
            TestTask.sub_type.in_(tuple(CLIENT_UPLOAD_SUB_TYPES)),
        )
        .order_by(TestTask.id.asc())
        .limit(1)
    )
    task = result.scalar_one_or_none()
    if task is not None:
        return _normalize_holder(task)
    task = _new_holder_task(shanghai_now())
    db.add(task)
    await db.flush()
    return task


def ensure_client_upload_task_sync(db: Session) -> TestTask:
    task = db.execute(
        select(TestTask)
        .where(
            TestTask.system_owned.is_(True),
            TestTask.delete.is_(False),
            TestTask.type == TaskType.DATA_UPLOAD,
            TestTask.sub_type.in_(tuple(CLIENT_UPLOAD_SUB_TYPES)),
        )
        .order_by(TestTask.id.asc())
        .limit(1)
    ).scalar_one_or_none()
    if task is not None:
        return _normalize_holder(task)
    task = _new_holder_task(shanghai_now())
    db.add(task)
    db.flush()
    return task
