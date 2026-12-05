"""Post-operation regressions with fake upstream HTTP; no business traffic."""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from fastapi import FastAPI

from app.apitest.post_operations import case_post_operations, evaluate_post_operations, get_by_path
from app.routers import apitest
from app.routers.interfaces import _normalize_case_config


def operation(identifier="a", **kwargs):
    return {"id": identifier, "type": "assertion", "source": "json", "path": "$.data.id", "op": "eq", "value": "42", **kwargs}


class PostOperationsTests(unittest.TestCase):
    def evaluate(self, operations, body='{"data":{"id":42,"null":null,"false":false,"zero":0,"items":[{"id":7}]}}', **kwargs):
        return evaluate_post_operations(operations, 200, body, {"X-Request-ID": "request-1"}, **kwargs)

    def test_extract_retains_types_and_missing_is_not_null(self):
        operations = [operation(key, type="extract", name=key, path=f"$.data.{key}") for key in ["id", "null", "false", "zero", "items"]]
        result = self.evaluate(operations)
        self.assertTrue(result["post_operations_passed"])
        self.assertEqual(result["variables"], {"id": 42, "null": None, "false": False, "zero": 0, "items": [{"id": 7}]})
        missing = self.evaluate([operation(type="extract", name="missing", path="$.data.missing")])
        self.assertFalse(missing["post_operations_passed"])
        self.assertEqual(missing["variables"], {})

    def test_paths_root_indices_quoted_keys_and_invalid_syntax(self):
        data = {"data": {"a.b": [0, {"value": False}]}}
        for path in ['$.data["a.b"][1].value', "data['a.b'][1].value"]:
            self.assertEqual(get_by_path(data, path), (True, False))
        self.assertEqual(get_by_path(data, "$"), (True, data))
        self.assertEqual(get_by_path(data, "data.missing"), (False, None))
        for path in ["", "$.data..x", "$.data[", "$.data[-1]"]:
            with self.assertRaises(ValueError):
                get_by_path(data, path)

    def test_allowed_sources_and_removed_legacy_sources(self):
        result = self.evaluate([
            operation("status", source="status", value="success"),
            operation("id", type="extract", name="id"),
        ])
        self.assertTrue(result["post_operations_passed"])
        self.assertEqual(result["variables"], {"id": 42})
        for source in ("header", "body", "status"):
            self.assertFalse(self.evaluate([operation(type="extract", source=source, name="value")])["post_operations_passed"])
        for source in ("header", "body"):
            self.assertFalse(self.evaluate([operation(source=source)])["post_operations_passed"])

    def test_disabled_operations_and_empty_list_do_not_fail(self):
        self.assertIsNone(self.evaluate([operation(enabled=False, path="", type="extract", name="")])["post_operations_passed"])
        self.assertIsNone(self.evaluate([])["post_operations_passed"])
        self.assertEqual(case_post_operations({"post_operations": []}, {"expected_status": "500"}), [])
        self.assertEqual(case_post_operations({}, {"expected_status": "200"})[0]["source"], "status")

    def test_bad_json_truncation_duplicate_variables_and_bad_names_fail_explicitly(self):
        self.assertFalse(self.evaluate([operation()], body="not json")["post_operations_passed"])
        self.assertFalse(self.evaluate([operation()], truncated=True)["post_operations_passed"])
        self.assertTrue(self.evaluate([operation(source="status", value="200")], truncated=True)["post_operations_passed"])
        duplicate = self.evaluate([operation("one", type="extract", name="id"), operation("two", type="extract", name="id")])
        self.assertFalse(duplicate["post_operations_passed"])
        self.assertIn("重复", duplicate["post_operation_results"][1]["detail"])
        self.assertFalse(self.evaluate([operation(type="extract", name="bad name")])["post_operations_passed"])

    def test_assertion_failures_do_not_prevent_independent_extraction(self):
        result = self.evaluate([operation(value="0"), operation("extract", type="extract", name="id")])
        self.assertFalse(result["post_operations_passed"])
        self.assertEqual(result["variables"], {"id": 42})

    def test_storage_normalization_preserves_order_and_explicit_empty(self):
        operations = [operation("two", type="extract", name="id"), operation("one")]
        self.assertEqual([item["id"] for item in _normalize_case_config({"post_operations": operations})["post_operations"]], ["two", "one"])
        self.assertEqual(_normalize_case_config({"post_operations": []})["post_operations"], [])

    def test_http_and_sse_use_the_same_post_operation_engine(self):
        async def check():
            app = FastAPI()
            app.include_router(apitest.router)
            @asynccontextmanager
            async def fake_client(_payload):
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(
                    200, text='{"data":{"id":42}}', headers={"X-Request-Id": "request-1"}, request=request,
                ))) as client:
                    yield client
            with patch.object(apitest, "_client", fake_client), patch.object(apitest, "acquire", return_value=("token", None)), patch.object(apitest, "release"):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
                    payload = {"url": "https://fixture.invalid", "post_operations": [operation(type="extract", name="id")]}
                    normal = (await client.post("/api/apitest/send", json=payload)).json()
                    self.assertEqual(normal["variables"], {"id": 42})
                    payload["headers"] = [{"key": "Accept", "value": "text/event-stream"}]
                    response = await client.post("/api/apitest/send", json=payload)
                    done = [json.loads(line) for line in response.text.splitlines() if json.loads(line)["event"] == "done"][0]
                    self.assertEqual(done["variables"], normal["variables"])
                    self.assertEqual(done["post_operation_results"], normal["post_operation_results"])
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main(verbosity=2)
