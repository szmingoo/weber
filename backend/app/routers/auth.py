from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import (
    PHONE_PATTERN,
    USERNAME_PATTERN,
    auth_configured,
    current_user,
    hash_password,
    issue_session,
    verify_password,
)
from app.config import settings
from app.database import get_db
from app.models import PlatformRoleModuleVisibility, PlatformUser
from app.services.harness_workspace import HarnessWorkspaceError, ensure_user_workspace
from app.services.platform_defaults import DEFAULT_MODULES
from app.services.platform_modules import normalize_modules

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger(__name__)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=512)


class RegisterIn(BaseModel):
    phone: str = Field(min_length=11, max_length=11)
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=64)


class ResetPasswordIn(BaseModel):
    phone: str = Field(min_length=11, max_length=11)
    new_password: str = Field(min_length=6, max_length=64)

    @field_validator("phone", mode="before")
    @classmethod
    def validate_phone(cls, value):
        if not isinstance(value, str) or PHONE_PATTERN.fullmatch(value.strip()) is None:
            raise ValueError("请输入有效的手机号码")
        return value.strip()


class UserOut(BaseModel):
    username: str
    role: str
    modules: list[str]


def _require_auth_ready() -> None:
    if not auth_configured():
        raise HTTPException(status_code=503, detail="平台登录尚未配置，请设置 AUTH_SECRET_KEY")


_USERNAME_TAKEN = "该登录账号已存在"
_PHONE_TAKEN = "该手机号已注册"
_EITHER_TAKEN = "手机号或登录账号已存在"


def _conflict_detail(*, phone_taken: bool, username_taken: bool) -> dict[str, str]:
    detail: dict[str, str] = {}
    if username_taken:
        detail["username"] = _USERNAME_TAKEN
    if phone_taken:
        detail["phone"] = _PHONE_TAKEN
    return detail


def _integrity_conflict(exc: IntegrityError) -> dict[str, str]:
    orig = exc.orig
    name = str(getattr(orig, "constraint_name", "") or "")
    if not name and orig is not None:
        raw = str(orig)
        for known in (
            "ix_platform_users_phone",
            "uq_platform_users_username_lower",
            "ix_platform_users_username",
        ):
            if known in raw:
                name = known
                break
    lowered = name.lower()
    if not lowered:
        return {}
    return _conflict_detail(phone_taken="phone" in lowered, username_taken="username" in lowered)


def _start_session(response: Response, account: PlatformUser) -> None:
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=issue_session(account.username, account.auth_version),
        max_age=settings.auth_session_ttl_seconds,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        path="/",
    )


async def _user_out(db: AsyncSession, account: PlatformUser) -> UserOut:
    if account.role == "admin":
        return UserOut(username=account.username, role=account.role, modules=DEFAULT_MODULES)
    visibility = await db.get(PlatformRoleModuleVisibility, account.role)
    return UserOut(
        username=account.username,
        role=account.role,
        modules=normalize_modules(visibility.modules) if visibility else [],
    )


@router.get("/config")
async def auth_config() -> dict[str, bool]:
    return {"enabled": auth_configured()}


@router.post("/login", response_model=UserOut)
async def login(payload: LoginIn, response: Response, db: AsyncSession = Depends(get_db)) -> UserOut:
    _require_auth_ready()
    identifier = payload.username.strip()
    # Registered accounts are alphabetic; mobile numbers have their own unique column.
    lookup = (PlatformUser.phone == identifier) if PHONE_PATTERN.fullmatch(identifier) else (
        func.lower(PlatformUser.username) == identifier.lower()
    )
    account = await db.scalar(
        select(PlatformUser).where(lookup)
    )
    if account is None or not verify_password(payload.password, account.password_hash):
        raise HTTPException(status_code=401, detail="手机号、账号或密码错误")
    _start_session(response, account)
    return await _user_out(db, account)


@router.post("/register", response_model=UserOut, status_code=201)
async def register(payload: RegisterIn, response: Response, db: AsyncSession = Depends(get_db)) -> UserOut:
    _require_auth_ready()
    phone = payload.phone.strip()
    username = payload.username.strip()
    if PHONE_PATTERN.fullmatch(phone) is None:
        raise HTTPException(status_code=422, detail="请输入有效的手机号码")
    if USERNAME_PATTERN.fullmatch(username) is None:
        raise HTTPException(status_code=422, detail="登录账号只限英文字母，长度为 3-32 位")
    existing = (
        await db.scalars(
            select(PlatformUser).where(
                or_(PlatformUser.phone == phone, func.lower(PlatformUser.username) == username.lower())
            )
        )
    ).all()
    phone_taken = any(row.phone == phone for row in existing)
    username_taken = any(row.username.lower() == username.lower() for row in existing)
    detail = _conflict_detail(phone_taken=phone_taken, username_taken=username_taken)
    if detail:
        raise HTTPException(status_code=409, detail=detail)
    account = PlatformUser(
        phone=phone,
        username=username,
        password_hash=hash_password(payload.password),
        created_at=datetime.now(),
    )
    db.add(account)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        conflict = _integrity_conflict(exc)
        if conflict:
            raise HTTPException(status_code=409, detail=conflict) from None
        raise HTTPException(status_code=409, detail=_EITHER_TAKEN) from None
    try:
        await ensure_user_workspace(account.username)
    except HarnessWorkspaceError:
        await db.rollback()
        logger.exception("failed to create harness workspace for %s", account.username)
        raise HTTPException(status_code=503, detail="工作区创建失败，请稍后重试") from None
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        conflict = _integrity_conflict(exc)
        if conflict:
            raise HTTPException(status_code=409, detail=conflict) from None
        raise HTTPException(status_code=409, detail=_EITHER_TAKEN) from None
    _start_session(response, account)
    return await _user_out(db, account)


@router.post("/logout", status_code=204, response_model=None)
async def logout(response: Response) -> None:
    response.delete_cookie(settings.auth_cookie_name, path="/")


@router.post("/reset-password", status_code=204, response_model=None)
async def reset_password(payload: ResetPasswordIn, db: AsyncSession = Depends(get_db)) -> None:
    """Phone-only recovery, intentionally without ownership verification per product requirements."""
    _require_auth_ready()
    account = await db.scalar(select(PlatformUser).where(PlatformUser.phone == payload.phone).with_for_update())
    if account is None:
        raise HTTPException(status_code=404, detail="该手机号尚未注册")
    account.password_hash = hash_password(payload.new_password)
    account.auth_version += 1
    await db.commit()


@router.get("/me", response_model=UserOut)
async def me(request: Request, db: AsyncSession = Depends(get_db)) -> UserOut:
    user = current_user(request)
    account = None
    if user is not None:
        account = await db.scalar(
            select(PlatformUser).where(
                func.lower(PlatformUser.username) == str(user["sub"]).lower(),
                PlatformUser.auth_version == user["ver"],
            )
        )
    if account is None:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    return await _user_out(db, account)
