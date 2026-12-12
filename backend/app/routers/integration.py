from __future__ import annotations

import asyncio
import copy
from contextlib import ExitStack
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.apitest.post_operations import case_post_operations
from app.auth import current_user
from app.config import settings
from app.database import get_db
from app.integration.runner import public_value
from app.integration.schemas import ScenarioIn
from app.integration.snapshots import copy_snapshot_files
from app.models import ApiInterface, ApiTestCase, IntegrationRun, IntegrationScenario, PlatformRoleModuleVisibility, PlatformUser
from app.routers.project_config import require_project_config
from app.services.case_gen_lock import CasesBusy, cases_lock
from app.services.schedule_timing import shanghai_now


async def require_integration(request: Request, db: AsyncSession = Depends(get_db)):
    if not settings.auth_enabled:
        return
    session = current_user(request)
    account = await db.scalar(select(PlatformUser).where(func.lower(PlatformUser.username) == str((session or {}).get("sub", "")).lower()))
    if account is None:
        raise HTTPException(401, "未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or "/integration-tests" not in visibility.modules:
            raise HTTPException(403, "没有接口自动化测试模块的访问权限")


router = APIRouter(prefix="/api/integration-tests", tags=["integration-tests"], dependencies=[Depends(require_integration)])


def summary(row):
    return {"id": row.id, "name": row.name, "description": row.description, "priority": row.priority,
            "group_name": row.group_name, "version": row.version, "step_count": len(row.steps),
            "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat()}


async def scenario_row(db, scenario_id, lock=False):
    query = select(IntegrationScenario).where(IntegrationScenario.id == scenario_id)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "场景用例不存在")
    return row


async def case_rows(db, steps):
    ids = {step["case_id"] for step in steps}
    rows = (await db.execute(select(ApiTestCase, ApiInterface).join(ApiInterface, ApiTestCase.interface_id == ApiInterface.id)
                            .where(ApiTestCase.id.in_(ids), ApiTestCase.delete.is_(False), ApiInterface.delete.is_(False))
                            .execution_options(populate_existing=True))).all() if ids else []
    return {case.id: (case, interface) for case, interface in rows}


async def validate_cases(db, request, steps, *, missing_allowed=False):
    rows = await case_rows(db, steps)
    if not missing_allowed and any(step["case_id"] not in rows for step in steps):
        raise HTTPException(422, "所选接口用例已删除或不存在，请移除失效步骤")
    if any(op.get("enabled", True) and (op.get("type") == "database" or op.get("source") == "database")
           for case, _ in rows.values() for op in ((case.config or {}).get("pre_operations", []) + case_post_operations(case.config or {}, case.assertions or {}))):
        await require_project_config(request, db)
    return rows


async def detail(db, row):
    cases = await case_rows(db, row.steps)
    steps = []
    for step in row.steps:
        pair = cases.get(step["case_id"])
        case, interface = pair if pair else (None, None)
        steps.append({**step, "missing": pair is None, "case_name": case.name if case else "用例已删除",
                      "interface_id": interface.id if interface else None, "interface_name": interface.name if interface else "",
                      "method": (case.config or {}).get("method", interface.method) if case else "",
                      "url": (case.config or {}).get("url", interface.url) if case else "",
                      "outputs": [op.get("name") for op in case_post_operations(case.config or {}, case.assertions or {})
                                  if op.get("type") == "extract" and op.get("enabled", True)] if case else []})
    return {**summary(row), "variables": row.variables, "steps": steps}


@router.get("/scenarios")
async def list_scenarios(q: str = Query(default="", max_length=128), db: AsyncSession = Depends(get_db)):
    pattern = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = (await db.scalars(select(IntegrationScenario).where(or_(IntegrationScenario.name.ilike(pattern, escape="\\"),
                              IntegrationScenario.group_name.ilike(pattern, escape="\\"))).order_by(IntegrationScenario.group_name, IntegrationScenario.name))).all()
    return [summary(row) for row in rows]


@router.get("/scenarios/{scenario_id}")
async def get_scenario(scenario_id: int, db: AsyncSession = Depends(get_db)):
    return await detail(db, await scenario_row(db, scenario_id))


async def save_scenario(db, request, payload, row=None):
    steps = [step.model_dump() for step in payload.steps]
    cases = await validate_cases(db, request, steps, missing_allowed=True)
    previous_ids = {step["case_id"] for step in row.steps} if row else set()
    if any(step["case_id"] not in cases and step["case_id"] not in previous_ids for step in steps):
        raise HTTPException(422, "所选接口用例已删除或不存在，请重新选择")
    now = shanghai_now()
    if row is None:
        row = IntegrationScenario(created_at=now, version=1)
        db.add(row)
    else:
        if payload.version != row.version:
            raise HTTPException(409, "场景用例已被修改，请刷新后重试")
        row.version += 1
    for key in ("name", "description", "group_name", "priority", "variables"):
        setattr(row, key, getattr(payload, key))
    row.steps, row.updated_at = steps, now
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "同一分组下的场景名称已存在") from None
    await db.refresh(row)
    return await detail(db, row)


@router.post("/scenarios", status_code=201)
async def create_scenario(payload: ScenarioIn, request: Request, db: AsyncSession = Depends(get_db)):
    return await save_scenario(db, request, payload)


@router.put("/scenarios/{scenario_id}")
async def update_scenario(scenario_id: int, payload: ScenarioIn, request: Request, db: AsyncSession = Depends(get_db)):
    return await save_scenario(db, request, payload, await scenario_row(db, scenario_id, lock=True))


