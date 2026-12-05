from app.models import ScheduleTarget, TaskType, TestTask, UploadSubType

CAPABILITY_NOT_OPEN = "该能力还未开放"

_UNOPENED_TYPES = frozenset({TaskType.PROJECTION.value, TaskType.EXPORT.value})
_UNOPENED_SUB_TYPES = frozenset({UploadSubType.CLOUD_UPLOAD.value})
_UNOPENED_TARGETS = frozenset(
    {
        ScheduleTarget.CLOUD_UPLOAD.value,
        ScheduleTarget.PROJECTION.value,
        ScheduleTarget.EXPORT.value,
    }
)


def _type_value(value) -> str:
    return value.value if hasattr(value, "value") else str(value or "")


def task_capability_open(type_value, sub_type=None) -> bool:
    if _type_value(type_value) in _UNOPENED_TYPES:
        return False
    if _type_value(sub_type) in _UNOPENED_SUB_TYPES:
        return False
    return True


def schedule_target_open(target: str | None) -> bool:
    return _type_value(target) not in _UNOPENED_TARGETS


def task_row_capability_open(task: TestTask | None) -> bool:
    if task is None:
        return False
    return task_capability_open(task.type, task.sub_type)
