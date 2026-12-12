from __future__ import annotations

import asyncio
import re

import paramiko
import psycopg2
import pymysql
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import settings
from app.database import get_db
from app.models import PlatformRoleModuleVisibility, PlatformUser, ProjectDatabaseConnection
from app.services.database_connections import decrypt_profiles
from app.services.platform_modules import has_module
from app.services.platform_runtime_settings import get_model_config
from app.services.sql_generator import SchemaError, SqlGenerationResult, SqlModelError, generate_sql, read_database_schema

MODULE_PATH = "/sql-generator"
_SCHEMA_LIMIT = asyncio.Semaphore(4)


async def require_sql_generator(request: Request, db: AsyncSession = Depends(get_db)) -> None:
    if not settings.auth_enabled:
        return
    session = current_user(request)
    if session is None:
        raise HTTPException(401, "未登录或登录已过期")
    account = await db.scalar(select(PlatformUser).where(
        func.lower(PlatformUser.username) == str(session["sub"]).lower(),
        PlatformUser.auth_version == session["ver"],
    ))
    if account is None:
        raise HTTPException(401, "未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or not has_module(visibility.modules, MODULE_PATH):
            raise HTTPException(403, "没有 SQL 生成器的访问权限")


router = APIRouter(
    prefix="/api/sql-generator", tags=["sql-generator"], dependencies=[Depends(require_sql_generator)],
)


class SqlGenerationInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    connection_id: int = Field(gt=0)
    description: str = Field(min_length=1, max_length=3000)
    tables: str = Field(default="", max_length=600)


@router.get("/connections")
async def sql_generator_connections(db: AsyncSession = Depends(get_db)):
    rows = await db.execute(
        select(ProjectDatabaseConnection.id, ProjectDatabaseConnection.name, ProjectDatabaseConnection.database_type)
        .order_by(ProjectDatabaseConnection.name, ProjectDatabaseConnection.id)
    )
    return {"items": [dict(row) for row in rows.mappings()]}


@router.post("/generate", response_model=SqlGenerationResult)
async def sql_generator_generate(payload: SqlGenerationInput, db: AsyncSession = Depends(get_db)):
    row = await db.get(ProjectDatabaseConnection, payload.connection_id)
    if row is None:
        raise HTTPException(404, "数据库连接不存在，请重新选择")
    database_type = row.database_type
    try:
        profile = (await decrypt_profiles(db, row.profiles_encrypted))["default"]
    except (SQLAlchemyError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "无法读取数据库连接，请检查连接配置和服务端加密密钥") from None
    # Release the platform database transaction before calling external services.
    await db.rollback()
    try:
        config, api_key = await asyncio.to_thread(get_model_config)
    except (RuntimeError, SQLAlchemyError):
        raise HTTPException(503, "无法读取模型配置，请在基础设置中检查 AI 模型") from None
    if not config or not config.get("base_url") or not config.get("model"):
        raise HTTPException(503, "请先在「基础设置 → 模型配置」中配置 AI 模型")

    tables = list(dict.fromkeys(name for part in re.split(r"[,，]", payload.tables) if (name := part.strip())))
    try:
        async with _SCHEMA_LIMIT:
            schema = await asyncio.to_thread(read_database_schema, database_type, profile, tables)
        dialect = "MySQL" if database_type == "mysql" else "PostgreSQL"
        return await generate_sql(payload.description, dialect, schema, config, api_key)
    except SchemaError as exc:
        raise HTTPException(422, str(exc)) from None
    except SqlModelError as exc:
        raise HTTPException(502, str(exc)) from None
    except (OSError, ValueError, KeyError, psycopg2.Error, pymysql.MySQLError, paramiko.SSHException):
        raise HTTPException(502, "无法读取目标数据库的表结构，请检查连接和账号权限") from None
