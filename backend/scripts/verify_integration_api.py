"""Real local DB fixtures, mock queue/HTTP; validates CRUD and run ownership."""
import asyncio
import secrets
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException
from starlette.requests import Request
from sqlalchemy import delete

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.database import SessionLocal
from app.integration.runner import execute_run
from app.models import ApiInterface, ApiTestCase, IntegrationRun, IntegrationScenario
from app.routers.integration import router, require_integration
from app.services.api_test_case_files import ALL_REFERENCED_PATHS_SQL
from app.services.schedule_timing import shanghai_now


class IntegrationApiTests(unittest.TestCase):
    def test_module_permission_rejects_missing_login_and_hidden_module(self):
        async def check():
            request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
            db = AsyncMock()
            with patch("app.routers.integration.settings", SimpleNamespace(auth_enabled=True)):
                db.scalar.return_value = None
                with patch("app.routers.integration.current_user", return_value=None):
                    with self.assertRaises(HTTPException) as rejected:
                        await require_integration(request, db)
                    self.assertEqual(rejected.exception.status_code, 401)
                db.scalar.return_value = SimpleNamespace(role="user")
                db.get.return_value = SimpleNamespace(modules=["/apitest/interfaces"])
                with patch("app.routers.integration.current_user", return_value={"sub": "test"}):
                    with self.assertRaises(HTTPException) as rejected:
                        await require_integration(request, db)
                    self.assertEqual(rejected.exception.status_code, 403)
        asyncio.run(check())

    def test_crud_snapshot_optimistic_version_claim_once_cancellation_and_missing_sources(self):
        async def run():
            app = FastAPI()
            app.include_router(router)
            app.dependency_overrides[require_integration] = lambda: None
            prefix = "INTEGRATION-QA-" + secrets.token_hex(5)
            interface_id, case_id, scene_id = None, None, None
            try:
                now = shanghai_now()
                async with SessionLocal() as db:
                    interface = ApiInterface(name=prefix, method="GET", url="https://fixture.invalid", delete=False, config={}, created_at=now, updated_at=now)
                    db.add(interface); await db.flush(); interface_id = interface.id
                    case = ApiTestCase(interface_id=interface_id, name=prefix, delete=False, config={"method": "GET", "url": "https://fixture.invalid", "post_operations": [{"id": "extract", "type": "extract", "name": "id", "path": "$.id"}]}, assertions={}, created_at=now, updated_at=now)
                    db.add(case); await db.commit(); case_id = case.id
                with patch("app.workers.integration.run_integration_scenario.apply_async") as queued:
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
                        url = "/api/integration-tests"
                        payload = {"name": prefix, "steps": [{"id": "first", "case_id": case_id}, {"id": "second", "case_id": case_id}]}
                        created = await client.post(url + "/scenarios", json=payload)
                        self.assertEqual(created.status_code, 201, created.text)
                        scene = created.json(); scene_id = scene["id"]
                        self.assertEqual(len(scene["steps"]), 2)
                        self.assertEqual((await client.post(url + "/scenarios", json=payload)).status_code, 409)
                        saved = await client.put(f"{url}/scenarios/{scene_id}", json={**payload, "version": scene["version"]})
                        self.assertEqual(saved.status_code, 200, saved.text)
                        self.assertEqual((await client.put(f"{url}/scenarios/{scene_id}", json={**payload, "version": scene["version"]})).status_code, 409)
                        started = await client.post(f"{url}/scenarios/{scene_id}/runs")
                        self.assertEqual(started.status_code, 202, started.text)
                        run_id = started.json()["id"]
                        self.assertEqual(queued.call_count, 1)
                        self.assertEqual((await client.post(f"{url}/scenarios/{scene_id}/runs")).status_code, 409)
                        self.assertEqual((await client.delete(f"{url}/scenarios/{scene_id}")).status_code, 409)
                        async with SessionLocal() as db:
                            source = await db.get(ApiTestCase, case_id)
                            source.config = {"url": "https://changed.invalid"}
                            await db.commit()
                            snapshot = (await db.get(IntegrationRun, run_id)).snapshot
                            self.assertEqual(snapshot["steps"][0]["config"]["url"], "https://fixture.invalid")
                            await db.execute(ALL_REFERENCED_PATHS_SQL)  # Includes run snapshots in file GC roots.
                        sent = []
                        def execute(item, variables, _client, **_kwargs):
                            sent.append(item["config"]["url"])
                            return {"status": "passed", "variables": {"id": 42}}
                        with patch("app.integration.runner.execute_step", side_effect=execute):
                            await asyncio.to_thread(execute_run, run_id)
                            await asyncio.to_thread(execute_run, run_id)
                        self.assertEqual(sent, ["https://fixture.invalid"] * 2)
                        result = (await client.get(f"{url}/runs/{run_id}")).json()
                        self.assertEqual((result["status"], result["passed"]), ("passed", 2))
                        next_run = (await client.post(f"{url}/scenarios/{scene_id}/runs")).json()["id"]
                        stopped = await client.post(f"{url}/runs/{next_run}/cancel")
                        self.assertEqual(stopped.json()["status"], "cancelled")
                        with patch("app.integration.runner.execute_step", side_effect=AssertionError("must not replay")):
                            await asyncio.to_thread(execute_run, next_run)
                        async with SessionLocal() as db:
                            source = await db.get(ApiTestCase, case_id); source.delete = True; await db.commit()
                        self.assertTrue((await client.get(f"{url}/scenarios/{scene_id}")).json()["steps"][0]["missing"])
                        self.assertEqual((await client.post(f"{url}/scenarios/{scene_id}/runs")).status_code, 422)
                        # Removing missing steps remains possible, one at a time.
                        payload["steps"] = payload["steps"][:1]
                        removed = await client.put(f"{url}/scenarios/{scene_id}", json={**payload, "version": saved.json()["version"]})
                        self.assertEqual(removed.status_code, 200, removed.text)
                        self.assertEqual((await client.delete(f"{url}/scenarios/{scene_id}")).status_code, 204)
                        self.assertEqual((await client.get(f"{url}/scenarios/{scene_id}")).status_code, 404)
            finally:
                async with SessionLocal() as db:
                    await db.execute(delete(IntegrationRun).where(IntegrationRun.scenario_name == prefix))
                    if scene_id: await db.execute(delete(IntegrationScenario).where(IntegrationScenario.id == scene_id))
                    if case_id: await db.execute(delete(ApiTestCase).where(ApiTestCase.id == case_id))
                    if interface_id: await db.execute(delete(ApiInterface).where(ApiInterface.id == interface_id))
                    await db.commit()
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
