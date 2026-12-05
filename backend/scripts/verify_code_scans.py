"""Exercise branch scan endpoints against a migrated local DB, rolling back fixture records."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.database import engine, get_db
from app.models import CodeScan
from app.routers import code_scans
from app.services.code_review import GitLabTarget
from app.services.platform_modules import normalize_modules


async def verify():
    assert normalize_modules(["/code-reviews"]) == ["/code-scans", "/code-reviews"]
    app = FastAPI()
    app.include_router(code_scans.router)
    user = "fixture:scan-api"
    app.dependency_overrides[code_scans.owner] = lambda: user
    base = "/api/code-scans/security"
    sha = "ab" * 20
    target = GitLabTarget("https://gitlab.example.test/instance", ["team/*"])
    async with engine.connect() as conn:
        transaction = await conn.begin()
        async with AsyncSession(bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint") as db:
            app.dependency_overrides[get_db] = lambda: db
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                draft = {"repository_url": target.base_url + "/team/app.git", "branch": "feature/scan"}
                assert (await client.post(base, json=draft | {"branch": "-bad"})).status_code == 422
                assert (await client.post(base, json=draft | {"repository_url": "file:///tmp/x"})).status_code == 422
                response = await client.post(base, json=draft)
                assert response.status_code == 201, response.text
                scan_id = response.json()["id"]
                path = f"{base}/{scan_id}"
                assert response.json()["repository_url"].endswith("/team/app")
                with patch.object(code_scans, "configuration", AsyncMock(return_value=(target, "fixture"))), \
                        patch.object(code_scans, "read_token", AsyncMock(return_value="fixture")), \
                        patch.object(code_scans, "branch_head", AsyncMock(return_value=sha)) as head, \
                        patch("app.workers.celery_app.publish_task") as publish:
                    start = await client.post(path + "/start")
                    assert start.status_code == 202 and start.json()["head_sha"] == sha, start.text
                    head.assert_awaited_once_with("projects/team%2Fapp/repository", target, "fixture", draft["branch"])
                    assert (await client.post(path + "/start")).status_code == 409
                    assert (await client.delete(path)).status_code == 409
                    assert (await client.get(f"/api/code-scans/performance/{scan_id}")).status_code == 404
                    user = "fixture:other-user"
                    assert (await client.get(path)).status_code == 404
                    user = "fixture:scan-api"
                    row = await db.get(CodeScan, scan_id)
                    row.status, row.result = "completed", {"total": 3}
                    await db.commit()
                    rerun = await client.post(path + "/start")
                    assert rerun.status_code == 202 and rerun.json()["id"] != scan_id
                    assert (await client.get(path)).json()["result"] == {"total": 3}
                    assert publish.call_count == 2
                    assert (await client.delete(path)).status_code == 204
                    assert (await client.get(path)).status_code == 404
        await transaction.rollback()
    print("Passed draft, target, pinned branch, ownership, module scope, duplicate start, rerun, history and deletion")


if __name__ == "__main__":
    asyncio.run(verify())
