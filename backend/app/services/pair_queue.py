import uuid

from sqlalchemy import or_, select

from app.database import SyncSessionLocal
from app.models import TaskExecution
from app.services.execution_phase import COMPARE_OPEN
from app.services.json_lanes import queue_for_stored_size
from app.services.redis_locks import bind_pair_run, release_pair_run, release_pair_run_if_holder, try_acquire_pair_run
from app.workers.celery_app import celery_app

_OPEN = COMPARE_OPEN
_NOT_DISPATCHED = or_(TaskExecution.celery_task_id.is_(None), TaskExecution.celery_task_id == "")


def dispatch_next_for_pair(online_id: str | None, offline_id: str | None) -> int | None:
    if not online_id or not offline_id:
        return None
    online = str(online_id)
    offline = str(offline_id)
    token = try_acquire_pair_run(online, offline)
    if not token:
        return None
    try:
        with SyncSessionLocal() as db:
            pending = db.execute(
                select(TaskExecution)
                .where(
                    _OPEN,
                    _NOT_DISPATCHED,
                    TaskExecution.online_engineering_id == online,
                    TaskExecution.offline_engineering_id == offline,
                )
                .order_by(TaskExecution.id.asc())
                .with_for_update(skip_locked=True)
                .limit(1)
            ).scalar_one_or_none()
            if pending is None:
                release_pair_run(online, offline, token)
                return None
            task_id = str(uuid.uuid4())
            pending.celery_task_id = task_id
            db.commit()
            bind_pair_run(online, offline, pending.id, token)
            try:
                celery_app.send_task(
                    "execute_test_task",
                    args=[pending.id],
                    task_id=task_id,
                    queue=queue_for_stored_size(online, offline),
                )
            except Exception:
                pending.celery_task_id = ""
                db.commit()
                raise
            return pending.id
    except Exception:
        release_pair_run(online, offline, token)
        raise


def release_and_dispatch_ids(online_id: str | None, offline_id: str | None) -> None:
    if not online_id or not offline_id:
        return
    release_pair_run(str(online_id), str(offline_id))
    dispatch_next_for_pair(str(online_id), str(offline_id))


def release_and_dispatch(execution: TaskExecution) -> None:
    release_and_dispatch_ids(execution.online_engineering_id, execution.offline_engineering_id)


def release_aborted_pair(online_id: str | None, offline_id: str | None, execution_id: int) -> None:
    """中止执行后的收尾（任务删除用）：仅当 pair 锁仍属于该执行时释放，再链式派发下一单。"""
    if not online_id or not offline_id:
        return
    release_pair_run_if_holder(str(online_id), str(offline_id), int(execution_id))
    dispatch_next_for_pair(str(online_id), str(offline_id))
