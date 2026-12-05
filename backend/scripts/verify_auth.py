"""Loopback ASGI check for database-backed platform login."""
from __future__ import annotations

import asyncio
import secrets
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import delete, func

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.database import SyncSessionLocal
from app.main import app
from app.models import PlatformUser


def _account() -> dict[str, str]:
    username = "Verify" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(6))
    phone = "139" + f"{secrets.randbelow(100_000_000):08d}"
    return {"username": username, "phone": phone, "password": "verify-pass"}


async def main() -> None:
    assert settings.auth_enabled, "AUTH_SECRET_KEY must be configured for this check"
    account = _account()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/auth/config")
            assert response.status_code == 200 and response.json() == {"enabled": True}, response.text
            response = await client.get("/api/dashboard/stats")
            assert response.status_code == 401, response.text
            with patch("app.routers.auth.ensure_user_workspace", new_callable=AsyncMock) as workspace:
                response = await client.post("/api/auth/register", json=account)
                workspace.assert_awaited_once_with(account["username"])
            assert response.status_code == 201, response.text
            response = await client.get("/api/dashboard/stats")
            assert response.status_code == 200, response.text
            response = await client.post("/api/auth/logout")
            assert response.status_code == 204, response.text
            response = await client.get("/api/dashboard/stats")
            assert response.status_code == 401, response.text
            expected_user = None
            for identifier in [account["username"], "  " + account["username"].upper() + "  ", account["phone"], "  " + account["phone"] + "  "]:
                response = await client.post("/api/auth/login", json={"username": identifier, "password": account["password"]})
                assert response.status_code == 200, response.text
                assert response.json()["username"] == account["username"], response.text
                if expected_user is None:
                    expected_user = response.json()
                assert response.json() == expected_user, response.text
                cookie = response.headers.get("set-cookie", "").lower()
                assert "httponly" in cookie and "samesite=lax" in cookie, cookie
                me = await client.get("/api/auth/me")
                assert me.status_code == 200 and me.json() == expected_user, me.text
                protected = await client.get("/api/dashboard/stats")
                assert protected.status_code == 200, protected.text
                assert (await client.post("/api/auth/logout")).status_code == 204
                assert (await client.get("/api/auth/me")).status_code == 401
            for identifier, password in [
                (account["username"], "wrong-password"), (account["phone"], "wrong-password"),
                ("missinguser", account["password"]), ("10000000000", account["password"]),
                ("   ", account["password"]),
            ]:
                response = await client.post("/api/auth/login", json={"username": identifier, "password": password})
                assert response.status_code == 401, response.text
                assert response.json()["detail"] == "手机号、账号或密码错误", response.text
                assert "set-cookie" not in response.headers
                assert (await client.get("/api/dashboard/stats")).status_code == 401
    finally:
        with SyncSessionLocal() as db:
            db.execute(delete(PlatformUser).where(func.lower(PlatformUser.username) == account["username"].lower()))
            db.commit()
    print("PASS username/mobile login, case-insensitive accounts, canonical sessions, invalid credentials, protected API and logout")


if __name__ == "__main__":
    asyncio.run(main())
