"""Owner-isolated Cookie/Token scan submission, cancellation, and reports."""
from __future__ import annotations

import asyncio
import copy
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import Field, field_validator, model_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import settings
from app.database import get_db
from app.models import PlatformRoleModuleVisibility, PlatformUser, SecurityTestRun
from app.security_testing import runner
from app.security_testing import credentials
from app.security_testing.rules import origin
from app.security_testing.rules import normalize_url, public_url, SENSITIVE
from app.services.platform_modules import has_module
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import BUSINESS_AI_QUEUE, publish_task
from app.workers.security_testing import security_testing_job

class SecretSafeRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def safe(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # FastAPI's default error includes raw input, which can contain tokens.
                return JSONResponse({"detail": [{"loc": error["loc"], "msg": error["msg"]} for error in exc.errors()]},
                                    status_code=422, headers={"Cache-Control": "no-store"})
        return safe


router = APIRouter(prefix="/api/security-tests", tags=["security-tests"], route_class=SecretSafeRoute)


class ScanInput(credentials.ScanCredentials):
    url: str = Field(min_length=1, max_length=2000)

    @field_validator("url")
    @classmethod
    def valid_url(cls, value):
        value = normalize_url(value)
        # Starting links are retained in the task row. Keep authentication callbacks out of them.
        from urllib.parse import parse_qsl, urlsplit
        parsed = urlsplit(value)
        if any(SENSITIVE.search(key) for key, _ in parse_qsl(parsed.query)) or "=" in parsed.fragment:
            raise ValueError("请输入站点首页或登录页地址，不要携带 Token、密码等凭据参数")
        return value

    @model_validator(mode="after")
    def same_origin_verification(self):
        if self.verification_url and origin(self.verification_url) != origin(self.url):
            raise ValueError("登录态验证地址必须与待测试网址同源")
        return self


async def require_security(request: Request, db: AsyncSession = Depends(get_db)) -> str:
    if not settings.auth_enabled:
        return "local"
    session = current_user(request) or {}
    account = await db.scalar(select(PlatformUser).where(func.lower(PlatformUser.username) == str(session.get("sub", "")).lower()))
    if account is None or account.auth_version != session.get("ver", -1):
        raise HTTPException(401, "未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or not has_module(visibility.modules, "/security-test"):
            raise HTTPException(403, "没有安全测试模块的访问权限")
    return f"user:{account.id}"


def view(row, *, detail=True):
    return {"id": row.id, "target_url": public_url(row.target_url), "status": row.status, "progress": row.progress,
            "result": row.result if detail else {"counts": (row.result or {}).get("counts", {})}, "error": row.error,
            "created_at": row.created_at.isoformat(), "finished_at": row.finished_at.isoformat() if row.finished_at else None}


async def expire(db, owner):
    now = shanghai_now()
    expired = (await db.scalars(update(SecurityTestRun).where(SecurityTestRun.owner_key == owner,
        SecurityTestRun.status.in_(runner.ACTIVE), SecurityTestRun.heartbeat_at < now - timedelta(minutes=5))
        .values(status="failed", error="扫描服务中断或启动超时，请重新发起测试", progress="扫描未完成", finished_at=now)
        .returning(SecurityTestRun.id))).all()
    await db.commit()
    for run_id in expired:
        await asyncio.to_thread(credentials.discard, run_id)


async def owned(db, owner, run_id, *, lock=False):
    statement = select(SecurityTestRun).where(SecurityTestRun.id == run_id, SecurityTestRun.owner_key == owner)
    if lock:
        statement = statement.with_for_update()
    row = await db.scalar(statement)
    if row is None:
        raise HTTPException(404, "扫描记录不存在")
    return row


@router.get("")
async def list_runs(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=50),
                    owner: str = Depends(require_security), db: AsyncSession = Depends(get_db)):
    await expire(db, owner)
    total = await db.scalar(select(func.count()).select_from(SecurityTestRun).where(SecurityTestRun.owner_key == owner))
    rows = (await db.scalars(select(SecurityTestRun).where(SecurityTestRun.owner_key == owner)
             .order_by(SecurityTestRun.id.desc()).offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [view(row, detail=False) for row in rows], "total": total}


@router.post("", status_code=201)
async def create_run(payload: ScanInput, owner: str = Depends(require_security), db: AsyncSession = Depends(get_db)):
    await expire(db, owner)
    now = shanghai_now()
    # 加密一次，同时供本次任务（Redis）与"再次扫描"（DB）复用；明文永不落库。
    cipher = await asyncio.to_thread(credentials.encrypt, payload)
    row = SecurityTestRun(owner_key=owner, target_url=payload.url, status="queued", progress="等待自动注入认证信息",
                          result={"auth_method": payload.method()}, credentials_cipher=cipher,
                          created_at=now, heartbeat_at=now)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "已有安全测试进行中，请先完成或取消") from exc
    try:
        await asyncio.to_thread(credentials.store_cipher, row.id, cipher)
        await asyncio.to_thread(publish_task, security_testing_job, [row.id], queue=BUSINESS_AI_QUEUE)
    except Exception:
        await asyncio.to_thread(credentials.discard, row.id)
        row.status, row.error, row.progress = "failed", "任务服务暂不可用，请稍后重试", "启动失败"
        row.finished_at = shanghai_now()
        await db.commit()
        raise HTTPException(503, row.error)
    return view(row)


@router.post("/verify-auth")
async def verify_auth(payload: ScanInput, owner: str = Depends(require_security)):
    """校验鉴权是否有效，作为扫描第一步；不占用 ZAP 租约、不产生扫描记录。"""
    valid, message = await asyncio.to_thread(runner.verify_authentication, payload.url, payload)
    if not valid:
        raise HTTPException(400, message)
    return {"valid": True, "message": message}


@router.post("/{run_id}/rescan", status_code=201)
async def rescan_run(run_id: int, owner: str = Depends(require_security), db: AsyncSession = Depends(get_db)):
    """复用历史记录中加密保存的鉴权重新发起扫描；凭据失效会明确提示。"""
    await expire(db, owner)
    source = await owned(db, owner, run_id)
    if not source.credentials_cipher:
        raise HTTPException(400, "该记录未保存鉴权信息，请重新填写鉴权 Header 后开始扫描")
    try:
        auth = await asyncio.to_thread(credentials.restore, source.credentials_cipher)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    valid, message = await asyncio.to_thread(runner.verify_authentication, source.target_url, auth)
    if not valid:
        raise HTTPException(400, message)
    now = shanghai_now()
    row = SecurityTestRun(owner_key=owner, target_url=source.target_url, status="queued", progress="等待自动注入认证信息",
                          result={"auth_method": auth.method()}, credentials_cipher=source.credentials_cipher,
                          created_at=now, heartbeat_at=now)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "已有安全测试进行中，请先完成或取消") from exc
    try:
        await asyncio.to_thread(credentials.store_cipher, row.id, source.credentials_cipher)
        await asyncio.to_thread(publish_task, security_testing_job, [row.id], queue=BUSINESS_AI_QUEUE)
    except Exception:
        await asyncio.to_thread(credentials.discard, row.id)
        row.status, row.error, row.progress = "failed", "任务服务暂不可用，请稍后重试", "启动失败"
        row.finished_at = shanghai_now()
        await db.commit()
        raise HTTPException(503, row.error)
    return view(row)


