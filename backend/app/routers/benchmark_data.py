"""Authenticated benchmark data upload, preview and management."""
import asyncio
import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import settings
from app.database import get_db
from app.models import BenchmarkData, PlatformRoleModuleVisibility, PlatformUser
from app.services import benchmark_data as storage
from app.services.platform_modules import has_module
from app.services.schedule_timing import shanghai_now

router = APIRouter(prefix="/api/benchmark-data", tags=["benchmark-data"])
logger = logging.getLogger(__name__)


async def require_benchmark(request: Request, db: AsyncSession = Depends(get_db)):
    return await require_benchmark_access(request, db, "/benchmark/data")


async def require_benchmark_access(request, db, module):
    if not settings.auth_enabled:
        return "local"
    session = current_user(request) or {}
    account = await db.scalar(select(PlatformUser).where(func.lower(PlatformUser.username) == str(session.get("sub", "")).lower()))
    if account is None or account.auth_version != session.get("ver", 0):
        raise HTTPException(401, "未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or not has_module(visibility.modules, module):
            raise HTTPException(403, "没有该基准测试模块的访问权限")
    return f"user:{account.id}"


def view(row):
    return {"id": row.id, "name": row.name, "filename": row.filename, "kind": row.kind,
            "content_type": row.content_type, "size": row.size, "width": row.width, "height": row.height,
            "created_at": row.created_at.isoformat()}


async def owned(db, owner, identifier, lock=False):
    statement = select(BenchmarkData).where(BenchmarkData.id == identifier, BenchmarkData.owner_key == owner)
    row = await db.scalar(statement.with_for_update() if lock else statement)
    if row is None:
        raise HTTPException(404, "基准数据不存在")
    return row


@router.get("")
async def list_data(response: Response, name: str = Query("", max_length=128), kind: Literal["json", "image"] | None = None,
                    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                    owner=Depends(require_benchmark), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    conditions = [BenchmarkData.owner_key == owner]
    if name.strip():
        escaped = name.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conditions.append(BenchmarkData.name.ilike("%" + escaped + "%", escape="\\"))
    if kind:
        conditions.append(BenchmarkData.kind == kind)
    total = await db.scalar(select(func.count()).select_from(BenchmarkData).where(*conditions))
    rows = (await db.scalars(select(BenchmarkData).where(*conditions).order_by(BenchmarkData.id.desc())
                            .offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [view(row) for row in rows], "total": total}


@router.post("", status_code=201)
async def create_data(name: str = Form(..., min_length=1, max_length=128), file: UploadFile = File(...),
                      owner=Depends(require_benchmark), db: AsyncSession = Depends(get_db)):
    name = name.strip()
    if not name:
        raise HTTPException(422, "请输入数据名称")
    try:
        filename = storage.filename_for(file.filename)
        content = await file.read(storage.MAX_BYTES + 1)
        info = await asyncio.to_thread(storage.validate_file, filename, content)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    finally:
        await file.close()
    key = uuid.uuid4().hex
    try:
        await asyncio.to_thread(storage.store_file, key, content)
        row = BenchmarkData(owner_key=owner, name=name, filename=filename, file_key=key, size=len(content), created_at=shanghai_now(), **info)
        db.add(row)
        await db.commit()
    except Exception as exc:
        await db.rollback()
        await asyncio.to_thread(storage.remove_file, key)
        if isinstance(exc, IntegrityError):
            raise HTTPException(409, "已存在同名基准数据，请更换数据名称") from None
        raise
    return view(row)


@router.get("/{identifier}")
async def detail(identifier: int, response: Response, owner=Depends(require_benchmark), db: AsyncSession = Depends(get_db)):
    row = await owned(db, owner, identifier)
    response.headers["Cache-Control"] = "no-store"
    result = view(row)
    if row.kind == "json":
        try:
            text = (await asyncio.to_thread(storage.file_path(row.file_key).read_bytes)).decode("utf-8-sig")
        except FileNotFoundError:
            raise HTTPException(410, "文件已不可用，请重新上传基准数据") from None
        result.update(preview_text=text[:100000], preview_truncated=len(text) > 100000)
    return result


@router.get("/{identifier}/file")
async def get_file(identifier: int, download: bool = True, owner=Depends(require_benchmark), db: AsyncSession = Depends(get_db)):
    row = await owned(db, owner, identifier)
    path = storage.file_path(row.file_key)
    if not path.is_file():
        raise HTTPException(410, "文件已不可用，请重新上传基准数据")
    return FileResponse(path, media_type=row.content_type, filename=row.filename,
                        content_disposition_type="attachment" if download else "inline",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.delete("/{identifier}", status_code=204)
async def delete_data(identifier: int, owner=Depends(require_benchmark), db: AsyncSession = Depends(get_db)):
    row = await owned(db, owner, identifier, lock=True)
    key = row.file_key
    await db.delete(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "该基准数据已被对比任务使用，请先修改或删除相关对比任务") from None
    try:
        await asyncio.to_thread(storage.remove_file, key)
    except OSError:
        logger.exception("Could not remove deleted benchmark file: %s", key)
    return Response(status_code=204)
