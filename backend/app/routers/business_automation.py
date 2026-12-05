"""Record, edit and replay saved Playwright scripts."""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.business_automation.live import abort_live, begin_live, live_shot, live_state, push_command, stop_live
from app.business_automation.steps import SHOT_DIR, StepError, parse_script
from app.config import settings
from app.database import get_db
from app.models import BusinessAutomationCase, BusinessAutomationRun, PlatformRoleModuleVisibility, PlatformUser
from app.services.platform_modules import has_module
from app.services.schedule_timing import shanghai_now
from app.workers.business_automation import business_automation_job, business_automation_live
from app.workers.celery_app import publish_task

router = APIRouter(prefix="/api/business-automation", tags=["business-automation"])
logger = logging.getLogger(__name__)


class CaseTitle(BaseModel):
    title: str = Field(min_length=1, max_length=80)

    @field_validator("title", mode="before")
    @classmethod
    def trim_title(cls, value):
        return value.strip() if isinstance(value, str) else value


class CaseInput(CaseTitle):
    steps: str | None = Field(default=None, min_length=1, max_length=8000)


class ScriptInput(BaseModel):
    script: str = Field(min_length=1, max_length=40000)


class RecordStart(BaseModel):
    url: str = ""


class NewRecording(CaseTitle):
    url: str = Field(min_length=1)


class LiveInput(BaseModel):
    op: str
    url: str = ""
    x: int = 0
    y: int = 0
    text: str = ""
    key: str = ""
    delta_x: float = Field(default=0, ge=-10000, le=10000, allow_inf_nan=False)
    delta_y: float = Field(default=0, ge=-10000, le=10000, allow_inf_nan=False)


