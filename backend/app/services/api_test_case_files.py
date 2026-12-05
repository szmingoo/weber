"""接口/用例的服务端文件结算。

核心规则：
- **接口维度不保存文件**：配置落库前一律抹掉 form 行里的 `file_path`（下次打开留空）。
- **每个用例独享文件**：用例配置里的 staging 文件转正（move）到 `case-<id>/`，
  属于其它用例的文件则复制（copy）一份，绝不与别的用例共享同一个服务端文件。
- **只在 commit 之后删**：所有物理删除都发生在 DB 事务提交后，且确认没有别的配置还在引用。
"""
from __future__ import annotations

import copy
import logging
from collections.abc import Iterable, Sequence
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.api_test_file_storage import (
    case_dir_name,
    copy_case_file,
    discard_case_dir,
    discard_paths,
    extract_file_paths,
    is_staging_path,
    promote_staging_to_case,
)

logger = logging.getLogger(__name__)

# 全库所有仍在被引用的 file_path（用于孤儿回收任务的差集判断）
ALL_REFERENCED_PATHS_SQL = text(
    """
    SELECT DISTINCT elem ->> 'file_path' AS p
    FROM (
        SELECT jsonb_array_elements(config -> 'form') AS elem
        FROM api_test_cases
        WHERE delete = false AND jsonb_typeof(config -> 'form') = 'array'
        UNION ALL
        SELECT jsonb_array_elements(config -> 'form') AS elem
        FROM api_interfaces
        WHERE delete = false AND jsonb_typeof(config -> 'form') = 'array'
        UNION ALL
        SELECT jsonb_array_elements(step -> 'config' -> 'form') AS elem
        FROM integration_runs, jsonb_array_elements(snapshot -> 'steps') AS step
        WHERE jsonb_typeof(step -> 'config' -> 'form') = 'array'
    ) t
    WHERE elem ->> 'file_path' IS NOT NULL
    """
)


def strip_interface_files(config: dict | None) -> dict:
    """接口配置不保存服务端文件：清掉所有 form 文件行的 `file_path`。"""
    if not isinstance(config, dict):
        return config if isinstance(config, dict) else {}
    cleaned = copy.deepcopy(config)
    form = cleaned.get("form")
    if isinstance(form, list):
        for field in form:
            if isinstance(field, dict) and "file_path" in field:
                field["file_path"] = None
    return cleaned


def settle_case_files(case_id: int, config: dict | None) -> tuple[dict, set[str]]:
    """把用例 config 里的服务端文件结算为本用例专属路径。

    返回 (新 config, 被 move 走的 staging 路径集合)。
    - staging 路径：转正到 `case-<id>/`（原文件已不存在，可从磁盘清理）
    - 其它用例 / 历史平铺路径：复制一份到本用例目录（原文件归属不变，不动）
    - 文件已失效：抹掉 file_path，让用户重新上传
    """
    if not isinstance(config, dict):
        return (config if isinstance(config, dict) else {}), set()
    cleaned = copy.deepcopy(config)
    moved: set[str] = set()
    own_prefix = f"{case_dir_name(case_id)}/"
    form = cleaned.get("form")
    if isinstance(form, list):
        for field in form:
            if not isinstance(field, dict) or field.get("type") != "file":
                continue
            current = field.get("file_path")
            if not isinstance(current, str) or not current.strip():
                continue
            current = current.strip()
            if current.startswith(own_prefix):
                continue
            if is_staging_path(current):
                try:
                    field["file_path"] = promote_staging_to_case(current, case_id)
                    moved.add(current)
                except ValueError as exc:
                    logger.warning("promote staging file failed case=%s path=%s err=%s", case_id, current, exc)
                    field["file_path"] = None
                continue
            copied = copy_case_file(current, case_id)
            field["file_path"] = copied or None
    return cleaned, moved


async def referenced_paths(db: AsyncSession, candidates: Iterable[str]) -> set[str]:
    """返回候选路径中仍然被任意未删接口/用例配置引用的那部分。"""
    result: set[str] = set()
    for path in candidates:
        row = (
            await db.execute(
                text(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM api_test_cases
                         WHERE delete = false AND (config -> 'form') @> CAST(:marker AS jsonb)
                        UNION ALL
                        SELECT 1 FROM api_interfaces
                         WHERE delete = false AND (config -> 'form') @> CAST(:marker AS jsonb)
                    ) AS hit
                    """
                ),
                {"marker": f'[{{"file_path": "{path}"}}]'},
            )
        ).first()
        if row and row[0]:
            result.add(path)
    return result


async def discard_unreferenced(db: AsyncSession, candidates: Iterable[str]) -> int:
    """丢弃已不再被任何配置引用的文件（务必在事务提交之后调用）。"""
    paths = {p for p in candidates or [] if isinstance(p, str) and p.strip()}
    if not paths:
        return 0
    still = await referenced_paths(db, paths)
    return discard_paths(paths - still)


async def discard_case_files(db: AsyncSession, case_id: int, case_config: dict | None) -> None:
    """删除某用例的文件：先清专属目录，再清理历史平铺/共享的残留引用。"""
    discard_case_dir(case_id)
    await discard_unreferenced(db, extract_file_paths(case_config))


async def discard_cases_files(
    db: AsyncSession,
    case_ids: Sequence[int],
    configs: Sequence[dict | None],
) -> None:
    """批量删除若干用例的文件（务必在软删提交之后调用）。

    删除接口（连带其下所有用例）与生成用例（软删旧用例）共用此入口。
    """
    pending: set[str] = set()
    for case_id in case_ids:
        discard_case_dir(case_id)
    for config in configs:
        pending |= extract_file_paths(config)
    await discard_unreferenced(db, pending)
