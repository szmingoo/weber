"""Real SQL, binding, rollback and response post-operation regressions on local fixtures."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import asynccontextmanager

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from fastapi import FastAPI
from sqlalchemy.engine import make_url

from app.apitest.post_operations import evaluate_post_operations
from app.config import settings
from app.routers import apitest
from app.services import database_operations as sql_runner


def db_step(identifier="db", **patches):
    return {"id": identifier, "type": "database", "source": "database", "operation_name": "测试数据库操作", "connection_id": 1,
            "sql": "SELECT 1 AS value", **patches}


class SQLBindingTests(unittest.TestCase):
    def test_parameters_are_bound_including_quoted_patterns_and_literal_percent(self):
        statement, parameters = sql_runner.compile_sql("SELECT {{id}}, '{{name}}', '%{{name}}%', 10 % 3 -- {{ignored}}", {"id": 42, "name": "O'Reilly"})
        self.assertEqual(parameters, (42, "O'Reilly", "%O'Reilly%"))
        self.assertIn("10 %% 3", statement)
        self.assertIn("-- {{ignored}}", statement)
        self.assertNotIn("O'Reilly", statement)

    def test_missing_variables_and_multiple_statements_fail_before_connecting(self):
        for sql in ["SELECT {{missing}}", "SELECT 1; SELECT 2", "SELECT {{invalid.path}}", "-- comment only"]:
            with self.assertRaises(ValueError):
                sql_runner.compile_sql(sql, {})

    def test_empty_parameters_preserve_plain_sql_percent_and_quotes(self):
        statement, parameters = sql_runner.compile_sql("SELECT '100%' AS text", {})
        self.assertIn("'100%'", statement)
        self.assertEqual(parameters, ())

    def test_disabled_database_operations_do_not_connect(self):
        with patch.object(sql_runner, "execute_database_operation", side_effect=AssertionError("must not execute")):
            result = evaluate_post_operations([db_step(enabled=False)], 200, "{}")
        self.assertIsNone(result["post_operations_passed"])

    def test_database_execution_requires_project_configuration_access(self):
        async def check():
            app = FastAPI()
            app.include_router(apitest.router)
            with patch("app.routers.project_config.current_user", return_value=None), patch("app.routers.project_config.settings") as configured:
                configured.auth_enabled = True
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
                    response = await client.post("/api/apitest/send", json={"url": "https://fixture.invalid", "post_operations": [db_step()]})
                    self.assertEqual(response.status_code, 401)
        asyncio.run(check())


class RealDatabaseTests(unittest.TestCase):
    def setUp(self):
        url = make_url(settings.sync_database_url)
        self.profile = {"host": url.host, "port": url.port or 5432, "username": url.username, "password": url.password, "database": url.database}
        self.patcher = patch.object(sql_runner, "_connection_config", return_value=("fixture-db", "postgresql", self.profile))
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def execute(self, sql, variables=None):
        return sql_runner.execute_database_operation(1, sql, variables or {})

    def test_actual_bound_values_preserve_quotes_null_boolean_and_percent(self):
        payload = "a'; SELECT pg_sleep(30); --"
        result = self.execute("SELECT {{id}} AS id, '{{name}}' AS name, '%{{name}}%' AS pattern, 10 % 3 AS remainder, {{nothing}} IS NULL AS empty, {{flag}} AS flag", {"id": 42, "name": payload, "nothing": None, "flag": False})
        self.assertEqual(result["rows"], [{"id": 42, "name": payload, "pattern": "%" + payload + "%", "remainder": 1, "empty": True, "flag": False}])

    def test_json_extract_database_assertion_and_database_extract_share_ordered_context(self):
        steps = [
            {"id": "extract", "type": "extract", "source": "json", "path": "$.value", "name": "number"},
            db_step(sql="SELECT {{number}} AS value"),
            db_step("assert", type="assertion", sql="SELECT {{number}} AS value", path="$.rows[0].value", op="eq", value="42"),
            db_step("extract-db", type="extract", sql="SELECT {{number}} + 1 AS value", path="$.rows[0].value", name="nextNumber"),
            db_step("next", sql="SELECT {{nextNumber}} AS value"),
        ]
        result = evaluate_post_operations(steps, 200, '{"value":42}')
        self.assertTrue(result["post_operations_passed"], result)
        self.assertEqual(result["variables"], {"number": 42, "nextNumber": 43})
        self.assertEqual(result["post_operation_results"][-1]["database_result"]["rows"], [{"value": 43}])

    def test_writes_commit_and_failed_or_oversized_returns_roll_back(self):
        table = "qa_dbops_" + secrets.token_hex(5)
        try:
            self.execute(f"CREATE TABLE {table} (value integer)")
            self.assertEqual(self.execute(f"INSERT INTO {table} VALUES ({{{{value}}}})", {"value": 7})["affected_rows"], 1)
            with self.assertRaises(ValueError):
                self.execute(f"INSERT INTO {table} VALUES (8) RETURNING repeat('x', 1048577) AS huge")
            with self.assertRaises(ValueError):
                self.execute(f"INSERT INTO {table} VALUES ('invalid')")
            self.assertEqual(self.execute(f"SELECT COUNT(*) AS total FROM {table}")["rows"], [{"total": 1}])
        finally:
            self.execute(f"DROP TABLE IF EXISTS {table}")

    def test_result_cap_types_duplicate_columns_and_error_sanitization(self):
        result = self.execute("SELECT generate_series(1,250) AS id")
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["rows"]), 200)
        self.assertEqual(self.execute("SELECT 1 AS value, 2 AS value")["rows"], [{"value": 1, "value_2": 2}])
        values = self.execute("SELECT 1.25::numeric AS amount, '2026-11-12'::date AS date")["rows"][0]
        self.assertEqual(values, {"amount": "1.25", "date": "2026-11-12"})
        with self.assertRaises(ValueError) as result:
            self.execute("SELECT secret_fixture_unknown_column")
        self.assertNotIn("secret_fixture", str(result.exception))

    def test_normal_http_and_sse_execute_database_post_operations(self):
        async def check():
            app = FastAPI()
            app.include_router(apitest.router)
            app.dependency_overrides[apitest.require_database_operations_access] = lambda: None
            @asynccontextmanager
            async def fake_client(_payload):
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, text="{}", request=request))) as client:
                    yield client
            with patch.object(apitest, "_client", fake_client), patch.object(apitest, "acquire", return_value=("token", None)), patch.object(apitest, "release"):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
                    payload = {"url": "https://fixture.invalid", "post_operations": [db_step()]}
                    normal = (await client.post("/api/apitest/send", json=payload)).json()
                    self.assertEqual(normal["post_operation_results"][0]["database_result"]["rows"], [{"value": 1}])
                    payload["headers"] = [{"key": "Accept", "value": "text/event-stream"}]
                    events = (await client.post("/api/apitest/send", json=payload)).text.splitlines()
                    done = next(json.loads(line) for line in events if json.loads(line)["event"] == "done")
                    self.assertTrue(done["post_operations_passed"])
                    self.assertEqual(done["post_operation_results"][0]["database_result"]["rows"], [{"value": 1}])
        asyncio.run(check())

    @unittest.skipUnless(os.environ.get("MYSQL_QA_HOST"), "isolated MySQL fixture not requested")
    def test_mysql_real_bindings_and_transactions(self):
        profile = {"host": os.environ["MYSQL_QA_HOST"], "port": 3306, "username": "root", "password": "", "database": "mysql"}
        with patch.object(sql_runner, "_connection_config", return_value=("mysql-fixture", "mysql", profile)):
            result = self.execute("SELECT {{number}} AS value, '{{text}}' AS text, 10 % 3 AS remainder", {"number": 7, "text": "quote'; DROP TABLE invisible; --"})
            self.assertEqual(result["rows"], [{"value": 7, "text": "quote'; DROP TABLE invisible; --", "remainder": 1}])
            table = "qa_dbops_" + secrets.token_hex(4)
            try:
                self.execute(f"CREATE TABLE {table} (value integer)")
                self.assertEqual(self.execute(f"INSERT INTO {table} VALUES (9)")["affected_rows"], 1)
                self.assertEqual(self.execute(f"SELECT value FROM {table}")["rows"], [{"value": 9}])
            finally:
                self.execute(f"DROP TABLE IF EXISTS {table}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
