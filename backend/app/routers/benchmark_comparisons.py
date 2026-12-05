"""Comparison task definitions linked to the existing benchmark and automation lists."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import BenchmarkComparisonTask, BenchmarkData, BusinessAutomationCase
from app.routers.benchmark_data import require_benchmark, require_benchmark_access
from app.routers.business_automation import require_automation
from app.services.benchmark_data import file_path
from app.services.schedule_timing import shanghai_now

router = APIRouter(prefix="/api/benchmark-comparisons", tags=["benchmark-comparisons"])


class ComparisonInput(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    benchmark_data_id: int = Field(gt=0)
    automation_case_id: int = Field(gt=0)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if not value.strip():
            raise ValueError("请输入任务名称")
        return value.strip()


class ComparisonUpdate(ComparisonInput):
    version: int = Field(ge=1)


async def require_comparison(request: Request, db: AsyncSession = Depends(get_db)):
    return await require_benchmark_access(request, db, "/benchmark/comparisons")


async def require_sources(request: Request, owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    await require_benchmark(request, db)
    await require_automation(request, db)
    return owner


def pattern(value):
    return "%" + value.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def view(task, baseline, automation):
    return {"id": task.id, "name": task.name, "benchmark_data_id": baseline.id, "automation_case_id": automation.id,
            "benchmark_data": {"id": baseline.id, "name": baseline.name, "kind": baseline.kind, "filename": baseline.filename},
            "automation_task": {"id": automation.id, "title": automation.title, "record_status": automation.record_status},
            "version": task.version, "created_at": task.created_at.isoformat(), "updated_at": task.updated_at.isoformat()}


def joined():
    return select(BenchmarkComparisonTask, BenchmarkData, BusinessAutomationCase).join(
        BenchmarkData, BenchmarkData.id == BenchmarkComparisonTask.benchmark_data_id).join(
        BusinessAutomationCase, BusinessAutomationCase.id == BenchmarkComparisonTask.automation_case_id)


async def owned(db, owner, identifier, lock=False):
    query = select(BenchmarkComparisonTask).where(BenchmarkComparisonTask.id == identifier, BenchmarkComparisonTask.owner_key == owner)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "对比任务不存在")
    return row


async def sources(db, owner, payload):
    baseline = await db.scalar(select(BenchmarkData).where(BenchmarkData.id == payload.benchmark_data_id, BenchmarkData.owner_key == owner).with_for_update())
    automation = await db.scalar(select(BusinessAutomationCase).where(
        BusinessAutomationCase.id == payload.automation_case_id, BusinessAutomationCase.owner_key == owner,
        BusinessAutomationCase.is_draft.is_(False),
    ).with_for_update())
    if baseline is None:
        raise HTTPException(422, "所选基准数据不存在，请重新选择")
    if automation is None:
        raise HTTPException(422, "所选自动化任务不存在，请重新选择")
    if not file_path(baseline.file_key).is_file():
        raise HTTPException(409, "所选基准数据文件已不可用，请重新上传或选择其他数据")
    return baseline, automation


async def commit(db):
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "已存在同名对比任务，请更换任务名称") from None


@router.get("/options/{source}")
async def options(source: Literal["data", "automation"], response: Response, keyword: str = Query("", max_length=128),
                  page: int = Query(1, ge=1), owner=Depends(require_sources), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    model = BenchmarkData if source == "data" else BusinessAutomationCase
    title = model.name if source == "data" else model.title
    conditions = [model.owner_key == owner]
    if source == "automation":
        conditions.append(BusinessAutomationCase.is_draft.is_(False))
    if keyword.strip():
        conditions.append(title.ilike(pattern(keyword), escape="\\"))
    total = await db.scalar(select(func.count()).select_from(model).where(*conditions))
    rows = (await db.scalars(select(model).where(*conditions).order_by(model.id.desc()).offset((page - 1) * 50).limit(50))).all()
    items = [{"id": row.id, "name": row.name, "kind": row.kind, "filename": row.filename} if source == "data"
             else {"id": row.id, "title": row.title, "record_status": row.record_status} for row in rows]
    return {"items": items, "total": total}


@router.get("")
async def list_tasks(response: Response, name: str = Query("", max_length=128), page: int = Query(1, ge=1),
                     owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    conditions = [BenchmarkComparisonTask.owner_key == owner]
    if name.strip():
        conditions.append(BenchmarkComparisonTask.name.ilike(pattern(name), escape="\\"))
    total = await db.scalar(select(func.count()).select_from(BenchmarkComparisonTask).where(*conditions))
    rows = (await db.execute(joined().where(*conditions).order_by(BenchmarkComparisonTask.id.desc()).offset((page - 1) * 20).limit(20))).all()
    return {"items": [view(*row) for row in rows], "total": total}


@router.post("", status_code=201)
async def create_task(payload: ComparisonInput, owner=Depends(require_sources), db: AsyncSession = Depends(get_db)):
    baseline, automation = await sources(db, owner, payload)
    now = shanghai_now()
    task = BenchmarkComparisonTask(owner_key=owner, name=payload.name, benchmark_data_id=baseline.id,
                                   automation_case_id=automation.id, version=1, created_at=now, updated_at=now)
    db.add(task)
    await commit(db)
    return view(task, baseline, automation)


@router.put("/{identifier}")
async def update_task(identifier: int, payload: ComparisonUpdate, owner=Depends(require_sources), db: AsyncSession = Depends(get_db)):
    task = await owned(db, owner, identifier, lock=True)
    if task.version != payload.version:
        raise HTTPException(409, "任务已被更新，请刷新列表后重新编辑")
    baseline, automation = await sources(db, owner, payload)
    task.name, task.benchmark_data_id, task.automation_case_id = payload.name, baseline.id, automation.id
    task.version += 1
    task.updated_at = shanghai_now()
    await commit(db)
    return view(task, baseline, automation)


@router.delete("/{identifier}", status_code=204)
async def delete_task(identifier: int, owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    task = await owned(db, owner, identifier, lock=True)
    await db.delete(task)
    await db.commit()
    return Response(status_code=204)
