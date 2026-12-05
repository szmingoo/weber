import asyncio
from urllib.parse import urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Request
import httpx

from app.auth import current_user
from app.config import settings
from app.services.harness_workspace import HarnessWorkspaceError, open_user_workspace_session
from app.services.platform_runtime_settings import apply_saved_model_config

router = APIRouter(prefix="/api/harness", tags=["harness"])
model_config_lock = asyncio.Lock()


def _with_owner(url: str, username: str, session_id: str) -> str:
    parts = urlsplit(url)
    fragment = urlencode({"autotestUser": username, "autotestSession": session_id})
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, fragment))


async def harness_launch() -> dict:
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            response = await client.get(settings.harness_launch_url)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="智能测试基座还没就绪") from exc
    if response.status_code != 200:
        raise HTTPException(status_code=503, detail="智能测试基座还没就绪")
    return response.json()


@router.get("/session")
async def harness_session(request: Request) -> dict[str, str]:
    launch = await harness_launch()
    if launch.get("model_config_pending"):
        async with model_config_lock:
            launch = await harness_launch()
            if launch.get("model_config_pending"):
                if not await apply_saved_model_config(attempts=1):
                    raise HTTPException(status_code=503, detail="智能测试模型配置还没就绪")
                launch = await harness_launch()
    url = launch.get("url")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=503, detail="智能测试基座还没就绪")
    user = current_user(request)
    username = str(user["sub"]).strip() if user is not None else ""
    if username:
        try:
            session_id = await open_user_workspace_session(username)
        except HarnessWorkspaceError:
            raise HTTPException(status_code=503, detail="工作区还没就绪") from None
        url = _with_owner(url, username, session_id)
    return {"url": url}