async def expire_runs(db, scenario_id):
    now = shanghai_now()
    await db.execute(update(IntegrationRun).where(IntegrationRun.scenario_id == scenario_id, or_(
        (IntegrationRun.status == "running") & (IntegrationRun.heartbeat_at < now - timedelta(minutes=2)),
        (IntegrationRun.status == "queued") & (IntegrationRun.created_at < now - timedelta(minutes=30))))
        .values(status="failed", error="执行服务中断或排队超时，请重新运行", finished_at=now))


@router.delete("/scenarios/{scenario_id}", status_code=204)
async def delete_scenario(scenario_id: int, db: AsyncSession = Depends(get_db)):
    row = await scenario_row(db, scenario_id, lock=True)
    await expire_runs(db, scenario_id)
    if await db.scalar(select(IntegrationRun.id).where(IntegrationRun.scenario_id == scenario_id, IntegrationRun.status.in_(["queued", "running"]))):
        raise HTTPException(409, "场景正在运行，请停止后再删除")
    await db.delete(row)
    await db.commit()


def run_summary(row):
    return {"id": row.id, "scenario_id": row.scenario_id, "scenario_name": row.scenario_name, "status": row.status,
            "cancel_requested": row.cancel_requested, "error": row.error,
            "created_at": row.created_at.isoformat(), "started_at": row.started_at.isoformat() if row.started_at else None,
            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
            "total": sum(bool(step["enabled"]) for step in row.snapshot.get("steps", [])),
            "passed": sum(item["status"] == "passed" for item in row.results),
            "failed": sum(item["status"] == "failed" for item in row.results)}


@router.post("/scenarios/{scenario_id}/runs", status_code=202)
async def start_run(scenario_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    row = await scenario_row(db, scenario_id, lock=True)
    await expire_runs(db, scenario_id)
    if not any(step["enabled"] for step in row.steps):
        raise HTTPException(422, "请至少添加并启用一个步骤")
    if await db.scalar(select(IntegrationRun.id).where(IntegrationRun.scenario_id == scenario_id, IntegrationRun.status.in_(["queued", "running"]))):
        raise HTTPException(409, "该场景已有运行中的任务")
    pairs = await validate_cases(db, request, [step for step in row.steps if step["enabled"]])
    now = shanghai_now()
    run = IntegrationRun(scenario_id=row.id, scenario_name=row.name, status="queued", created_at=now, heartbeat_at=now,
                         snapshot={}, results=[], variables={}, cancel_requested=False)
    db.add(run)
    await db.flush()
    try:
        with ExitStack() as locks:
            for interface_id in sorted({interface.id for _, interface in pairs.values()}):
                locks.enter_context(cases_lock(interface_id, "创建场景运行快照", ttl=600))
            pairs = await validate_cases(db, request, row.steps, missing_allowed=True)
            if any(step["enabled"] and step["case_id"] not in pairs for step in row.steps):
                raise HTTPException(422, "启用的接口用例已删除，请移除失效步骤")
            snapshot_steps = []
            for step in row.steps:
                if step["case_id"] not in pairs:
                    snapshot_steps.append({**step, "case_name": "用例已删除", "interface_name": "", "config": {}, "assertions": {}})
                    continue
                case, interface = pairs[step["case_id"]]
                config = copy.deepcopy(case.config or {})
                config.setdefault("method", interface.method)
                config.setdefault("url", interface.url)
                snapshot_steps.append({**step, "case_name": case.name, "interface_name": interface.name,
                                       "config": config, "assertions": copy.deepcopy(case.assertions or {})})
            snapshot = {"name": row.name, "version": row.version, "variables": row.variables, "steps": snapshot_steps}
            run.snapshot = await asyncio.to_thread(copy_snapshot_files, snapshot, run.id)
            await db.commit()
    except CasesBusy as exc:
        await db.rollback()
        raise HTTPException(409, f"接口用例正忙：{exc}") from None
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(422, str(exc)) from None
    await db.refresh(run)
    try:
        from app.workers.integration import run_integration_scenario
        run_integration_scenario.apply_async(args=[run.id], queue="celery", retry=False)
    except Exception:
        run.status, run.error, run.finished_at = "failed", "无法提交到执行队列，请检查执行服务", shanghai_now()
        await db.commit()
        raise HTTPException(503, run.error) from None
    return run_summary(run)


@router.get("/scenarios/{scenario_id}/runs")
async def list_runs(scenario_id: int, db: AsyncSession = Depends(get_db)):
    await scenario_row(db, scenario_id)
    await expire_runs(db, scenario_id)
    await db.commit()
    rows = (await db.scalars(select(IntegrationRun).where(IntegrationRun.scenario_id == scenario_id).order_by(IntegrationRun.id.desc()).limit(50))).all()
    return [run_summary(row) for row in rows]


@router.get("/runs/{run_id}")
async def get_run(run_id: int, response: Response, db: AsyncSession = Depends(get_db)):
    row = await db.get(IntegrationRun, run_id)
    if row is None:
        raise HTTPException(404, "运行记录不存在")
    await expire_runs(db, row.scenario_id)
    await db.commit()
    await db.refresh(row)
    response.headers["Cache-Control"] = "no-store"
    return {**run_summary(row), "results": public_value(row.results), "variables": public_value(row.variables)}


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.scalar(select(IntegrationRun).where(IntegrationRun.id == run_id).with_for_update())
    if row is None:
        raise HTTPException(404, "运行记录不存在")
    if row.status in {"queued", "running"}:
        row.cancel_requested = True
        if row.status == "queued":
            row.status, row.finished_at = "cancelled", shanghai_now()
        await db.commit()
    return run_summary(row)
