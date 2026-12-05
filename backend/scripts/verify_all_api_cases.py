"""Isolated regression checks: SQLite + fake Redis/HTTP/Celery; no business traffic."""
from __future__ import annotations

import json
import asyncio
import sys
import unittest
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from fastapi import FastAPI
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models import ApiCaseRun, ApiInterface, ApiTestCase
from app.services import api_case_jobs as jobs
from app.services import api_case_runner as runner
from app.routers.apitest import router


class MemoryRedis:
    def __init__(self):
        self.values = {}

    def set(self, key, value, *, nx=False, ex=None):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)

    def delete(self, key):
        self.values.pop(key, None)


def release(rc, key, token):
    if rc.get(key) == token:
        rc.delete(key)


class AllCasesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        with self.engine.begin() as connection:
            connection.execute(text("""CREATE TABLE api_interfaces (
                id INTEGER PRIMARY KEY, name TEXT, method TEXT, url TEXT, "delete" BOOLEAN,
                config JSON, schema JSON, created_at DATETIME, updated_at DATETIME)"""))
            connection.execute(text("""CREATE TABLE api_test_cases (
                id INTEGER PRIMARY KEY, interface_id INTEGER, name TEXT, "delete" BOOLEAN,
                config JSON, assertions JSON, verification_status TEXT, created_at DATETIME, updated_at DATETIME)"""))
            connection.execute(text("""CREATE TABLE api_case_runs (
                id INTEGER PRIMARY KEY, schedule_id INTEGER, ran_at DATETIME,
                total INTEGER, passed INTEGER, failed INTEGER, detail JSON)"""))
        now = datetime(2026, 11, 4)
        with Session(self.engine) as db:
            for interface_id in range(1, 24):
                db.add(ApiInterface(id=interface_id, name=f"interface-{interface_id}", method="GET", url="https://test.invalid", delete=interface_id == 23, config={}, created_at=now, updated_at=now))
                db.add(ApiTestCase(id=interface_id, interface_id=interface_id, name=f"case-{interface_id}", delete=interface_id == 22,
                    config={"method": "GET", "url": f"https://test.invalid/{interface_id}"}, assertions={"expected_status": "success"}, created_at=now, updated_at=now))
            for case_id, interface_id in [(24, 1), (25, 21)]:
                db.add(ApiTestCase(id=case_id, interface_id=interface_id, name=f"extra-case-{case_id}", delete=False,
                    config={"method": "GET", "url": f"https://test.invalid/extra-{case_id}"}, assertions={"expected_status": "success"}, created_at=now, updated_at=now))
            db.commit()
        self.redis = MemoryRedis()
        self.sent = []
        self.progress = []
        self.stack = ExitStack()
        self.stack.enter_context(patch.object(runner, "SyncSessionLocal", side_effect=lambda: Session(self.engine)))
        self.stack.enter_context(patch.object(runner._RunHeartbeat, "start"))
        self.stack.enter_context(patch.object(runner._RunHeartbeat, "stop"))
        self.stack.enter_context(patch.object(runner, "_acquire_cases_lock", return_value=("lock", 0)))
        self.stack.enter_context(patch.object(runner, "release_cases"))
        self.stack.enter_context(patch.object(runner, "_wait_url_free", return_value=0))
        self.stack.enter_context(patch.object(jobs, "redis_client", return_value=self.redis))
        self.stack.enter_context(patch.object(jobs, "safe_release", side_effect=release))
        client = self.stack.enter_context(patch.object(runner.httpx, "Client"))
        client.return_value.__enter__.return_value.request.side_effect = self.send

    def tearDown(self):
        self.stack.close()
        self.engine.dispose()

    def send(self, method, url, **kwargs):
        self.sent.append(url)
        if url.endswith("/2"):
            raise TimeoutError("simulated timeout")
        return SimpleNamespace(status_code=200, text="{}")

    def test_full_selection_has_no_pagination_excludes_deleted_and_isolates_failure(self):
        result = runner._run_all_api_cases_inner(progress=self.progress.append)
        self.assertEqual((result["total"], result["passed"], result["failed"]), (23, 22, 1))
        self.assertEqual(len(self.sent), 23)
        self.assertIn("https://test.invalid/extra-25", self.sent)
        self.assertEqual(self.progress[0]["total"], 23)
        self.assertEqual(self.progress[-1]["completed"], 23)
        with Session(self.engine) as db:
            report = db.get(ApiCaseRun, result["id"])
            self.assertEqual(len(report.detail), 23)
            failure = next(row for row in report.detail if row["case_id"] == 2)
            self.assertEqual(failure["interface_name"], "interface-2")
            self.assertIn("timeout", failure["error"])
            self.assertEqual(db.get(ApiTestCase, 2).verification_status, "failed")
            self.assertIsNone(db.get(ApiTestCase, 22).verification_status)

    def test_single_interface_scope_remains_supported(self):
        result = runner._run_all_api_cases_inner(interface_id=3)
        self.assertEqual(result["total"], 1)
        self.assertEqual(self.sent, ["https://test.invalid/3"])

    def test_post_operations_are_executed_and_extraction_failures_are_reported(self):
        with Session(self.engine) as db:
            row = db.get(ApiTestCase, 3)
            row.config = {**row.config, "post_operations": [
                {"id": "body", "type": "extract", "source": "json", "path": "$", "name": "body"},
                {"id": "missing", "type": "extract", "source": "json", "path": "$.missing", "name": "missing"},
            ]}
            db.commit()
        result = runner._run_all_api_cases_inner(interface_id=3)
        self.assertEqual((result["passed"], result["failed"]), (0, 1))
        with Session(self.engine) as db:
            detail = db.get(ApiCaseRun, result["id"]).detail[0]
            self.assertEqual(detail["variables"], {"body": {}})
            self.assertEqual(detail["checks"][1]["path"], "missing")
            self.assertFalse(detail["checks"][1]["pass"])

    def test_explicit_empty_operations_override_legacy_assertions(self):
        with Session(self.engine) as db:
            row = db.get(ApiTestCase, 3)
            row.assertions = {"expected_status": "500"}
            row.config = {**row.config, "post_operations": []}
            db.commit()
        result = runner._run_all_api_cases_inner(interface_id=3)
        self.assertEqual((result["passed"], result["failed"]), (1, 0))

    def test_background_runner_records_database_results(self):
        with Session(self.engine) as db:
            row = db.get(ApiTestCase, 3)
            row.config = {**row.config, "post_operations": [{"id": "sql", "type": "database", "source": "database", "operation_name": "数据库查询", "connection_id": 1, "sql": "SELECT 1"}]}
            db.commit()
        returned = {"connection_id": 1, "connection_name": "fixture", "rows": [{"value": 1}], "columns": ["value"], "row_count": 1, "affected_rows": 1, "truncated": False, "elapsed_ms": 1}
        with patch("app.services.database_operations.execute_database_operation", return_value=returned):
            result = runner._run_all_api_cases_inner(interface_id=3)
        self.assertEqual((result["passed"], result["failed"]), (1, 0))
        with Session(self.engine) as db:
            detail = db.get(ApiCaseRun, result["id"]).detail[0]
            self.assertEqual(detail["post_operation_results"][0]["database_result"], returned)
            self.assertEqual(detail["checks"][0]["path"], "数据库查询")

    def test_empty_scope_has_valid_zero_summary(self):
        result = runner._run_all_api_cases_inner(interface_id=99, progress=self.progress.append)
        self.assertEqual((result["total"], result["passed"], result["failed"]), (0, 0, 0))
        self.assertEqual(self.sent, [])

    def test_dynamic_timestamps_are_resolved_before_background_send(self):
        with Session(self.engine) as db:
            row = db.get(ApiTestCase, 3)
            row.config = {**row.config, "method": "POST", "params": [{"key": "time", "value": "{{$timestamp}}"}],
                          "headers": [{"key": "X-Time", "value": "{{$timestamp_ms}}"}],
                          "body_mode": "json", "body_text": '{"time":"{{$timestamp_us}}"}'}
            db.commit()
        def send(method, url, **kwargs):
            self.assertEqual(method, "POST")
            self.assertEqual(kwargs["params"], [("time", "1789012345")])
            self.assertEqual(kwargs["headers"]["X-Time"], "1789012345678")
            self.assertEqual(json.loads(kwargs["content"]), {"time": 1789012345678901})
            return SimpleNamespace(status_code=200, text="{}")
        client = runner.httpx.Client.return_value.__enter__.return_value
        client.request.side_effect = send
        with patch("app.apitest.variables.time.time_ns", return_value=1789012345678901234):
            result = runner._run_all_api_cases_inner(interface_id=3)
        self.assertEqual((result["passed"], result["failed"]), (1, 0))
        with Session(self.engine) as db:
            record = db.get(ApiCaseRun, result["id"]).detail[0]
            self.assertEqual(record["request"]["params"], {"time": "1789012345"})
            self.assertEqual(db.get(ApiTestCase, 3).config["params"][0]["value"], "{{$timestamp}}")

    def test_prerequisites_execute_before_http_and_failures_block_http(self):
        with Session(self.engine) as db:
            row = db.get(ApiTestCase, 3)
            row.config = {**row.config, "pre_operations": [
                {"id": "prepare", "type": "database", "operation_name": "准备数据", "connection_id": 1, "sql": "SELECT 42"},
                {"id": "wait", "type": "wait", "wait_seconds": .01},
            ]}
            db.commit()
        def prepare(*_):
            self.assertEqual(self.sent, [])
            return {"rows": [{"id": 42}]}
        with patch("app.services.database_operations.execute_database_operation", side_effect=prepare):
            stats = runner._run_all_api_cases_inner(interface_id=3)
        self.assertEqual((stats["passed"], stats["failed"]), (1, 0))
        with Session(self.engine) as db:
            record = db.get(ApiCaseRun, stats["id"]).detail[0]
            self.assertTrue(record["pre_operations_passed"])
            self.assertEqual(record["checks"][0]["path"], "前置 · 准备数据")
        self.sent.clear()
        with patch("app.services.database_operations.execute_database_operation", side_effect=ValueError("准备数据失败")):
            stats = runner._run_all_api_cases_inner(interface_id=3)
        self.assertEqual((stats["passed"], stats["failed"]), (0, 1))
        self.assertEqual(self.sent, [])
        with Session(self.engine) as db:
            record = db.get(ApiCaseRun, stats["id"]).detail[0]
            self.assertFalse(record["pre_operations_passed"])
            self.assertTrue(record["pre_operation_results"][1]["skipped"])

    def test_enqueue_lock_status_restore_and_duplicate_delivery(self):
        with patch("app.workers.api_cases.run_all_cases_job.apply_async") as enqueue:
            state = jobs.start_job()
            enqueue.assert_called_once()
            with self.assertRaises(runner.CasesRunBusy):
                jobs.start_job()
            self.assertEqual(jobs.latest_job()["job"]["id"], state["id"])
            jobs.execute_job(state["id"])
            jobs.execute_job(state["id"])
        restored = jobs.latest_job()
        self.assertFalse(restored["busy"])
        self.assertEqual(restored["job"]["status"], "completed")
        self.assertEqual(restored["job"]["completed"], 23)
        self.assertIsNotNone(restored["job"]["run_id"])
        self.assertEqual(len(self.sent), 23)

    def test_dispatch_failure_releases_lock(self):
        with patch("app.workers.api_cases.run_all_cases_job.apply_async", side_effect=RuntimeError("queue offline")):
            with self.assertRaises(RuntimeError):
                jobs.start_job()
        self.assertIsNone(self.redis.get(runner._GLOBAL_RUN_KEY))

    def test_worker_failure_and_expired_task_are_reported(self):
        with patch("app.workers.api_cases.run_all_cases_job.apply_async"):
            state = jobs.start_job()
        with patch.object(jobs, "_run_all_api_cases_inner", side_effect=RuntimeError("database offline")), self.assertLogs(jobs.logger, level="ERROR"):
            jobs.execute_job(state["id"])
        self.assertEqual(jobs.get_job(state["id"])["status"], "failed")
        self.assertIsNone(self.redis.get(runner._GLOBAL_RUN_KEY))
        with patch("app.workers.api_cases.run_all_cases_job.apply_async"):
            expired = jobs.start_job()
        self.redis.delete(runner._GLOBAL_RUN_KEY)
        self.assertEqual(jobs.get_job(expired["id"])["status"], "failed")

    def test_http_contract_accepts_async_job_and_reports_busy_and_missing(self):
        async def check():
            app = FastAPI()
            app.include_router(router)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
                with patch.object(jobs, "start_job", return_value={"id": "test-job", "status": "queued"}):
                    response = await client.post("/api/apitest/case-runs/all")
                    self.assertEqual(response.status_code, 202)
                    self.assertEqual(response.json()["id"], "test-job")
                with patch.object(jobs, "start_job", side_effect=runner.CasesRunBusy("busy")):
                    self.assertEqual((await client.post("/api/apitest/case-runs/all")).status_code, 409)
                with patch.object(jobs, "latest_job", return_value={"job": None, "busy": False}):
                    self.assertEqual((await client.get("/api/apitest/case-runs/all/latest")).json(), {"job": None, "busy": False})
                with patch.object(jobs, "get_job", return_value=None):
                    self.assertEqual((await client.get("/api/apitest/case-runs/all/missing")).status_code, 404)
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main(verbosity=2)
