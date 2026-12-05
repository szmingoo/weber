"""接口测试上传文件的磁盘存储。

目录约定（相对 `settings.api_test_upload_dir`）：

    case-<case_id>/<uuid><ext>   用例专属文件：每个用例独享一份，删除用例即整目录删除
    staging/<uuid><ext>          暂存区：刚上传、尚未被任何用例 config 引用的临时文件
    <uuid><ext>                  历史遗留：改造前直接平铺在根目录的旧文件（只读兼容）

两段式提交：上传先进 staging，只有当 `file_path` 真正写进某个用例的 config 之后，
才由后端转正（move）到 `case-<case_id>/`。DB 事务回滚或用户中途放弃时，文件仍在
staging，由每日回收任务清掉（见 `app.workers.tasks.recycle_api_test_uploads`）。
"""
from __future__ import annotations

import base64
import binascii
import os
import re
import time
import uuid
from collections.abc import Iterable, Iterator
from pathlib import Path

from app.config import BACKEND_DIR, settings

# 单文件大小上限：前后端一致（前端另有 beforeUpload 拦截）
MAX_API_TEST_FILE_BYTES = 5 * 1024 * 1024

STAGING_DIR_NAME = "staging"
CASE_DIR_PREFIX = "case-"

_SIZE_LIMIT_TIP = f"文件不能超过 {MAX_API_TEST_FILE_BYTES // (1024 * 1024)} MB"


def _storage_root() -> Path:
    configured = Path(settings.api_test_upload_dir).expanduser()
    if not configured.is_absolute():
        configured = BACKEND_DIR / configured
    return configured.resolve()


