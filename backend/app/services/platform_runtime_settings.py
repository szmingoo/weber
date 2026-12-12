from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SyncSessionLocal
from app.models import PlatformAppSetting
from app.services.model_providers import harness_models_config, normalized_model

logger = logging.getLogger(__name__)
MODEL_KEY = "model"
TEXT_MODEL_KEY = "text_model"
DINGTALK_KEY = "dingtalk"
FIGMA_KEY = "figma"


def _encryption_key() -> str:
    if not settings.auth_secret_key:
        raise RuntimeError("AUTH_SECRET_KEY is required to encrypt platform settings")
    return settings.auth_secret_key


def encrypt_secret(value: str) -> str:
    with SyncSessionLocal() as db:
        encrypted = db.scalar(
            select(func.encode(func.pgp_sym_encrypt(value, _encryption_key()), "base64"))
        )
    if not isinstance(encrypted, str) or not encrypted:
        raise RuntimeError("Database did not encrypt the platform secret")
    return encrypted.replace("\n", "")


def decrypt_secret(value: str) -> str:
    try:
        with SyncSessionLocal() as db:
            decrypted = db.scalar(
                select(func.pgp_sym_decrypt(func.decode(value, "base64"), _encryption_key()))
            )
        if not isinstance(decrypted, str):
            raise RuntimeError("Database returned an invalid platform secret")
        return decrypted
    except SQLAlchemyError as exc:
        raise RuntimeError("Stored platform secret cannot be decrypted; verify AUTH_SECRET_KEY") from exc


async def read_setting(db: AsyncSession, key: str) -> dict[str, Any]:
    row = await db.get(PlatformAppSetting, key)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


async def write_setting(db: AsyncSession, key: str, value: dict[str, Any]) -> None:
    row = await db.get(PlatformAppSetting, key)
    if row is None:
        db.add(PlatformAppSetting(key=key, value=value))
    else:
        row.value = value
    await db.flush()


def read_setting_sync(db: Session, key: str) -> dict[str, Any] | None:
    row = db.scalar(select(PlatformAppSetting).where(PlatformAppSetting.key == key))
    return dict(row.value) if row is not None and isinstance(row.value, dict) else None


async def read_ai_model(db: AsyncSession) -> dict[str, Any]:
    return await read_setting(db, TEXT_MODEL_KEY) or await read_setting(db, MODEL_KEY)


def read_ai_model_sync(db: Session, *, requires_vision: bool = False) -> dict[str, Any] | None:
    return (None if requires_vision else read_setting_sync(db, TEXT_MODEL_KEY)) or read_setting_sync(db, MODEL_KEY)


def get_model_config(*, requires_vision: bool = False) -> tuple[dict[str, Any] | None, str]:
    with SyncSessionLocal() as db:
        value = read_ai_model_sync(db, requires_vision=requires_vision)
    return decode_model(value)


def decode_model(value: dict | None) -> tuple[dict[str, Any] | None, str]:
    if not value:
        return None, ""
    config = dict(value)
    encrypted_key = config.pop("api_key_encrypted", None)
    api_key = decrypt_secret(encrypted_key) if isinstance(encrypted_key, str) and encrypted_key else ""
    return normalized_model(config), api_key


def _saved_harness_config():
    with SyncSessionLocal() as db:
        vision = read_setting_sync(db, MODEL_KEY)
        text = read_setting_sync(db, TEXT_MODEL_KEY)
    vision_config, vision_key = decode_model(vision)
    text_config, text_key = decode_model(text)
    return harness_models_config(vision_config, vision_key, text_config, text_key)


def get_dingtalk_config() -> tuple[dict[str, Any] | None, str]:
    with SyncSessionLocal() as db:
        value = read_setting_sync(db, DINGTALK_KEY)
    if value is None:
        return None, ""
    encrypted_webhook = value.pop("webhook_encrypted", None)
    webhook = decrypt_secret(encrypted_webhook) if isinstance(encrypted_webhook, str) and encrypted_webhook else ""
    return value, webhook


def public_figma_config(value: dict[str, Any] | None) -> dict[str, Any]:
    # A saved empty configuration explicitly disables an older environment token.
    figma_url = str((value or {}).get("figma_url") or "")
    if value is None or "access_token_encrypted" not in value:
        configured = bool(settings.figma_access_token.strip())
        return {"access_token_configured": configured, "source": "environment" if configured else "none", "figma_url": figma_url}
    return {"access_token_configured": bool(value.get("access_token_encrypted")), "source": "platform", "figma_url": figma_url}


def get_figma_access_token() -> str:
    with SyncSessionLocal() as db:
        value = read_setting_sync(db, FIGMA_KEY)
    if value is None or "access_token_encrypted" not in value:
        return settings.figma_access_token.strip()
    encrypted = value.get("access_token_encrypted")
    return decrypt_secret(encrypted) if isinstance(encrypted, str) and encrypted else ""


async def apply_saved_model_config(*, attempts: int = 12) -> bool:
    try:
        payload = await asyncio.to_thread(_saved_harness_config)
    except (RuntimeError, SQLAlchemyError):
        logger.exception("saved Harness model settings could not be loaded")
        return False
    if payload is None:
        return False
    from app.services.harness_workspace import HarnessWorkspaceError, apply_harness_model_config

    for attempt in range(attempts):
        try:
            await apply_harness_model_config(payload)
            logger.info("saved Harness model settings applied")
            return True
        except HarnessWorkspaceError:
            if attempt + 1 == attempts:
                logger.exception("unable to apply saved Harness model settings")
                return False
            await asyncio.sleep(5)
    return False
