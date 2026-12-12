from __future__ import annotations

import asyncio
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import AnyHttpUrl, BaseModel, Field, SecretStr, field_validator
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import settings as app_settings
from app.database import get_db
from app.models import PlatformAppSetting, PlatformRoleModuleVisibility, PlatformUser
from app.services.harness_workspace import HarnessWorkspaceError, apply_harness_model_config
from app.services.model_connection import probe_model_connection
from app.services.platform_modules import MODULES, MODULE_KEYS, normalize_modules
from app.services.model_providers import harness_models_config, model_origin, normalized_model, public_model
from app.services.platform_runtime_settings import (
    DINGTALK_KEY,
    FIGMA_KEY,
    MODEL_KEY,
    TEXT_MODEL_KEY,
    decode_model,
    decrypt_secret,
    encrypt_secret,
    get_figma_access_token,
    public_figma_config,
    read_setting,
    write_setting,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])
_MODEL_UPDATE_LOCK = asyncio.Lock()

class RoleModulesIn(BaseModel):
    modules: list[str] = Field(max_length=len(MODULE_KEYS))


class ModelConfigIn(BaseModel):
    provider: Literal["local", "deepseek", "qwen", "custom"] | None = None
    base_url: AnyHttpUrl
    model: str = Field(min_length=1, max_length=128)
    api_key: SecretStr | None = None
    clear_api_key: bool = False
    context_window: int | None = Field(default=None, ge=4096, le=2097152)
    max_tokens: int | None = Field(default=None, ge=256, le=131072)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        parsed = urlsplit(str(value))
        if parsed.username or parsed.password:
            raise ValueError("模型 API 地址不能包含账号或密码")
        if parsed.query or parsed.fragment:
            raise ValueError("请输入不含查询参数和片段的 API 基础地址")
        return value

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("请输入模型名称")
        return value


