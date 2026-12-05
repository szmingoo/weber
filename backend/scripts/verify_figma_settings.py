"""Figma settings acceptance checks: isolated schema, encrypted secrets, mocked Figma."""
import asyncio
from io import BytesIO
from pathlib import Path
import secrets
import sys
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.models import PlatformAppSetting, PlatformUser
from app.routers import design_comparison as comparisons
from app.routers import settings as api
from app.services import design_comparison as service
from app.services import platform_runtime_settings as runtime
from app.services.schedule_timing import shanghai_now

ROOT = "/api/settings/runtime/figma"
SECRET = "/api/settings/runtime/secrets/figma"
URL = "https://www.figma.com/design/TestFile/Test?node-id=12-34"
ORIGINAL_CLIENT = httpx.Client


class Remote:
    status = 200
    expected_token = ""
    requests = 0
    timeout = False

    def __init__(self):
        image = Image.new("RGB", (320, 240), "white")
        content = BytesIO()
        image.save(content, "PNG")
        self.image = content.getvalue()

    def handle(self, request):
        self.requests += 1
        assert request.method == "GET", "Connection checks must be read-only"
        if request.url.host == "api.figma.com":
            assert request.headers["X-Figma-Token"] == self.expected_token, "Request must use the current token"
            assert "Authorization" not in request.headers
            if self.timeout:
                raise httpx.ReadTimeout("fixture timeout", request=request)
            if self.status != 200:
                return httpx.Response(self.status)
            if request.url.path.endswith("/nodes"):
                assert request.url.params["ids"] == "12:34"
                return httpx.Response(200, json={"version": "12345", "nodes": {"12:34": {"document": {
                    "name": "验证画板", "type": "FRAME", "absoluteBoundingBox": {"x": 0, "y": 0, "width": 320, "height": 240},
                }}}})
            if request.url.path.startswith("/v1/images/"):
                return httpx.Response(200, json={"images": {"12:34": "https://test.s3.amazonaws.com/frame.png"}})
        if request.url.host == "test.s3.amazonaws.com":
            assert "X-Figma-Token" not in request.headers
            return httpx.Response(200, content=self.image)
        raise AssertionError(f"Unexpected external endpoint {request.url}")


