"""Prerequisite ordering, early failures, cancellation, HTTP/SSE and runner regressions."""
from __future__ import annotations

import asyncio
import json
import sys
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import ValidationError

from app.apitest.pre_operations import PreOperation, execute_pre_operations, pre_operation_budget
from app.integration.runner import execute_step, run_steps
from app.routers import apitest
from app.routers.interfaces import _normalize_case_config


def database(identifier="db", **extra):
    return {"id": identifier, "type": "database", "operation_name": "准备数据", "connection_id": 1, "sql": "SELECT {{id}}", **extra}


def wait(identifier="wait", seconds=.01, **extra):
    return {"id": identifier, "type": "wait", "wait_seconds": seconds, **extra}


class PreOperationTests(unittest.TestCase):
    def test_ordered_database_waits_and_context(self):
        events = []
        def execute(connection_id, sql, variables):
            events.append((connection_id, sql, variables["id"]))
            return {"rows": [{"id": variables["id"]}]}
        sleep = time.sleep
        def record_wait(seconds):
            events.append(("wait", seconds))
            sleep(seconds)
        with patch("app.apitest.pre_operations.time.sleep", side_effect=record_wait):
            result = execute_pre_operations([database("before"), wait(), database("after")], {"id": 42}, database_executor=execute)
        self.assertTrue(result["pre_operations_passed"])
        self.assertEqual([event[0] for event in events], [1, "wait", 1])
        self.assertEqual(result["pre_operation_results"][0]["database_result"]["rows"], [{"id": 42}])

    def test_wait_duration_and_range_validation(self):
        start = time.monotonic()
        result = execute_pre_operations([wait(seconds=.025)])
        self.assertGreaterEqual(time.monotonic() - start, .02)
        self.assertTrue(result["pre_operations_passed"])
        for seconds in [0, -1, 601, float("inf"), float("nan")]:
            with self.assertRaises(ValidationError):
                PreOperation.model_validate(wait(seconds=seconds))
        self.assertEqual(pre_operation_budget([PreOperation.model_validate(wait(seconds=600)), PreOperation.model_validate(database()), PreOperation.model_validate(wait(seconds=100, enabled=False))]), 620)

    def test_disabled_empty_and_failure_skip(self):
        self.assertIsNone(execute_pre_operations([])["pre_operations_passed"])
        skipped = execute_pre_operations([database(enabled=False)])
        self.assertIsNone(skipped["pre_operations_passed"])
        self.assertIsNone(skipped["pre_operation_results"][0]["passed"])
        with patch("app.services.database_operations.execute_database_operation", side_effect=ValueError("SQL 失败")) as execute:
            result = execute_pre_operations([database(), wait(seconds=10), database("after")])
        self.assertFalse(result["pre_operations_passed"])
        self.assertEqual(execute.call_count, 1)
        self.assertTrue(result["pre_operation_results"][1]["skipped"])

    def test_wait_cancellation_stops_scenario_without_sending(self):
        start = time.monotonic()
        item = {"id": "one", "case_id": 1, "case_name": "fixture", "interface_name": "fixture", "enabled": True,
                "config": {"url": "https://fixture.invalid", "pre_operations": [wait(seconds=600)]}, "assertions": {}}
        with httpx.Client(transport=httpx.MockTransport(lambda _: self.fail("request must not be sent"))) as client:
            status, results, _ = run_steps({"steps": [item, {**item, "id": "two"}]}, execute=lambda step, variables: execute_step(step, variables, client, cancelled=lambda: time.monotonic() - start > .03))
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(status, "cancelled")
        self.assertEqual([entry["status"] for entry in results], ["cancelled", "skipped"])

    def test_storage_normalization_and_duplicate_identifiers(self):
        stored = _normalize_case_config({"pre_operations": [wait(), database()], "post_operations": []})
        self.assertEqual([entry["type"] for entry in stored["pre_operations"]], ["wait", "database"])
        self.assertEqual(stored["post_operations"], [])
        with self.assertRaises(HTTPException):
            _normalize_case_config({"pre_operations": [wait(), wait()]})

    def test_http_sse_download_order_failure_and_lock_budget(self):
        async def check():
            app = FastAPI(); app.include_router(apitest.router)
            app.dependency_overrides[apitest.require_database_operations_access] = lambda: None
            events = []
            @asynccontextmanager
            async def fake_client(_payload):
                def send(request):
                    events.append("http")
                    return httpx.Response(200, json={"id": 42}, request=request)
                async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
                    yield client
            def execute(*_):
                events.append("database")
                return {"rows": [{"id": 42}]}
            with patch.object(apitest, "_client", fake_client), patch.object(apitest, "acquire", return_value=("token", None)) as acquire, patch.object(apitest, "release"), patch("app.services.database_operations.execute_database_operation", side_effect=execute) as executor:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
                    payload = {"url": "https://fixture.invalid", "pre_operations": [database(), wait()], "post_operations": [{"id": "assert", "type": "assertion", "source": "status", "value": "200"}]}
                    for sse in [False, True]:
                        payload["headers"] = [{"key": "Accept", "value": "text/event-stream"}] if sse else []
                        events.clear()
                        response = await client.post("/api/apitest/send", json=payload)
                        result = [json.loads(line) for line in response.text.splitlines() if json.loads(line)["event"] == "done"][0] if sse else response.json()
                        self.assertEqual(events, ["database", "http"])
                        self.assertTrue(result["pre_operations_passed"])
                        self.assertTrue(result["post_operations_passed"])
                    events.clear()
                    download = await client.post("/api/apitest/download", json=payload)
                    self.assertEqual(download.status_code, 200)
                    self.assertEqual(events, ["database", "http"])
                    executor.side_effect = ValueError("SQL 失败")
                    for sse in [False, True]:
                        events.clear(); payload["headers"] = [{"key": "Accept", "value": "text/event-stream"}] if sse else []
                        response = await client.post("/api/apitest/send", json=payload)
                        result = json.loads(response.text.splitlines()[-1]) if sse else response.json()
                        self.assertFalse(result["ok"])
                        self.assertFalse(result["pre_operations_passed"])
                        self.assertEqual(events, [])
                    failed_download = await client.post("/api/apitest/download", json=payload)
                    self.assertEqual(failed_download.status_code, 422)
                    # The lock includes prerequisite time, while remote HTTP retains its own timeout.
                    with patch.object(apitest, "execute_pre_operations", return_value={"pre_operations_passed": True, "pre_operation_results": [], "cancelled": False}):
                        await client.post("/api/apitest/send", json={"url": "https://fixture.invalid", "timeout": 30, "pre_operations": [wait(seconds=600)]})
                    self.assertGreaterEqual(acquire.call_args.kwargs["ttl"], 660)
        asyncio.run(check())

    def test_pre_database_requires_project_config_access(self):
        async def check():
            from starlette.requests import Request
            from unittest.mock import AsyncMock
            payload = apitest.ApiTestRequest(url="https://fixture.invalid", pre_operations=[PreOperation.model_validate(database())])
            with patch("app.routers.project_config.require_project_config", side_effect=HTTPException(403, "denied")) as guard:
                with self.assertRaises(HTTPException):
                    await apitest.require_database_operations_access(payload, Request({"type": "http", "headers": []}), AsyncMock())
                guard.assert_awaited_once()
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main(verbosity=2)
