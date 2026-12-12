import asyncio
import logging
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import AnyHttpUrl, BaseModel, Field, SecretStr, field_validator
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import ExploratoryTestRun
from app.routers.code_reviews import module_owner
from app.services.exploration_login import discard_login, store_login
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import publish_task
from app.workers.exploratory_testing import REPORT_DIR, exploratory_test_job, runner_endpoint

router = APIRouter(prefix="/api/exploratory-tests", tags=["exploratory-tests"])
logger = logging.getLogger(__name__)


class ExplorationInput(BaseModel):
    url: AnyHttpUrl
    login_url: AnyHttpUrl | None = None
    username: SecretStr = SecretStr("")
    password: SecretStr = SecretStr("")
    max_actions: int = Field(default=30, ge=1, le=100)
    max_seconds: int = Field(default=60, ge=10, le=300)

    @field_validator("url", "login_url")
    @classmethod
    def url_without_credentials(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is not None and urlsplit(str(value)).username is not None:
            raise ValueError("网址中不能包含账号或密码")
        return value

    def login_payload(self) -> dict[str, str] | None:
        username = self.username.get_secret_value().strip()
        password = self.password.get_secret_value()
        if not (username or password or self.login_url):
            return None
        if not username or not password:
            raise HTTPException(422, "使用登录时请同时填写账号和密码")
        if any(len(value) > 512 or any(ord(char) < 32 for char in value) for value in (username, password)):
            raise HTTPException(422, "账号和密码各最多 512 个字符，且不能包含换行或控制字符")
        login = self.login_url
        if login and (login.scheme, login.host, login.port) != (self.url.scheme, self.url.host, self.url.port):
            raise HTTPException(422, "登录页与起始网址必须使用同一协议、主机和端口")
        return {"url": str(login) if login else "", "username": username, "password": password}


async def require_exploration(request: Request, db: AsyncSession = Depends(get_db)) -> str:
    return await module_owner(request, db, "/exploratory-tests", "探索性测试") if settings.auth_enabled else "local"


def _view(run: ExploratoryTestRun) -> dict:
    return {
        "id": run.id, "url": run.url, "max_actions": run.max_actions, "max_seconds": run.max_seconds,
        "status": run.status, "error": run.error, "report_ready": run.report_ready,
        "created_at": run.created_at.isoformat(),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


async def _expire_runs(db: AsyncSession, owner: str) -> None:
    now = shanghai_now()
    await db.execute(update(ExploratoryTestRun).where(
        ExploratoryTestRun.owner_key == owner,
        or_(
            (ExploratoryTestRun.status == "running") & (ExploratoryTestRun.started_at < now - timedelta(minutes=10)),
            (ExploratoryTestRun.status == "queued") & (ExploratoryTestRun.created_at < now - timedelta(minutes=30)),
        ),
    ).values(status="failed", error="探索服务中断或排队超时，请重新发起", finished_at=now))
    await db.commit()


async def _runner_ready(*, requires_login: bool = False) -> bool:
    if not settings.testar_runner_url.strip():
        return False
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            response = await client.get(runner_endpoint("/health"))
            return response.status_code == 200 and (
                not requires_login or response.headers.get("X-TESTAR-Login") == "1"
            )
    except (httpx.HTTPError, httpx.InvalidURL):
        return False


@router.get("/capabilities")
async def capabilities(_owner: str = Depends(require_exploration)):
    return {"ready": await _runner_ready()}


@router.get("/runs")
async def list_runs(
    page: int = Query(1, ge=1), owner: str = Depends(require_exploration), db: AsyncSession = Depends(get_db),
):
    await _expire_runs(db, owner)
    condition = ExploratoryTestRun.owner_key == owner
    total = await db.scalar(select(func.count()).select_from(ExploratoryTestRun).where(condition))
    rows = await db.scalars(select(ExploratoryTestRun).where(condition)
                            .order_by(ExploratoryTestRun.id.desc()).offset((page - 1) * 20).limit(20))
    return {"items": [_view(row) for row in rows], "total": total}


@router.post("/runs", status_code=202)
async def start_run(
    payload: ExplorationInput, owner: str = Depends(require_exploration), db: AsyncSession = Depends(get_db),
):
    login = payload.login_payload()
    await _expire_runs(db, owner)
    if not await _runner_ready(requires_login=login is not None):
        detail = "TESTAR 登录执行器未就绪，请检查服务部署" if login else "TESTAR 执行器未就绪，请检查服务部署"
        raise HTTPException(503, detail)
    run = ExploratoryTestRun(
        owner_key=owner, url=str(payload.url), max_actions=payload.max_actions, max_seconds=payload.max_seconds,
        status="queued", created_at=shanghai_now(),
    )
    db.add(run)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "已有探索任务正在排队或执行，请等待完成") from None
    login_key = None
    try:
        if login:
            login_key = await asyncio.to_thread(store_login, run.id, login)
        args = [run.id, login_key] if login_key else [run.id]
        await asyncio.to_thread(
            publish_task, exploratory_test_job, args, queue="exploratory_testing",
            argsrepr=f"({run.id}, <login key>)" if login_key else None,
        )
    except Exception:
        logger.exception("Could not publish TESTAR run %s", run.id)
        if login_key:
            await asyncio.to_thread(discard_login, run.id)
        await db.execute(update(ExploratoryTestRun)
                         .where(ExploratoryTestRun.id == run.id, ExploratoryTestRun.status == "queued")
                         .values(status="failed", error="任务队列暂不可用", finished_at=shanghai_now()))
        await db.commit()
        raise HTTPException(503, "任务队列暂不可用") from None
    return _view(run)


@router.get("/runs/{run_id}/report")
async def report(
    run_id: int, owner: str = Depends(require_exploration), db: AsyncSession = Depends(get_db),
):
    ready = await db.scalar(select(ExploratoryTestRun.report_ready).where(
        ExploratoryTestRun.id == run_id, ExploratoryTestRun.owner_key == owner,
    ))
    path = REPORT_DIR / f"{run_id}.zip"
    if not ready or not path.is_file():
        raise HTTPException(404, "暂无可下载的 TESTAR 报告")
    return FileResponse(path, media_type="application/zip", filename=f"testar-{run_id}.zip",
                        headers={"Cache-Control": "no-store"})