async def main():
    schema = "verify_figma_" + secrets.token_hex(6)
    with sync_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    sync_bind = sync_engine.execution_options(schema_translate_map={None: schema})
    async_bind = engine.execution_options(schema_translate_map={None: schema})
    sessions = sessionmaker(sync_bind, expire_on_commit=False)
    async_sessions = async_sessionmaker(async_bind, expire_on_commit=False)
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(comparisons.router)

    async def db_override():
        async with async_sessions() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    remote = Remote()
    try:
        with sync_bind.begin() as conn:
            Base.metadata.create_all(conn, tables=[PlatformAppSetting.__table__, PlatformUser.__table__])
        with sessions() as db:
            db.add_all([PlatformUser(id=1, username="FigmaAdmin", phone="13800000001", password_hash="unused", role="admin", created_at=shanghai_now()),
                        PlatformUser(id=2, username="FigmaUser", phone="13800000002", password_hash="unused", role="user", created_at=shanghai_now())])
            db.commit()
        with patch.object(settings, "auth_secret_key", "figma-settings-test-secret"), \
             patch.object(settings, "figma_access_token", "env-figma-only-for-tests"), \
             patch.object(runtime, "SyncSessionLocal", sessions), \
             patch.object(comparisons, "comparison_model", return_value=({"model": "vision-fixture"}, "")), \
             patch.object(service.httpx, "Client", side_effect=lambda **kwargs: ORIGINAL_CLIENT(transport=httpx.MockTransport(remote.handle), **kwargs)):
            admin = {"Cookie": settings.auth_cookie_name + "=" + issue_session("FigmaAdmin")}
            ordinary = {"Cookie": settings.auth_cookie_name + "=" + issue_session("FigmaUser")}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                for headers, code in [({}, 401), (ordinary, 403)]:
                    assert (await client.get(ROOT, headers=headers)).status_code == code
                    assert (await client.get(SECRET, headers=headers)).status_code == code
                    assert (await client.put(ROOT, headers=headers, json={"access_token": "no-permission"})).status_code == code
                    assert (await client.post(ROOT + "/test", headers=headers, json={"figma_url": URL})).status_code == code
                assert remote.requests == 0
                print("PASS administrator-only configuration and connection checks")

                response = await client.get(ROOT, headers=admin)
                assert response.json()["figma"] == {"access_token_configured": True, "source": "environment", "figma_url": ""}
                assert response.headers["cache-control"] == "no-store" and "env-figma-only-for-tests" not in response.text
                response = await client.get(SECRET, headers=admin)
                assert response.json() == {"secret": "env-figma-only-for-tests"}
                assert response.headers["cache-control"] == "no-store" and response.headers["pragma"] == "no-cache"
                assert (await client.put(ROOT, headers=admin, json={})).json()["figma"]["source"] == "environment"
                with sessions() as db:
                    assert db.get(PlatformAppSetting, "figma") is None
                response = await client.put(ROOT, headers=admin, json={"figma_url": "  " + URL + "  "})
                assert response.status_code == 200 and response.json()["figma"] == {"access_token_configured": True, "source": "environment", "figma_url": URL}
                assert runtime.get_figma_access_token() == "env-figma-only-for-tests"
                with sessions() as db:
                    assert "access_token_encrypted" not in db.get(PlatformAppSetting, "figma").value

                token = "figma-saved-only-for-tests"
                response = await client.put(ROOT, headers=admin, json={"access_token": "  " + token + "  "})
                assert response.status_code == 200, response.text
                assert response.json()["figma"] == {"access_token_configured": True, "source": "platform", "figma_url": URL}
                assert token not in response.text
                with sessions() as db:
                    stored = db.get(PlatformAppSetting, "figma").value
                    encrypted = stored["access_token_encrypted"]
                    assert encrypted != token and token not in str(stored)
                    assert runtime.decrypt_secret(encrypted) == token
                assert runtime.get_figma_access_token() == token
                response = await client.get(SECRET, headers=admin)
                assert response.json() == {"secret": token}
                assert response.headers["cache-control"] == "no-store" and response.headers["pragma"] == "no-cache"
                with patch.object(api, "get_figma_access_token", side_effect=RuntimeError("fixture secret read failure")):
                    response = await client.get(SECRET, headers=admin)
                    assert response.status_code == 503 and token not in response.text
                print("PASS administrator-only plaintext viewing, no-cache headers and safe read failure")
                response = await client.get("/api/settings/runtime", headers=admin)
                assert response.json()["figma"]["access_token_configured"] and token not in response.text
                assert (await client.put(ROOT, headers=admin, json={})).status_code == 200
                assert runtime.get_figma_access_token() == token
                response = await client.get(ROOT, headers=admin)
                assert response.json()["figma"]["figma_url"] == URL
                assert (await client.put(ROOT, headers=admin, json={"figma_url": ""})).json()["figma"]["figma_url"] == ""
                assert runtime.get_figma_access_token() == token
                assert (await client.put(ROOT, headers=admin, json={"figma_url": URL})).json()["figma"]["figma_url"] == URL
                with sessions() as db:
                    assert db.get(PlatformAppSetting, "figma").value["access_token_encrypted"] == encrypted
                print("PASS persisted frame link, URL-only edits and environment token preservation")
                print("PASS encrypted persistence, no token disclosure, empty-value preservation and environment compatibility")

                remote.expected_token = token
                response = await client.post(ROOT + "/test", headers=admin, json={"figma_url": URL})
                assert response.status_code == 200 and response.json()["frame_name"] == "验证画板", response.text
                assert token not in response.text and response.headers["cache-control"] == "no-store"
                assert (await client.get("/api/design-comparisons/capabilities", headers=admin)).json()["ready"]
                content, design = await asyncio.to_thread(service.fetch_figma_design, service.parse_figma_url(URL))
                assert content and design["name"] == "验证画板"
                remote.expected_token = "candidate-only-for-tests"
                response = await client.post(ROOT + "/test", headers=admin, json={"figma_url": URL, "access_token": remote.expected_token})
                assert response.status_code == 200 and remote.expected_token not in response.text
                assert runtime.get_figma_access_token() == token, "Testing a new token must not save it"
                token = "rotated-figma-only-for-tests"
                assert (await client.put(ROOT, headers=admin, json={"access_token": token})).status_code == 200
                remote.expected_token = token
                assert runtime.get_figma_access_token() == token, "Workers must read the new saved token without restart"
                assert (await client.get(SECRET, headers=admin)).json() == {"secret": token}
                assert (await client.get(ROOT, headers=admin)).json()["figma"]["figma_url"] == URL, "Token rotation must preserve the frame link"
                assert (await client.post(ROOT + "/test", headers=admin, json={"figma_url": URL})).status_code == 200
                print("PASS saved/candidate token verification, read-only frame access and immediate comparison/worker use")

                for status in [401, 403, 404, 429, 500]:
                    remote.status = status
                    response = await client.post(ROOT + "/test", headers=admin, json={"figma_url": URL})
                    assert response.status_code == 400 and token not in response.text
                remote.status, remote.timeout = 200, True
                response = await client.post(ROOT + "/test", headers=admin, json={"figma_url": URL})
                assert response.status_code == 400 and "超时" in response.text and token not in response.text
                remote.timeout = False
                count = remote.requests
                response = await client.post(ROOT + "/test", headers=admin, json={"figma_url": "https://evil.test/", "access_token": token})
                assert response.status_code == 422 and token not in response.text and remote.requests == count
                response = await client.put(ROOT, headers=admin, json={"figma_url": "https://evil.test/", "access_token": "unsaved-only-for-tests"})
                assert response.status_code == 422 and "unsaved-only-for-tests" not in response.text
                assert runtime.get_figma_access_token() == token
                assert (await client.get(ROOT, headers=admin)).json()["figma"]["figma_url"] == URL
                bad = "invalid-token\nonly-for-tests"
                response = await client.put(ROOT, headers=admin, json={"access_token": bad})
                assert response.status_code == 422 and "invalid-token" not in response.text
                with patch.object(api, "encrypt_secret", side_effect=RuntimeError("fixture encryption failure")):
                    response = await client.put(ROOT, headers=admin, json={"access_token": "unsaved-only-for-tests"})
                    assert response.status_code == 503 and "unsaved-only-for-tests" not in response.text
                assert runtime.get_figma_access_token() == token
                print("PASS permission/rate-limit/network errors, safe validation, SSRF rejection and failed-save preservation")

                response = await client.put(ROOT, headers=admin, json={"clear_access_token": True})
                assert response.status_code == 200 and not response.json()["figma"]["access_token_configured"]
                assert response.json()["figma"]["figma_url"] == URL, "Clearing the token must preserve the frame link"
                assert runtime.get_figma_access_token() == "", "Clear must not silently re-enable the environment token"
                assert (await client.get(SECRET, headers=admin)).status_code == 404
                assert not (await client.get("/api/design-comparisons/capabilities", headers=admin)).json()["ready"]
                assert (await client.post(ROOT + "/test", headers=admin, json={"figma_url": URL})).status_code == 422
                assert (await client.put(ROOT, headers=admin, json={})).status_code == 422
                with sessions() as db:
                    db.execute(delete(PlatformAppSetting).where(PlatformAppSetting.key == "figma"))
                    db.commit()
                assert runtime.get_figma_access_token() == "env-figma-only-for-tests"
                with patch.object(settings, "figma_access_token", ""):
                    response = await client.get(ROOT, headers=admin)
                    assert response.json()["figma"] == {"access_token_configured": False, "source": "none", "figma_url": ""}
                print("PASS clear semantics, comparison readiness and legacy environment fallback")
    finally:
        app.dependency_overrides.clear()
        with sync_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    print("All Figma settings checks passed; platform configuration unchanged")


if __name__ == "__main__":
    asyncio.run(main())
