from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

from app.compare.json_compare import compare_result_passed
from app.config import settings
from app.database import SyncSessionLocal
from app.models import TaskExecution, TestClientData, TestTask
from app.services.schedule_guard import is_model_upload

logger = logging.getLogger(__name__)

EXECUTIONS_SUBDIR = "executions"


def json_root() -> Path:
    current = Path(settings.client_json_local_dir)
    if current.exists():
        return current
    legacy = current.parent / "3d-json"
    if legacy.exists() and legacy.resolve() != current.resolve():
        try:
            current.parent.mkdir(parents=True, exist_ok=True)
            legacy.rename(current)
        except OSError:
            logger.warning("failed to rename JSON dir %s -> %s", legacy, current, exc_info=True)
            return legacy
    current.mkdir(parents=True, exist_ok=True)
    return current


def execution_dir(execution_id: int) -> Path:
    return json_root() / EXECUTIONS_SUBDIR / str(execution_id)


def execution_json_paths(execution_id: int) -> tuple[Path, Path]:
    folder = execution_dir(execution_id)
    return folder / "online.json", folder / "offline.json"


def cleanup_legacy_global_oss_cache() -> None:
    folder = json_root() / "oss-cache"
    if not folder.exists():
        return
    try:
        shutil.rmtree(folder)
    except OSError:
        logger.warning("failed to remove leftover global OSS cache: %s", folder, exc_info=True)


def cleanup_execution_json(execution_id: int) -> None:
    folder = execution_dir(execution_id)
    if folder.exists():
        try:
            shutil.rmtree(folder)
        except OSError:
            logger.warning("failed to remove execution JSON dir: %s", folder, exc_info=True)


def finalize_execution_json(execution_id: int) -> None:
    with SyncSessionLocal() as db:
        execution = db.get(TaskExecution, execution_id)
        if execution is None:
            return
        if compare_result_passed(execution.compare_json_result):
            cleanup_execution_json(execution_id)


def _execution_age_seconds(folder: Path) -> float | None:
    if not folder.exists():
        return None
    return time.time() - folder.stat().st_mtime


def purge_stale_execution_json() -> dict[str, int]:
    cleanup_legacy_global_oss_cache()
    root = json_root() / EXECUTIONS_SUBDIR
    ttl = max(0, int(settings.execution_json_keep_failed_seconds))
    ids: set[int] = set()
    if root.exists():
        ids.update(int(path.name) for path in root.iterdir() if path.is_dir() and path.name.isdigit())
    removed = 0
    with SyncSessionLocal() as db:
        for execution_id in ids:
            folder = execution_dir(execution_id)
            execution = db.get(TaskExecution, execution_id)
            age = _execution_age_seconds(folder)
            keep_failed = execution is not None and not compare_result_passed(execution.compare_json_result)
            if keep_failed and (age is None or age < ttl):
                continue
            cleanup_execution_json(execution_id)
            removed += 1
    return {"removed": removed}


def bind_task_catalog(task: TestTask, data: TestClientData) -> None:
    task.test_client_data_id = data.id
    task.data_name = data.name
    task.online_engineering_id = data.online_engineering_id
    task.offline_engineering_id = data.offline_engineering_id


def refresh_execution_engineering_ids(db, execution: TaskExecution) -> tuple[str, str] | None:
    name = (execution.data_name or "").strip()
    if not name:
        return None
    row = db.query(TestClientData).filter(TestClientData.name == name).first()
    if row is None or not row.online_engineering_id or not row.offline_engineering_id:
        return None
    execution.data_name = row.name
    execution.online_engineering_id = row.online_engineering_id
    execution.offline_engineering_id = row.offline_engineering_id
    if execution.task is not None:
        bind_task_catalog(execution.task, row)
    return str(row.online_engineering_id), str(row.offline_engineering_id)


def clear_task_catalog(task: TestTask) -> None:
    task.test_client_data_id = None
    task.data_name = None
    task.online_engineering_id = None
    task.offline_engineering_id = None


def lock_live_tasks(db) -> list[TestTask]:
    return (
        db.query(TestTask)
        .filter(TestTask.delete.is_(False))
        .order_by(TestTask.id.asc())
        .with_for_update()
        .all()
    )


def snapshot_tasks_from_catalog(db) -> int:
    catalog_by_id = {row.id: row for row in db.query(TestClientData).all()}
    filled = 0
    tasks = lock_live_tasks(db)
    for task in tasks:
        if not is_model_upload(task):
            continue
        if task.online_engineering_id and task.offline_engineering_id:
            continue
        row = catalog_by_id.get(task.test_client_data_id) if task.test_client_data_id else None
        if row is None:
            continue
        bind_task_catalog(task, row)
        filled += 1
    return filled


def rematch_task_catalog(db) -> dict[str, int]:
    rows = db.query(TestClientData).all()
    catalog = {(row.online_engineering_id, row.offline_engineering_id): row for row in rows}
    by_name = {row.name: row for row in rows if row.name}
    rebound = 0
    cleared = 0
    tasks = lock_live_tasks(db)
    for task in tasks:
        if not is_model_upload(task):
            if task.test_client_data_id is not None or task.data_name or task.online_engineering_id or task.offline_engineering_id:
                clear_task_catalog(task)
                cleared += 1
            continue
        key = (task.online_engineering_id, task.offline_engineering_id)
        row = catalog.get(key) if key[0] and key[1] else None
        if row is None and task.data_name:
            row = by_name.get(task.data_name)
        if row is None:
            if task.test_client_data_id is not None or task.data_name or key[0] or key[1]:
                clear_task_catalog(task)
                cleared += 1
            continue
        task.test_client_data_id = row.id
        task.data_name = row.name
        task.online_engineering_id = row.online_engineering_id
        task.offline_engineering_id = row.offline_engineering_id
        rebound += 1
    return {"rebound": rebound, "cleared": cleared}