class DingTalkConfigIn(BaseModel):
    public_base_url: AnyHttpUrl
    webhook: SecretStr | None = None
    clear_webhook: bool = False

    @field_validator("webhook")
    @classmethod
    def validate_webhook(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value().strip():
            return value
        parsed = urlsplit(value.get_secret_value().strip())
        if parsed.scheme != "https" or parsed.hostname != "oapi.dingtalk.com":
            raise ValueError("请输入钉钉自定义机器人的 HTTPS Webhook")
        return value

    @field_validator("public_base_url")
    @classmethod
    def validate_public_base_url(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        parsed = urlsplit(str(value))
        if parsed.username or parsed.password:
            raise ValueError("平台访问地址不能包含账号或密码")
        return value


class FigmaConfigIn(BaseModel):
    access_token: SecretStr | None = None
    clear_access_token: bool = False
    figma_url: str | None = Field(default=None, max_length=2048)


class FigmaConnectionIn(BaseModel):
    access_token: SecretStr | None = None
    figma_url: str = Field(min_length=1, max_length=2048)


def new_figma_token(value: SecretStr | None) -> str:
    token = value.get_secret_value().strip() if value is not None else ""
    # Validate after SecretStr parsing so validation responses never echo a token.
    if len(token) > 4096 or any(ord(char) <= 32 or ord(char) >= 127 for char in token):
        raise HTTPException(422, "Figma 令牌格式无效，请粘贴完整的访问令牌")
    return token


async def require_admin(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> PlatformUser:
    session = current_user(request)
    if session is None:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    account = await db.scalar(
        select(PlatformUser).where(PlatformUser.username == str(session["sub"]))
    )
    if account is None or account.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可管理模块设置")
    return account


@router.get("/module-visibility")
async def get_module_visibility(
    _: PlatformUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    settings = (await db.scalars(select(PlatformRoleModuleVisibility))).all()
    return {
        "available_modules": MODULES,
        "roles": {
            "user": next((normalize_modules(row.modules) for row in settings if row.role == "user"), []),
        },
    }


@router.get("/runtime")
async def get_runtime_settings(
    _: PlatformUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    model = await read_setting(db, MODEL_KEY)
    text_model = await read_setting(db, TEXT_MODEL_KEY)
    dingtalk = await read_setting(db, DINGTALK_KEY)
    webhook_secret = dingtalk.get("webhook_encrypted")
    figma = await db.get(PlatformAppSetting, FIGMA_KEY)
    return {
        "model": public_model(model),
        "text_model": public_model(text_model) if text_model else None,
        "dingtalk": {
            "public_base_url": dingtalk.get("public_base_url", app_settings.public_base_url),
            "webhook_configured": bool(webhook_secret),
        },
        "figma": public_figma_config(dict(figma.value) if figma is not None else None),
    }


@router.get("/runtime/figma")
async def get_figma_settings(response: Response, _: PlatformUser = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    row = await db.get(PlatformAppSetting, FIGMA_KEY)
    return {"figma": public_figma_config(dict(row.value) if row is not None else None)}


@router.put("/runtime/figma")
async def update_figma_settings(payload: FigmaConfigIn, response: Response, _: PlatformUser = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    token = new_figma_token(payload.access_token)
    if payload.clear_access_token and token:
        raise HTTPException(422, "清除配置时不能同时填写新令牌")
    row = await db.get(PlatformAppSetting, FIGMA_KEY)
    existing = dict(row.value) if row is not None else None
    value = dict(existing or {})
    if payload.figma_url is not None:
        figma_url = payload.figma_url.strip()
        if figma_url:
            from app.services.design_comparison import ComparisonError, parse_figma_url
            try:
                parse_figma_url(figma_url)
            except ComparisonError as exc:
                raise HTTPException(422, str(exc)) from None
        value["figma_url"] = figma_url
    if payload.clear_access_token:
        value["access_token_encrypted"] = None
    elif token:
        try:
            encrypted = await asyncio.to_thread(encrypt_secret, token)
        except (RuntimeError, SQLAlchemyError):
            raise HTTPException(503, "Figma 令牌无法加密保存，请检查平台密钥配置") from None
        value["access_token_encrypted"] = encrypted
    else:
        if not public_figma_config(existing)["access_token_configured"]:
            raise HTTPException(422, "请输入 Figma 访问令牌")
        if payload.figma_url is None:
            return {"figma": public_figma_config(existing)}
    await write_setting(db, FIGMA_KEY, value)
    await db.commit()
    return {"figma": public_figma_config(value)}


@router.post("/runtime/figma/test")
async def test_figma_settings(payload: FigmaConnectionIn, response: Response, _: PlatformUser = Depends(require_admin)):
    from app.services.design_comparison import ComparisonError, parse_figma_url, verify_figma_connection

    response.headers["Cache-Control"] = "no-store"
    try:
        target = parse_figma_url(payload.figma_url)
    except ComparisonError as exc:
        raise HTTPException(422, str(exc)) from None
    token = new_figma_token(payload.access_token)
    if not token:
        try:
            token = await asyncio.to_thread(get_figma_access_token)
        except (RuntimeError, SQLAlchemyError):
            raise HTTPException(503, "无法读取 Figma 配置，请重新保存访问令牌") from None
    if not token:
        raise HTTPException(422, "请先填写或保存 Figma 访问令牌")
    try:
        return await asyncio.to_thread(verify_figma_connection, target, token)
    except ComparisonError as exc:
        raise HTTPException(400, str(exc)) from None


@router.get("/runtime/secrets/{secret_name}")
async def get_runtime_secret(
    secret_name: Literal["model", "text_model", "dingtalk", "figma"],
    response: Response,
    _: PlatformUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    if secret_name in (MODEL_KEY, TEXT_MODEL_KEY):
        value = await read_setting(db, secret_name)
        encrypted = value.get("api_key_encrypted")
        secret = decrypt_secret(encrypted) if isinstance(encrypted, str) and encrypted else ""
    elif secret_name == "figma":
        try:
            secret = await asyncio.to_thread(get_figma_access_token)
        except (RuntimeError, SQLAlchemyError):
            raise HTTPException(503, "无法读取 Figma 访问令牌，请检查平台密钥配置") from None
    else:
        value = await read_setting(db, DINGTALK_KEY)
        encrypted = value.get("webhook_encrypted")
        if isinstance(encrypted, str) and encrypted:
            secret = decrypt_secret(encrypted)
        else:
            secret = ""
    if not secret:
        raise HTTPException(status_code=404, detail="该密钥尚未配置")
    return {"secret": secret}


async def resolve_model_config(existing: dict, payload: ModelConfigIn) -> tuple[dict, str | None]:
    existing_key = existing.get("api_key_encrypted")
    base_url = str(payload.base_url).rstrip("/")
    if base_url.endswith("/chat/completions"):
        base_url = base_url[:-len("/chat/completions")]
    changed_origin = bool(existing.get("base_url")) and model_origin(base_url) != model_origin(str(existing["base_url"]))
    new_key = payload.api_key.get_secret_value().strip() if payload.api_key is not None else ""
    if payload.clear_api_key or (changed_origin and not new_key):
        encrypted_key = None
        api_key = ""
    elif new_key:
        api_key = new_key
        encrypted_key = None
    else:
        encrypted_key = existing_key
        try:
            api_key = await asyncio.to_thread(decrypt_secret, existing_key) if isinstance(existing_key, str) and existing_key else None
        except RuntimeError:
            raise HTTPException(503, "无法读取已保存的 API Key，请重新填写") from None

    value = normalized_model({
        "provider": payload.provider,
        "base_url": base_url,
        "model": payload.model,
        "api_key_encrypted": encrypted_key,
        **({"context_window": payload.context_window} if payload.context_window is not None else {}),
        **({"max_tokens": payload.max_tokens} if payload.max_tokens is not None else {}),
    })
    if base_url == existing.get("base_url") and value["model"] == existing.get("model"):
        for field in ("context_window", "max_tokens"):
            if getattr(payload, field) is None and field in existing:
                value[field] = existing[field]
        if "supports_images" in existing:
            value["supports_images"] = existing["supports_images"]
    if value["provider"] in {"deepseek", "qwen"} and not api_key:
        raise HTTPException(422, "请输入当前模型服务的 API Key")
    if value["max_tokens"] >= value["context_window"]:
        raise HTTPException(422, "最大输出 Token 必须小于模型上下文长度")
    return value, api_key


@router.post("/runtime/{kind}/test")
async def test_model_settings(
    kind: Literal["model", "text_model"],
    payload: ModelConfigIn,
    response: Response,
    save: bool = False,
    _: PlatformUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    previous = await read_setting(db, kind)
    config, api_key = await resolve_model_config(previous, payload)
    await db.rollback()
    result = await probe_model_connection(config, api_key, vision=kind == MODEL_KEY)
    if not result["ok"] or not save:
        return result
    config["supports_images"] = kind == MODEL_KEY
    applied = await save_and_apply_model(db, kind, config, api_key, previous)
    message = "连接成功，配置已保存并应用" if applied else "连接成功且配置已保存，智能测试同步失败，请重试应用"
    return {**result, "message": message, "model": public_model(config), "applied": applied}


async def save_and_apply_model(
    db: AsyncSession, key: str, value: dict, api_key: str | None, previous: dict,
) -> bool:
    if api_key and not value.get("api_key_encrypted"):
        value["api_key_encrypted"] = await asyncio.to_thread(encrypt_secret, api_key)
    async with _MODEL_UPDATE_LOCK:
        # The test used this snapshot, including the saved credential. A stale test
        # must never overwrite settings changed while the model was responding.
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('platform-model-settings', 0))"))
        if await read_setting(db, key) != previous:
            await db.rollback()
            raise HTTPException(409, "模型配置已更新，请刷新后重新测试")
        if value != previous:
            await write_setting(db, key, value)
        await db.commit()
        other = await read_setting(db, TEXT_MODEL_KEY if key == MODEL_KEY else MODEL_KEY)
        await db.rollback()
        try:
            other_config, other_key = await asyncio.to_thread(decode_model, other)
            if key == MODEL_KEY:
                harness_config = harness_models_config(value, api_key, other_config, other_key)
            else:
                harness_config = harness_models_config(other_config, other_key, value, api_key)
            await apply_harness_model_config(harness_config)
        except (RuntimeError, HarnessWorkspaceError):
            return False
    return True


@router.put("/runtime/model")
async def update_model_settings(
    payload: ModelConfigIn,
    _: PlatformUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    return await update_model_without_probe(db, MODEL_KEY, payload)


@router.put("/runtime/text_model")
async def update_text_model_settings(
    payload: ModelConfigIn,
    _: PlatformUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    return await update_model_without_probe(db, TEXT_MODEL_KEY, payload)


async def update_model_without_probe(db: AsyncSession, kind: str, payload: ModelConfigIn):
    previous = await read_setting(db, kind)
    value, api_key = await resolve_model_config(previous, payload)
    await db.rollback()
    if not await save_and_apply_model(db, kind, value, api_key, previous):
        raise HTTPException(503, "模型配置已保存，但模型服务未能更新；请重试保存或检查 Harness 服务")
    return {"model": public_model(value)}


@router.put("/runtime/dingtalk")
async def update_dingtalk_settings(
    payload: DingTalkConfigIn,
    _: PlatformUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    existing = await read_setting(db, DINGTALK_KEY)
    if payload.clear_webhook:
        encrypted_webhook = None
    elif payload.webhook is not None and payload.webhook.get_secret_value().strip():
        encrypted_webhook = encrypt_secret(payload.webhook.get_secret_value().strip())
    else:
        encrypted_webhook = existing.get("webhook_encrypted")
    value = {
        "public_base_url": str(payload.public_base_url).rstrip("/"),
        "webhook_encrypted": encrypted_webhook,
    }
    await write_setting(db, DINGTALK_KEY, value)
    await db.commit()
    return {"dingtalk": {"public_base_url": value["public_base_url"], "webhook_configured": bool(encrypted_webhook)}}


@router.put("/module-visibility/{role}")
async def update_module_visibility(
    role: Literal["user"],
    payload: RoleModulesIn,
    _: PlatformUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, list[str]]:
    unknown = sorted(set(payload.modules) - MODULE_KEYS)
    if unknown:
        raise HTTPException(status_code=422, detail=f"未知模块: {', '.join(unknown)}")
    if len(set(payload.modules)) != len(payload.modules):
        raise HTTPException(status_code=422, detail="模块不能重复")

    modules = normalize_modules(payload.modules)
    setting = await db.get(PlatformRoleModuleVisibility, role)
    if setting is None:
        setting = PlatformRoleModuleVisibility(role=role, modules=modules)
        db.add(setting)
    else:
        setting.modules = modules
    await db.commit()
    return {"modules": setting.modules}