async def require_automation(request: Request, db: AsyncSession = Depends(get_db)) -> str:
    if not settings.auth_enabled:
        return "local"
    session = current_user(request)
    account = await db.scalar(
        select(PlatformUser).where(func.lower(PlatformUser.username) == str((session or {}).get("sub", "")).lower())
    )
    if account is None or account.auth_version != (session or {}).get("ver", 0):
        raise HTTPException(401, "未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or not has_module(visibility.modules, "/business-tests/automation"):
            raise HTTPException(403, "没有业务自动化测试模块的访问权限")
    return f"user:{account.id}"


def _public_step(step: dict) -> dict:
    return {
        "index": step.get("index"),
        "name": step.get("name") or "",
        "status": step.get("status") or "pending",
        "detail": step.get("detail") or "-",
    }


def _run_view(row: BusinessAutomationRun) -> dict:
    return {
        "id": row.id,
        "case_id": row.case_id,
        "title": row.title,
        "script": row.script,
        "status": row.status,
        "steps": [_public_step(step) for step in row.steps or []],
        "screenshot_version": row.screenshot_version,
        "error": row.error,
        "created_at": row.created_at.isoformat(),
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


def _case_view(row: BusinessAutomationCase, latest: BusinessAutomationRun | None) -> dict:
    start_url = ""
    for step in row.actions or []:
        action = step.get("action") if isinstance(step, dict) else None
        if isinstance(action, dict) and action.get("kind") == "goto" and action.get("url"):
            start_url = action["url"]
            break
    if not start_url and row.steps_text:
        match = re.search(r"https?://[^\s，。,;；]+", row.steps_text, re.IGNORECASE)
        if match:
            start_url = match.group().rstrip(")，。）】]")
    return {
        "id": row.id,
        "title": row.title,
        "steps_text": row.steps_text,
        "start_url": start_url,
        "script": row.script or "",
        "is_draft": row.is_draft,
        "record_status": row.record_status,
        "record_error": row.record_error,
        "updated_at": row.updated_at.isoformat(),
        "latest_run": None if latest is None else {
            "id": latest.id,
            "status": latest.status,
            "created_at": latest.created_at.isoformat(),
        },
    }


async def _expire(db: AsyncSession, owner: str) -> None:
    now = shanghai_now()
    expired_recording = now - timedelta(minutes=10)
    await db.execute(
        update(BusinessAutomationRun)
        .where(
            BusinessAutomationRun.owner_key == owner,
            or_(
                (BusinessAutomationRun.status == "running") & (BusinessAutomationRun.heartbeat_at < now - timedelta(minutes=10)),
                (BusinessAutomationRun.status == "queued") & (BusinessAutomationRun.created_at < now - timedelta(minutes=30)),
            ),
        )
        .values(status="failed", error="回放服务中断或排队超时，请重新回放", finished_at=now)
    )
    await db.execute(delete(BusinessAutomationCase).where(
        BusinessAutomationCase.owner_key == owner,
        BusinessAutomationCase.is_draft.is_(True),
        BusinessAutomationCase.heartbeat_at < expired_recording,
    ))
    await db.execute(
        update(BusinessAutomationCase)
        .where(
            BusinessAutomationCase.owner_key == owner,
            BusinessAutomationCase.record_status == "recording",
            BusinessAutomationCase.heartbeat_at < expired_recording,
        )
        .values(record_status="failed", record_error="录制服务中断，请重新录制", updated_at=now)
    )


async def _case(db: AsyncSession, owner: str, case_id: int, *, lock: bool = False) -> BusinessAutomationCase:
    query = select(BusinessAutomationCase).where(BusinessAutomationCase.id == case_id, BusinessAutomationCase.owner_key == owner)
    row = await db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)
    if row is None:
        raise HTTPException(404, "记录不存在")
    return row


async def _latest(db: AsyncSession, case_id: int) -> BusinessAutomationRun | None:
    return await db.scalar(
        select(BusinessAutomationRun)
        .where(BusinessAutomationRun.case_id == case_id)
        .order_by(BusinessAutomationRun.id.desc())
        .limit(1)
    )


async def _has_active_replay(db: AsyncSession, owner: str) -> bool:
    return await db.scalar(
        select(BusinessAutomationRun.id).where(
            BusinessAutomationRun.owner_key == owner,
            BusinessAutomationRun.status.in_(("queued", "running")),
        ).limit(1)
    ) is not None


async def _active_recording_id(db: AsyncSession, owner: str) -> int | None:
    return await db.scalar(
        select(BusinessAutomationCase.id).where(
            BusinessAutomationCase.owner_key == owner, BusinessAutomationCase.record_status == "recording",
        ).order_by(BusinessAutomationCase.id.desc()).limit(1)
    )


@router.get("/tasks")
async def list_cases(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    title: str = Query(default="", max_length=80),
    record_status: str = Query(default=""),
    owner: str = Depends(require_automation),
    db: AsyncSession = Depends(get_db),
):
    await _expire(db, owner)
    await db.commit()
    filters = [
        BusinessAutomationCase.owner_key == owner,
        BusinessAutomationCase.is_draft.is_(False),
        BusinessAutomationCase.record_status != "idle",
        func.btrim(BusinessAutomationCase.script, " \t\r\n") != "",
    ]
    keyword = title.strip()
    if keyword:
        filters.append(BusinessAutomationCase.title.ilike(f"%{keyword}%"))
    status = record_status.strip()
    if status in {"idle", "recording", "recorded", "failed"}:
        filters.append(BusinessAutomationCase.record_status == status)
    total = await db.scalar(
        select(func.count()).select_from(BusinessAutomationCase).where(*filters)
    )
    rows = (
        await db.scalars(
            select(BusinessAutomationCase)
            .where(*filters)
            .order_by(BusinessAutomationCase.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    items = []
    for row in rows:
        items.append(_case_view(row, await _latest(db, row.id)))
    return {
        "items": items, "total": total or 0,
        "recording_id": await _active_recording_id(db, owner), "replay_active": await _has_active_replay(db, owner),
    }


def _new_case(title: str, owner: str, steps: str = "") -> BusinessAutomationCase:
    now = shanghai_now()
    return BusinessAutomationCase(
        owner_key=owner,
        title=title,
        steps_text=steps,
        script="",
        actions=[],
        record_status="idle",
        created_at=now,
        updated_at=now,
        heartbeat_at=now,
    )


@router.post("/tasks", status_code=201)
async def create_case(payload: CaseInput, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    row = _new_case(payload.title, owner, (payload.steps or "").strip())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _case_view(row, None)


@router.get("/tasks/{case_id}")
async def get_case(case_id: int, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    row = await _case(db, owner, case_id)
    return _case_view(row, await _latest(db, row.id))


@router.put("/tasks/{case_id}")
async def update_case(case_id: int, payload: CaseInput, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    row = await _case(db, owner, case_id, lock=True)
    if row.record_status == "recording":
        raise HTTPException(409, "录制结束后才能编辑")
    steps = payload.steps.strip() if payload.steps is not None else row.steps_text
    row.title = payload.title
    if steps != row.steps_text:
        row.steps_text = steps
        row.script = ""
        row.actions = []
        row.record_status = "idle"
        row.record_error = None
    row.updated_at = shanghai_now()
    await db.commit()
    await db.refresh(row)
    return _case_view(row, await _latest(db, row.id))


@router.put("/tasks/{case_id}/playwright")
async def update_script(case_id: int, payload: ScriptInput, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    row = await _case(db, owner, case_id, lock=True)
    if row.record_status == "recording":
        raise HTTPException(409, "录制结束后才能修改脚本")
    latest = await _latest(db, row.id)
    if latest and latest.status in {"queued", "running"}:
        raise HTTPException(409, "回放结束后才能修改脚本")
    try:
        actions = parse_script(payload.script)
    except StepError as exc:
        raise HTTPException(422, str(exc)) from exc
    row.script = payload.script.strip()
    row.actions = actions
    row.is_draft = False
    row.record_status = "recorded"
    row.record_error = None
    row.updated_at = shanghai_now()
    row.heartbeat_at = shanghai_now()
    await db.commit()
    await db.refresh(row)
    return _case_view(row, await _latest(db, row.id))


@router.post("/tasks/{case_id}/cancel-record")
async def cancel_record(case_id: int, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    row = await _case(db, owner, case_id, lock=True)
    if row.is_draft:
        if row.record_status == "recording":
            abort_live(case_id)
        await db.delete(row)
        await db.commit()
        return Response(status_code=204)
    if row.record_status == "recording":
        abort_live(case_id)
        now = shanghai_now()
        row.record_status = "recorded" if row.script else "idle"
        row.record_error = None
        row.updated_at = now
        row.heartbeat_at = now
        await db.commit()
        await db.refresh(row)
    return _case_view(row, await _latest(db, row.id))


@router.delete("/tasks/{case_id}", status_code=204)
async def delete_case(case_id: int, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    row = await _case(db, owner, case_id, lock=True)
    if row.record_status == "recording":
        raise HTTPException(409, "录制结束后才能删除")
    runs = (
        await db.scalars(select(BusinessAutomationRun).where(BusinessAutomationRun.case_id == case_id))
    ).all()
    if any(item.status in {"queued", "running"} for item in runs):
        raise HTTPException(409, "回放结束后才能删除")
    ids = [item.id for item in runs]
    await db.delete(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "该自动化任务已被基准对比任务使用，请先修改或删除相关对比任务") from None
    for run_id in ids:
        (SHOT_DIR / f"{run_id}.png").unlink(missing_ok=True)


async def _lock_recording_owner(db: AsyncSession, owner: str) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"business-automation-record:{owner}"})
    await _expire(db, owner)


@router.post("/tasks/record", status_code=202)
async def record_new_case(payload: NewRecording, request: Request, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    await _lock_recording_owner(db, owner)
    if await _active_recording_id(db, owner) is not None:
        raise HTTPException(409, "已有脚本正在录制")
    row = _new_case(payload.title, owner)
    row.is_draft = True
    db.add(row)
    await db.flush()
    return await _start_recording(db, row, payload.url, request, None)


@router.post("/tasks/{case_id}/record", status_code=202)
async def record_case(case_id: int, payload: RecordStart, request: Request, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    await _lock_recording_owner(db, owner)
    row = await _case(db, owner, case_id, lock=True)
    if row.record_status == "recording":
        raise HTTPException(409, "正在录制")
    latest = await _latest(db, row.id)
    if latest and latest.status in {"queued", "running"}:
        raise HTTPException(409, "回放结束后才能录制")
    if await _active_recording_id(db, owner) is not None:
        raise HTTPException(409, "已有脚本正在录制")
    return await _start_recording(db, row, payload.url, request, latest)


async def _start_recording(db: AsyncSession, row: BusinessAutomationCase, url: str, request: Request, latest: BusinessAutomationRun | None) -> dict:
    now = shanghai_now()
    row.record_status = "recording"
    row.record_error = None
    row.heartbeat_at = now
    row.updated_at = now
    session = begin_live(row.id)
    await db.commit()
    cookies = [{"name": name, "value": value} for name, value in request.cookies.items() if value]
    try:
        publish_task(business_automation_live, [row.id, url, cookies, session], queue=settings.business_ai_queue)
    except Exception as exc:
        case_id = row.id
        logger.exception("Failed to queue recording for case %s", case_id)
        row = await _case(db, row.owner_key, case_id, lock=True)
        if row.record_status == "recording":
            abort_live(case_id)
            if row.is_draft:
                await db.delete(row)
            else:
                row.record_status = "failed"
                row.record_error = "录制任务提交失败，请重试"
                row.updated_at = shanghai_now()
            await db.commit()
        raise HTTPException(503, "录制任务提交失败，请重试") from exc
    return _case_view(row, latest)


@router.get("/tasks/{case_id}/live")
async def get_live(case_id: int, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    await _case(db, owner, case_id)
    return live_state(case_id)


@router.get("/tasks/{case_id}/live/shot")
async def get_live_shot(case_id: int, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    await _case(db, owner, case_id)
    data = live_shot(case_id)
    if not data:
        raise HTTPException(404, "画面还没准备好")
    return Response(content=data, media_type="image/jpeg", headers={"cache-control": "no-store"})


@router.post("/tasks/{case_id}/live/input")
async def live_input(case_id: int, payload: LiveInput, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    row = await _case(db, owner, case_id)
    if row.record_status != "recording":
        raise HTTPException(409, "当前没有录制中的任务")
    push_command(case_id, payload.model_dump())
    return {"ok": True}


@router.post("/tasks/{case_id}/live/stop")
async def live_stop(case_id: int, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    row = await _case(db, owner, case_id)
    stop_live(case_id, cancel=False)
    return _case_view(row, await _latest(db, row.id))


@router.post("/tasks/{case_id}/replay", status_code=202)
async def replay_case(case_id: int, request: Request, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    await _expire(db, owner)
    if await _has_active_replay(db, owner):
        raise HTTPException(409, "已有回放正在执行，完成后可以再回放")
    case = await _case(db, owner, case_id, lock=True)
    if case.record_status == "recording":
        raise HTTPException(409, "录制结束后才能回放")
    if not case.script.strip():
        raise HTTPException(409, "请先录制脚本")
    try:
        recorded = case.actions if case.actions else parse_script(case.script)
    except StepError as exc:
        raise HTTPException(409, str(exc)) from exc
    steps = []
    for index, item in enumerate(recorded, start=1):
        action = item.get("action") if isinstance(item, dict) else None
        if not isinstance(action, dict):
            raise HTTPException(409, "请先录制脚本")
        steps.append({
            "index": index,
            "name": item.get("name") or f"步骤 {index}",
            "status": "pending",
            "detail": "-",
            "action": action,
        })
    now = shanghai_now()
    row = BusinessAutomationRun(
        case_id=case.id,
        owner_key=owner,
        title=case.title,
        steps_text=case.steps_text,
        script=case.script,
        status="queued",
        steps=steps,
        screenshot_version=0,
        created_at=now,
        heartbeat_at=now,
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "已有回放正在执行，完成后可以再回放") from None
    await db.refresh(row)
    cookies = [{"name": name, "value": value} for name, value in request.cookies.items() if value]
    publish_task(business_automation_job, [row.id, cookies], queue=settings.business_ai_queue)
    return _run_view(row)


@router.get("/tasks/{case_id}/runs")
async def list_runs(case_id: int, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    await _case(db, owner, case_id)
    await _expire(db, owner)
    await db.commit()
    rows = (
        await db.scalars(
            select(BusinessAutomationRun)
            .where(BusinessAutomationRun.case_id == case_id, BusinessAutomationRun.owner_key == owner)
            .order_by(BusinessAutomationRun.id.desc())
            .limit(20)
        )
    ).all()
    return {"items": [_run_view(row) for row in rows]}


@router.get("/runs/{run_id}")
async def get_run(run_id: int, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    await _expire(db, owner)
    await db.commit()
    row = await db.scalar(
        select(BusinessAutomationRun).where(BusinessAutomationRun.id == run_id, BusinessAutomationRun.owner_key == owner)
    )
    if row is None:
        raise HTTPException(404, "运行记录不存在")
    return _run_view(row)


@router.get("/runs/{run_id}/screenshot")
async def screenshot(run_id: int, owner: str = Depends(require_automation), db: AsyncSession = Depends(get_db)):
    row = await db.scalar(
        select(BusinessAutomationRun).where(BusinessAutomationRun.id == run_id, BusinessAutomationRun.owner_key == owner)
    )
    if row is None:
        raise HTTPException(404, "运行记录不存在")
    path = Path(SHOT_DIR / f"{row.id}.png")
    if row.screenshot_version < 1 or not path.is_file():
        raise HTTPException(404, "暂无结果截图")
    return FileResponse(path, media_type="image/png", headers={"cache-control": "no-store"})
