import asyncio
from datetime import timedelta
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import CodeScan
from app.routers.code_reviews import module_owner, read_token
from app.services.code_review import GITLAB_KEY, CodeReviewError, gitlab_review_config
from app.services.code_review_commits import branch_head, normalize_branch
from app.services.code_scans import ACTIVE, SCAN_LABELS, ScanKind, repository_draft, scan_repository
from app.services.platform_runtime_settings import TEXT_MODEL_KEY, read_setting
from app.services.schedule_timing import shanghai_now

router = APIRouter(prefix="/api/code-scans/{kind}", tags=["code-scans"])


class ScanInput(BaseModel):
    repository_url: str = Field(min_length=1, max_length=1024)
    branch: str = Field(min_length=1, max_length=255)


async def owner(kind: ScanKind, request: Request, db: AsyncSession = Depends(get_db)) -> str:
    return await module_owner(request, db, f"/code-scans/{kind}", SCAN_LABELS[kind])


def summary(row: CodeScan):
    return {k: getattr(row, k) for k in ("id", "kind", "repository_url", "branch", "head_sha", "status",
                                         "error", "created_at", "started_at", "finished_at")}


async def owned(db, kind, user, scan_id, *, lock=False):
    query = select(CodeScan).where(CodeScan.id == scan_id, CodeScan.kind == kind, CodeScan.owner_key == user)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "检查记录不存在")
    return row


async def configuration(db):
    target, encrypted = gitlab_review_config(await read_setting(db, GITLAB_KEY))
    model = await read_setting(db, TEXT_MODEL_KEY)
    if not model.get("model") or not model.get("base_url"):
        raise CodeReviewError("请先在基础设置中配置文本模型")
    if not settings.code_scan_image.strip():
        raise CodeReviewError("请先配置代码扫描执行镜像 CODE_SCAN_IMAGE")
    return target, encrypted


@router.get("/capabilities")
async def capabilities(user: str = Depends(owner), db: AsyncSession = Depends(get_db)):
    try:
        await configuration(db)
    except CodeReviewError as exc:
        return {"ready": False, "error": str(exc)}
    return {"ready": True, "error": None}


@router.get("")
async def list_scans(kind: ScanKind, page: int = Query(1, ge=1), user: str = Depends(owner),
                     db: AsyncSession = Depends(get_db)):
    filters = (CodeScan.owner_key == user, CodeScan.kind == kind)
    now = shanghai_now()
    # A lost broker message has no container. A running executor also has its own hard deadline.
    stale = ((CodeScan.status == "queued") & (CodeScan.started_at < now - timedelta(minutes=30))) | (
        CodeScan.status.in_(("pulling", "scanning", "cleaning")) &
        (CodeScan.started_at < now - timedelta(seconds=settings.code_review_timeout_seconds + 600)))
    await db.execute(update(CodeScan).where(*filters, stale).values(
        status="failed", error="扫描执行器长时间未响应，请检查执行服务后重试", finished_at=now))
    await db.commit()
    total = await db.scalar(select(func.count()).select_from(CodeScan).where(*filters))
    rows = await db.scalars(select(CodeScan).options(defer(CodeScan.result)).where(*filters)
                            .order_by(CodeScan.id.desc()).limit(20).offset((page - 1) * 20))
    return {"items": [summary(row) for row in rows], "total": total}


@router.post("", status_code=201)
async def create(kind: ScanKind, payload: ScanInput, user: str = Depends(owner), db: AsyncSession = Depends(get_db)):
    try:
        url = repository_draft(payload.repository_url)
        branch = normalize_branch(payload.branch)
    except CodeReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    row = CodeScan(kind=kind, owner_key=user, repository_url=url, branch=branch, created_at=shanghai_now())
    db.add(row)
    await db.commit()
    return summary(row)


@router.get("/{scan_id}")
async def detail(kind: ScanKind, scan_id: int, user: str = Depends(owner), db: AsyncSession = Depends(get_db)):
    row = await owned(db, kind, user, scan_id)
    return {**summary(row), "result": row.result}


@router.post("/{scan_id}/start", status_code=202)
async def start(kind: ScanKind, scan_id: int, user: str = Depends(owner), db: AsyncSession = Depends(get_db)):
    row = await owned(db, kind, user, scan_id)
    url, branch, initial = row.repository_url, row.branch, row.status
    if initial in ACTIVE:
        raise HTTPException(409, "扫描正在执行")
    try:
        target, encrypted = await configuration(db)
        project, _ = scan_repository(url, target)
        await db.rollback()
        sha = await branch_head(f"projects/{quote(project, safe='')}/repository", target, await read_token(encrypted), branch)
    except CodeReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    row = await owned(db, kind, user, scan_id, lock=True)
    if row.status != initial:
        raise HTTPException(409, "检查状态已更新，请刷新列表")
    if initial != "draft":
        row = CodeScan(kind=kind, owner_key=user, branch=branch, repository_url=url, created_at=shanghai_now())
        db.add(row)
    row.status, row.head_sha, row.started_at = "queued", sha, shanghai_now()
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "该仓库分支已有同类扫描在运行") from None
    from app.workers.celery_app import CODE_REVIEW_QUEUE, publish_task
    from app.workers.code_scans import scan_gitlab_job
    try:
        await asyncio.to_thread(publish_task, scan_gitlab_job, [row.id], CODE_REVIEW_QUEUE)
    except Exception:
        updated = await db.execute(update(CodeScan).where(CodeScan.id == row.id, CodeScan.status == "queued")
                                   .values(status="failed", error="扫描任务入队失败", finished_at=shanghai_now()))
        await db.commit()
        if updated.rowcount:
            raise HTTPException(503, "扫描任务入队失败，请检查执行服务") from None
        await db.refresh(row)
    return summary(row)


@router.delete("/{scan_id}", status_code=204)
async def delete(kind: ScanKind, scan_id: int, user: str = Depends(owner), db: AsyncSession = Depends(get_db)):
    row = await owned(db, kind, user, scan_id, lock=True)
    if row.status in ACTIVE:
        raise HTTPException(409, "扫描仍在执行，完成后可删除")
    await db.delete(row)
    await db.commit()
