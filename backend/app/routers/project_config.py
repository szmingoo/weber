from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import settings
from app.database import get_db
from app.models import ApiInterface, ApiTestCase, PlatformRoleModuleVisibility, PlatformUser, ProjectDatabaseConnection
from app.project_config.schemas import DatabaseConnectionIn, DatabaseConnectionTestIn
from app.services.database_connections import decrypt_profiles, encrypt_profiles, merge_profile, probe_database, public_profile
from app.services.schedule_timing import shanghai_now


async def require_project_config(request: Request, db: AsyncSession = Depends(get_db)) -> None:
    if not settings.auth_enabled:
        return
    session = current_user(request)
    if session is None:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    account = await db.scalar(select(PlatformUser).where(func.lower(PlatformUser.username) == str(session["sub"]).lower()))
    if account is None:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or "/project-config" not in visibility.modules:
            raise HTTPException(status_code=403, detail="没有项目配置模块的访问权限")


router = APIRouter(prefix="/api/project-config/database-connections", tags=["project-config"], dependencies=[Depends(require_project_config)])
_TEST_LIMIT = asyncio.Semaphore(4)


def summary(row: ProjectDatabaseConnection) -> dict:
    return {"id": row.id, "name": row.name, "description": row.description, "database_type": row.database_type,
            "version": row.version, "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat()}


async def _row(db: AsyncSession, connection_id: int, *, lock: bool = False) -> ProjectDatabaseConnection:
    query = select(ProjectDatabaseConnection).where(ProjectDatabaseConnection.id == connection_id)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(status_code=404, detail="数据库连接不存在")
    return row


async def _profiles(db: AsyncSession, row: ProjectDatabaseConnection) -> dict:
    try:
        return await decrypt_profiles(db, row.profiles_encrypted)
    except (ValueError, SQLAlchemyError):
        raise HTTPException(status_code=503, detail="无法解密连接配置，请检查服务端加密密钥") from None


@router.get("")
async def list_connections(q: str = Query(default="", max_length=128), page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100), db: AsyncSession = Depends(get_db)):
    condition = ProjectDatabaseConnection.name.ilike("%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", escape="\\")
    total = await db.scalar(select(func.count()).select_from(ProjectDatabaseConnection).where(condition))
    rows = (await db.scalars(select(ProjectDatabaseConnection).where(condition).order_by(ProjectDatabaseConnection.updated_at.desc(), ProjectDatabaseConnection.id.desc()).offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [summary(row) for row in rows], "total": total, "page": page, "page_size": page_size}


@router.post("/test")
async def test_connection(payload: DatabaseConnectionTestIn, db: AsyncSession = Depends(get_db)):
    previous = {}
    if payload.connection_id is not None:
        row = await _row(db, payload.connection_id)
        profiles = await _profiles(db, row)
        previous = profiles["default"] if payload.profile.inherit_secrets_from_default else profiles.get(payload.environment, profiles["default"])
    try:
        profile = merge_profile(payload.profile, previous)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    # Release the database transaction before any remote network I/O.
    await db.rollback()
    async with _TEST_LIMIT:
        return await asyncio.to_thread(probe_database, payload.database_type, profile)


@router.get("/{connection_id}")
async def get_connection(connection_id: int, response: Response, db: AsyncSession = Depends(get_db)):
    row = await _row(db, connection_id)
    profiles = await _profiles(db, row)
    response.headers["Cache-Control"] = "no-store"
    return {**summary(row), "profiles": {key: public_profile(value) for key, value in profiles.items()}}


async def _save(db: AsyncSession, payload: DatabaseConnectionIn, row: ProjectDatabaseConnection | None = None):
    previous = await _profiles(db, row) if row else {}
    try:
        default = merge_profile(payload.profiles["default"], previous.get("default", {}))
        profiles = {"default": default}
        for key, value in payload.profiles.items():
            if key != "default":
                profiles[key] = merge_profile(value, default if value.inherit_secrets_from_default else previous.get(key, previous.get("default", {})))
        encrypted = await encrypt_profiles(db, profiles)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except SQLAlchemyError:
        await db.rollback()
        raise HTTPException(status_code=503, detail="无法加密保存连接配置，请检查服务端数据库和加密密钥") from None
    now = shanghai_now()
    if row is None:
        row = ProjectDatabaseConnection(created_at=now, version=1)
        db.add(row)
    else:
        row.version += 1
    row.name = payload.name
    row.description = payload.description
    row.database_type = payload.database_type
    row.profiles_encrypted = encrypted
    row.updated_at = now
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="连接名称已存在，请使用其他名称") from None
    await db.refresh(row)
    return {**summary(row), "profiles": {key: public_profile(value) for key, value in profiles.items()}}


@router.post("", status_code=201)
async def create_connection(payload: DatabaseConnectionIn, db: AsyncSession = Depends(get_db)):
    return await _save(db, payload)


@router.put("/{connection_id}")
async def update_connection(connection_id: int, payload: DatabaseConnectionIn, db: AsyncSession = Depends(get_db)):
    row = await _row(db, connection_id, lock=True)
    if payload.version is None or row.version != payload.version:
        raise HTTPException(status_code=409, detail="连接配置已更新，请关闭后重新打开再编辑")
    return await _save(db, payload, row)


@router.delete("/{connection_id}", status_code=204)
async def delete_connection(connection_id: int, db: AsyncSession = Depends(get_db)):
    row = await _row(db, connection_id)
    referenced = await db.scalar(select(ApiTestCase.id).join(ApiInterface).where(
        ApiTestCase.delete.is_(False), ApiInterface.delete.is_(False),
        or_(
            ApiTestCase.config["pre_operations"].contains([{"type": "database", "connection_id": connection_id}]),
            ApiTestCase.config["post_operations"].contains([{"type": "database", "connection_id": connection_id}]),
            ApiTestCase.config["post_operations"].contains([{"source": "database", "connection_id": connection_id}]),
        ),
    ).limit(1))
    if referenced is not None:
        raise HTTPException(status_code=409, detail="该连接已被接口用例引用，请先修改相关用例")
    await db.delete(row)
    await db.commit()
