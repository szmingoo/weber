from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import CatalogRun, TaskExecution
from app.services.execution_phase import COMPARE_FINISHED, COMPARE_OPEN, execution_result_label

router = APIRouter(prefix="/api/catalog-runs", tags=["catalog-runs"])

# 与执行记录列表同款判定：对比结果中 result 为「通过」
_PASSED = TaskExecution.compare_json_result.contains('"result": "通过"')
_FAILED = ~TaskExecution.compare_json_result.contains('"result": "通过"')

RESULT_FILTER_VALUES = ("通过", "不通过")


def _result_scope(result: str | None) -> list | None:
    """把「通过 / 不通过」翻译成附加 SQL 谓词；不限时返回空列表，非法值返回 None。

    通过与否只对「已完成」的执行有意义：未完成（排队中/拉取 JSON/对比中…）的行
    不参与筛选，与列表页 `execution_result_label` 的显示口径保持一致。
    """
    if result is None or str(result).strip() == "":
        return []
    value = str(result).strip()
    if value == "通过":
        return [COMPARE_FINISHED, _PASSED]
    if value == "不通过":
        return [COMPARE_FINISHED, _FAILED]
    return None


class CatalogRunListItem(BaseModel):
    id: int
    started_at: datetime
    total: int = 0
    passed: int = 0
    failed: int = 0
    open: int = 0


class CatalogRunListOut(BaseModel):
    items: list[CatalogRunListItem]
    total: int


class CatalogRunFileItem(BaseModel):
    id: int
    data_name: str | None = None
    execution_time: datetime | None = None
    compare_json_result: str | None = None
    type_counts: dict = {}
    phase: str = ""
    result: str = ""
    online_engineering_id: str | None = None
    offline_engineering_id: str | None = None


class CatalogRunDetailOut(BaseModel):
    id: int
    started_at: datetime
    total: int = 0
    page: int = 1
    page_size: int = 3
    items: list[CatalogRunFileItem]


@router.get("", response_model=CatalogRunListOut)
async def list_catalog_runs(
    schedule_id: int,
    page: int = 1,
    page_size: int = 20,
    db: AsyncSession = Depends(get_db),
):
    where = [CatalogRun.schedule_id == schedule_id]
    total = await db.scalar(select(func.count()).select_from(CatalogRun).where(*where)) or 0
    rows = (
        await db.execute(
            select(CatalogRun)
            .where(*where)
            .order_by(CatalogRun.started_at.desc(), CatalogRun.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    run_ids = [r.id for r in rows]
    counts: dict[int, int] = {}
    passed_counts: dict[int, int] = {}
    open_counts: dict[int, int] = {}
    if run_ids:
        group = (
            await db.execute(
                select(TaskExecution.catalog_run_id, func.count())
                .where(TaskExecution.catalog_run_id.in_(run_ids))
                .group_by(TaskExecution.catalog_run_id)
            )
        ).all()
        counts = {int(rid): int(cnt) for rid, cnt in group}
        passed_group = (
            await db.execute(
                select(TaskExecution.catalog_run_id, func.count())
                .where(TaskExecution.catalog_run_id.in_(run_ids), _PASSED)
                .group_by(TaskExecution.catalog_run_id)
            )
        ).all()
        passed_counts = {int(rid): int(cnt) for rid, cnt in passed_group}
        open_group = (
            await db.execute(
                select(TaskExecution.catalog_run_id, func.count())
                .where(TaskExecution.catalog_run_id.in_(run_ids), COMPARE_OPEN)
                .group_by(TaskExecution.catalog_run_id)
            )
        ).all()
        open_counts = {int(rid): int(cnt) for rid, cnt in open_group}
    items = []
    for r in rows:
        run_total = counts.get(r.id, 0)
        run_passed = passed_counts.get(r.id, 0)
        run_open = open_counts.get(r.id, 0)
        items.append(
            CatalogRunListItem(
                id=r.id,
                started_at=r.started_at,
                total=run_total,
                passed=run_passed,
                failed=max(run_total - run_passed - run_open, 0),
                open=run_open,
            )
        )
    return CatalogRunListOut(items=items, total=int(total))


@router.get("/{run_id}", response_model=CatalogRunDetailOut)
async def get_catalog_run(
    run_id: int,
    page: int = 1,
    page_size: int = 3,
    result: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    """轮次明细；`result` 支持按对比结果筛选：通过 / 不通过。"""
    run = await db.get(CatalogRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="轮次不存在")
    extra = _result_scope(result)
    if extra is None:
        raise HTTPException(status_code=400, detail="不支持的对比结果筛选值")
    scope = [TaskExecution.catalog_run_id == run_id, *extra]
    total = await db.scalar(
        select(func.count()).select_from(TaskExecution).where(*scope)
    ) or 0
    rows = (
        await db.execute(
            select(TaskExecution)
            .where(*scope)
            .order_by(TaskExecution.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return CatalogRunDetailOut(
        id=run.id,
        started_at=run.started_at,
        total=int(total),
        page=page,
        page_size=page_size,
        items=[
            CatalogRunFileItem(
                id=e.id,
                data_name=e.data_name,
                execution_time=e.execution_time,
                compare_json_result=e.compare_json_result,
                type_counts=e.type_counts or {},
                phase=e.phase or "",
                result=execution_result_label(e),
                online_engineering_id=e.online_engineering_id,
                offline_engineering_id=e.offline_engineering_id,
            )
            for e in rows
        ],
    )