def resolve_api_test_file(file_path: str) -> Path:
    root = _storage_root()
    candidate = (root / file_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("上传文件路径无效")
    return candidate


def staging_prefix() -> str:
    return f"{STAGING_DIR_NAME}/"


def is_staging_path(file_path: str) -> bool:
    return isinstance(file_path, str) and file_path.startswith(staging_prefix())


def case_dir_name(case_id: int) -> str:
    """用例专属目录名（带类型前缀，避免与其它 owner 的数字 id 撞名）。"""
    return f"{CASE_DIR_PREFIX}{int(case_id)}"


def _uuid_filename(filename: str) -> str:
    safe_filename = filename.replace("\\", "/").rsplit("/", 1)[-1] or "uploaded-file"
    suffix = Path(safe_filename).suffix
    suffix = suffix if len(suffix) <= 16 and re.fullmatch(r"\.[A-Za-z0-9]+", suffix) else ""
    return f"{uuid.uuid4().hex}{suffix}"


def _decode_upload(filename: str, content_b64: str) -> tuple[bytes, str]:
    """校验并解码上传内容，返回 (字节内容, uuid 文件名)。"""
    if len(content_b64) > ((MAX_API_TEST_FILE_BYTES + 2) // 3) * 4:
        raise ValueError(_SIZE_LIMIT_TIP)
    try:
        content = base64.b64decode(content_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("文件内容编码无效") from exc
    if len(content) > MAX_API_TEST_FILE_BYTES:
        raise ValueError(_SIZE_LIMIT_TIP)
    return content, _uuid_filename(filename)


def save_api_test_file(filename: str, content_b64: str) -> tuple[str, int]:
    """历史行为：平铺保存到存储根目录。仅用于兼容旧数据与旧测试。"""
    content, stored_name = _decode_upload(filename, content_b64)
    destination = resolve_api_test_file(stored_name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    return stored_name, len(content)


def save_to_staging(filename: str, content_b64: str) -> tuple[str, int]:
    """上传到暂存区，返回 (staging 相对路径, 字节数)。"""
    content, stored_name = _decode_upload(filename, content_b64)
    stored_path = f"{STAGING_DIR_NAME}/{stored_name}"
    destination = resolve_api_test_file(stored_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    return stored_path, len(content)


def promote_staging_to_case(staging_path: str, case_id: int) -> str:
    """把暂存文件转正为目标用例专属文件，返回用例内的相对路径。

    目标已存在时直接复用（幂等）；源文件不存在则抛出 ValueError。
    """
    if not is_staging_path(staging_path):
        raise ValueError("仅暂存区文件可转正")
    source = resolve_api_test_file(staging_path)
    if not source.exists():
        raise ValueError("上传文件已失效，请重新选择文件")
    stored_name = source.name
    target_rel = f"{case_dir_name(case_id)}/{stored_name}"
    target = resolve_api_test_file(target_rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        os.replace(source, target)
    return target_rel


def copy_case_file(source_path: str, case_id: int) -> str:
    """把别的用例（或历史平铺）的文件复制一份给目标用例，返回新路径。

    用于「复制用例」「生成用例」——保证每个用例独享自己的文件，不共享同一份。
    """
    source = resolve_api_test_file(source_path)
    if not source.exists():
        return ""
    stored_name = f"{uuid.uuid4().hex}{source.suffix}"
    target_rel = f"{case_dir_name(case_id)}/{stored_name}"
    target = resolve_api_test_file(target_rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())
    return target_rel


def delete_api_test_file(stored_path: str) -> bool:
    """删除单个已保存文件（幂等）。返回是否真的删掉了。"""
    if not stored_path or not isinstance(stored_path, str):
        return False
    try:
        target = resolve_api_test_file(stored_path)
    except ValueError:
        return False
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def discard_case_dir(case_id: int) -> int:
    """删除某用例的整个专属目录，返回删除的字节数（目录不存在返回 0）。"""
    try:
        target = resolve_api_test_file(case_dir_name(case_id))
    except ValueError:
        return 0
    if not target.is_dir():
        return 0
    removed = 0
    for item in target.iterdir():
        try:
            if item.is_file():
                removed += item.stat().st_size
                item.unlink()
        except OSError:
            continue
    try:
        target.rmdir()
    except OSError:
        pass
    return removed


def discard_paths(paths: Iterable[str]) -> int:
    """批量删除已失效引用对应的文件，返回删除个数。"""
    removed = 0
    for path in paths or []:
        if delete_api_test_file(path):
            removed += 1
    return removed


def extract_file_paths(config: dict | None) -> set[str]:
    """从请求配置里抽出所有 form 文件行引用的服务端路径。"""
    if not isinstance(config, dict):
        return set()
    form = config.get("form")
    if not isinstance(form, list):
        return set()
    paths: set[str] = set()
    for field in form:
        if isinstance(field, dict):
            path = field.get("file_path")
            if isinstance(path, str) and path.strip():
                paths.add(path.strip())
    return paths


def iter_disk_files() -> Iterator[Path]:
    """遍历上传目录下所有文件（含 staging 与各用例目录）。"""
    root = _storage_root()
    if not root.is_dir():
        return
    for item in root.rglob("*"):
        if item.is_file():
            yield item


def relative_path(path: Path) -> str:
    return path.relative_to(_storage_root()).as_posix()


def _older_than(path: Path, cutoff_ts: float) -> bool:
    try:
        return path.stat().st_mtime < cutoff_ts
    except OSError:
        return False


def cleanup_uploads(
    referenced: set[str],
    *,
    max_age_hours: float = 24.0,
    apply: bool = False,
) -> dict:
    """回收无引用 / 过期的上传文件。

    - staging 目录下超过 TTL 的文件：直接删（永远不会被引用）
    - 其余文件：不在 `referenced` 集合内且超过 TTL 的，视为孤儿删除

    返回统计信息；`apply=False` 时只统计不删除。
    """
    cutoff = time.time() - max_age_hours * 3600
    root = _storage_root()
    staging: list[str] = []
    orphan: list[str] = []
    kept = 0
    freed = 0
    for path in iter_disk_files():
        rel = relative_path(path)
        size = path.stat().st_size
        if rel.startswith(staging_prefix()):
            if _older_than(path, cutoff):
                staging.append(rel)
                freed += size
                if apply:
                    try:
                        path.unlink()
                    except OSError:
                        continue
            else:
                kept += 1
            continue
        if rel in referenced:
            kept += 1
            continue
        if _older_than(path, cutoff):
            orphan.append(rel)
            freed += size
            if apply:
                try:
                    path.unlink()
                except OSError:
                    continue
        else:
            kept += 1
    return {
        "root": str(root),
        "staging_removed": staging,
        "orphan_removed": orphan,
        "kept": kept,
        "freed_bytes": freed,
        "applied": apply,
    }
