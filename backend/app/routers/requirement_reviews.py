from __future__ import annotations

import asyncio
import copy
from datetime import timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import settings
from app.database import get_db
from app.models import PlatformRoleModuleVisibility, PlatformUser, RequirementReview
from app.requirement_review.ai import ReviewError, model_configuration
from app.requirement_review.documents import EXTENSIONS, MAX_FILES, MAX_FILE_BYTES, MAX_TEXT_CHARS, MAX_TOTAL_BYTES, DocumentError, extract_document
from app.services.document_images import extract_images
from app.services.schedule_timing import shanghai_now
from app.services.platform_modules import has_module


async def require_review(request: Request, db: AsyncSession = Depends(get_db)) -> str:
    if not settings.auth_enabled:
        return "local"
    session = current_user(request)
    account = await db.scalar(select(PlatformUser).where(func.lower(PlatformUser.username) == str((session or {}).get("sub", "")).lower()))
    if account is None or account.auth_version != (session or {}).get("ver", 0):
        raise HTTPException(401, "未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or not has_module(visibility.modules, "/business-tests/requirements"):
            raise HTTPException(403, "没有需求评审模块的访问权限")
    return f"user:{account.id}"


router = APIRouter(prefix="/api/requirement-reviews", tags=["requirement-reviews"])
_UPLOAD_LIMIT = asyncio.Semaphore(3)


def summary(row):
    return {"id": row.id, "title": row.title, "description": row.description, "files": row.files,
            "status": row.status, "model_name": row.model_name, "error": row.error, "cancel_requested": row.cancel_requested,
            "created_at": row.created_at.isoformat(), "started_at": row.started_at.isoformat() if row.started_at else None,
            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
            "issue_count": len((row.result or {}).get("issues", [])), "counts": (row.result or {}).get("counts", {})}


async def expire_stale(db, owner):
    now = shanghai_now()
    await db.execute(update(RequirementReview).where(RequirementReview.owner_key == owner, or_(
        (RequirementReview.status == "running") & (RequirementReview.heartbeat_at < now - timedelta(minutes=3)),
        (RequirementReview.status == "queued") & (RequirementReview.created_at < now - timedelta(minutes=30))))
        .values(status="failed", error="评审服务中断或排队超时，请重新评审", finished_at=now))


async def owned_row(db, owner, review_id, lock=False):
    query = select(RequirementReview).where(RequirementReview.id == review_id, RequirementReview.owner_key == owner)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "评审记录不存在")
    return row


@router.get("/capabilities")
async def capabilities(_owner: str = Depends(require_review)):
    try:
        config, _key = await asyncio.to_thread(model_configuration, requires_vision=True)
        model_name, ready, error = str(config["model"]), True, None
    except ReviewError as exc:
        model_name, ready, error = "", False, str(exc)
    return {"extensions": EXTENSIONS, "max_files": MAX_FILES, "max_file_bytes": MAX_FILE_BYTES,
            "max_total_bytes": MAX_TOTAL_BYTES, "max_text_characters": MAX_TEXT_CHARS,
            "model_ready": ready, "model_name": model_name, "error": error}


