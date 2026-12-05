from app.models import CLIENT_UPLOAD_SUB_TYPES, TaskType, TestTask, UploadSubType


def is_client_upload(task: TestTask | None) -> bool:
    if task is None:
        return False
    return task.type == TaskType.DATA_UPLOAD and (task.sub_type or "") in CLIENT_UPLOAD_SUB_TYPES


def is_model_upload(task: TestTask | None) -> bool:
    """Model-upload metadata can be managed before its execution capability opens."""
    return task is not None and task.type == TaskType.DATA_UPLOAD and task.sub_type in (*CLIENT_UPLOAD_SUB_TYPES, UploadSubType.CLOUD_UPLOAD.value)
