"""Create the registrant's workspace on the local Harness."""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class HarnessWorkspaceError(Exception):
    """Harness did not accept the workspace creation request."""


async def _post_harness(url: str, username: str) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            return await client.post(url, json={"username": username})
    except httpx.HTTPError as exc:
        logger.warning("harness workspace request failed: %s", exc)
        raise HarnessWorkspaceError from exc


def _require_ok(response: httpx.Response, action: str) -> dict[str, object]:
    if response.status_code != 200:
        logger.warning(
            "harness %s returned %s: %s",
            action,
            response.status_code,
            response.text[:500],
        )
        raise HarnessWorkspaceError
    try:
        payload = response.json()
    except ValueError as exc:
        logger.warning("harness %s returned a non-json body", action)
        raise HarnessWorkspaceError from exc
    if not isinstance(payload, dict):
        raise HarnessWorkspaceError
    return payload


async def ensure_user_workspace(username: str) -> None:
    """Create or reuse a Harness workspace titled with the login username."""
    response = await _post_harness(settings.harness_workspace_url, username)
    _require_ok(response, "workspace create")


async def open_user_workspace_session(username: str) -> str:
    """Create a new session in the user's Harness workspace."""
    response = await _post_harness(settings.harness_workspace_session_url, username)
    payload = _require_ok(response, "workspace session")
    session_id = payload.get("sessionId")
    if not isinstance(session_id, str) or not session_id.startswith("session-"):
        logger.warning("harness workspace session response missing sessionId: %s", payload)
        raise HarnessWorkspaceError
    return session_id


async def apply_harness_model_config(config: dict[str, Any]) -> None:
    """Apply runtime model settings to Harness without logging credentials."""
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            response = await client.post(
                f"{settings.harness_control_root}/model-config",
                json=config,
            )
    except httpx.HTTPError as exc:
        logger.warning("harness model config request failed: %s", type(exc).__name__)
        raise HarnessWorkspaceError from exc
    if response.status_code != 200:
        logger.warning("harness model config returned HTTP %s", response.status_code)
        raise HarnessWorkspaceError
    try:
        payload = response.json()
    except ValueError as exc:
        raise HarnessWorkspaceError from exc
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise HarnessWorkspaceError