@router.get("")
async def list_reviews(page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=50),
                       owner: str = Depends(require_review), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner); await db.commit()
    total = await db.scalar(select(func.count()).select_from(RequirementReview).where(RequirementReview.owner_key == owner))
    rows = (await db.scalars(select(RequirementReview).where(RequirementReview.owner_key == owner).order_by(RequirementReview.id.desc())
                             .offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [summary(row) for row in rows], "total": total}


async def enqueue_review(db, owner, description, files, sources, title=None, images=None):
    await expire_stale(db, owner)
    row = RequirementReview(owner_key=owner, title=title or files[0]["name"], description=description, files=files,
                            sources=sources, images=images or [], status="queued", result={}, model_name="", cancel_requested=False,
                            created_at=shanghai_now(), heartbeat_at=shanghai_now())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    try:
        from app.workers.requirement_reviews import review_requirements_job
        from app.workers.celery_app import BUSINESS_AI_QUEUE, publish_task
        publish_task(review_requirements_job, [row.id], queue=BUSINESS_AI_QUEUE)
    except Exception:
        row.status, row.error, row.finished_at = "failed", "无法提交评审任务，请检查执行服务", shanghai_now()
        await db.commit()
        raise HTTPException(503, row.error) from None
    return {**summary(row), "result": {}}


@router.post("", status_code=202)
async def create_review(request: Request, description: str = Form(min_length=1, max_length=200), files: list[UploadFile] = File(...),
                        title: str = Form(default="", max_length=20), owner: str = Depends(require_review), db: AsyncSession = Depends(get_db)):
    description = description.strip()
    if not description:
        raise HTTPException(422, "请输入简短需求描述")
    if not 1 <= len(files) <= MAX_FILES:
        raise HTTPException(422, "请上传一个需求文档")
    try:
        await asyncio.to_thread(model_configuration, requires_vision=True)
    except ReviewError as exc:
        raise HTTPException(503, str(exc)) from None
    # Do not keep a platform DB transaction open while reading and parsing documents.
    await db.rollback()
    metadata, sources, images, total_bytes = [], [], [], 0
    try:
        async with _UPLOAD_LIMIT:
            for index, uploaded in enumerate(files, 1):
                content = await uploaded.read(MAX_FILE_BYTES + 1)
                total_bytes += len(content)
                if total_bytes > MAX_TOTAL_BYTES:
                    raise DocumentError("文件合计不能超过 30 MB")
                info, fragments = await asyncio.to_thread(extract_document, uploaded.filename or "未命名", content, f"f{index}")
                metadata.append(info); sources.extend(fragments)
                images.extend(await asyncio.to_thread(extract_images, uploaded.filename or "未命名", content))
                if sum(item["characters"] for item in metadata) + len(description) > MAX_TEXT_CHARS:
                    raise DocumentError("本次评审资料合计超过 6 万字，请拆分后评审")
    except DocumentError as exc:
        raise HTTPException(422, str(exc)) from None
    finally:
        for uploaded in files:
            await uploaded.close()
    if not images and not any(item.get("characters") for item in metadata):
        raise DocumentError("没有提取到文字或图片；请上传包含文字或可识别图片的文档")
    sources.insert(0, {"id": "description", "file_id": "description", "filename": "需求描述", "location": "用户输入", "text": description})
    return await enqueue_review(db, owner, description, metadata, sources, title=title.strip(), images=images)


@router.get("/{review_id}")
async def get_review(review_id: int, response: Response, owner: str = Depends(require_review), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner); await db.commit()
    row = await owned_row(db, owner, review_id)
    response.headers["Cache-Control"] = "no-store"
    return {**summary(row), "result": {key: value for key, value in (row.result or {}).items() if key not in {"summary", "strengths"}}}


@router.get("/{review_id}/sources")
async def get_sources(review_id: int, response: Response, owner: str = Depends(require_review), db: AsyncSession = Depends(get_db)):
    row = await owned_row(db, owner, review_id)
    response.headers["Cache-Control"] = "no-store"
    return {"items": row.sources}


@router.post("/{review_id}/cancel")
async def cancel_review(review_id: int, owner: str = Depends(require_review), db: AsyncSession = Depends(get_db)):
    row = await owned_row(db, owner, review_id, lock=True)
    if row.status in {"queued", "running"}:
        row.cancel_requested = True
        if row.status == "queued":
            row.status, row.finished_at = "cancelled", shanghai_now()
        await db.commit()
    return {**summary(row), "result": {key: value for key, value in (row.result or {}).items() if key not in {"summary", "strengths"}}}


@router.post("/{review_id}/retry", status_code=202)
async def retry_review(review_id: int, owner: str = Depends(require_review), db: AsyncSession = Depends(get_db)):
    row = await owned_row(db, owner, review_id)
    if row.status in {"queued", "running"}:
        raise HTTPException(409, "当前评审尚未结束")
    description, files, sources, title = row.description, copy.deepcopy(row.files), copy.deepcopy(row.sources), row.title
    images = copy.deepcopy(row.images or [])
    try:
        await asyncio.to_thread(model_configuration, requires_vision=True)
    except ReviewError as exc:
        raise HTTPException(503, str(exc)) from None
    return await enqueue_review(db, owner, description, files, sources, title=title, images=images)


@router.delete("/{review_id}", status_code=204)
async def delete_review(review_id: int, owner: str = Depends(require_review), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner)
    row = await owned_row(db, owner, review_id, lock=True)
    if row.status in {"queued", "running"}:
        raise HTTPException(409, "请先停止评审，再删除记录")
    await db.delete(row); await db.commit()
