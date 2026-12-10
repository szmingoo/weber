from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

from app.services.execution_result import compare_result_passed
from app.config import settings
from app.database import SyncSessionLocal
from app.models import TaskExecution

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