@router.get("/{run_id}")
async def get_run(run_id: int, owner: str = Depends(require_security), db: AsyncSession = Depends(get_db)):
    await expire(db, owner)
    return view(await owned(db, owner, run_id))


@router.delete("/{run_id}", status_code=204)
async def delete_run(run_id: int, owner: str = Depends(require_security), db: AsyncSession = Depends(get_db)):
    # 正在扫描的记录也可删除：worker 的 _save 条件更新会因行消失而抛 Stopped，
    # 随即在 finally 中释放 ZAP 租约与凭据，不会留下悬挂任务。
    await owned(db, owner, run_id)
    await db.execute(delete(SecurityTestRun).where(SecurityTestRun.id == run_id, SecurityTestRun.owner_key == owner))
    await db.commit()
    await asyncio.to_thread(credentials.discard, run_id)


@router.post("/{run_id}/cancel")
async def cancel_run(run_id: int, owner: str = Depends(require_security), db: AsyncSession = Depends(get_db)):
    row = await owned(db, owner, run_id, lock=True)
    if row.status in runner.ACTIVE:
        row.status, row.progress, row.finished_at = "cancelled", "已取消", shanghai_now()
        result = copy.deepcopy(row.result or {})
        result["partial"] = True
        for stage in result.get("stages", []):
            if stage["status"] == "running":
                stage.update(status="cancelled", error="用户取消了本次测试")
        row.result = result
        await db.commit()
        await asyncio.to_thread(credentials.discard, run_id)
    return view(row)
