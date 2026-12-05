"""Scenario regressions: mock HTTP, isolated filesystem and disposable database fixtures."""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.apitest.post_operations import evaluate_post_operations
from app.apitest.variables import render_json, render_request_config, render_text
from app.integration.runner import execute_step, run_steps
from app.integration.schemas import ScenarioIn
from app.integration.snapshots import copy_snapshot_files
from app.services.database_operations import compile_sql


def step(identifier, operations=None, **config):
    return {"id": identifier, "case_id": 1, "enabled": True, "case_name": identifier, "interface_name": "fixture",
            "config": {"method": "POST", "url": "https://fixture.invalid/echo", "body_mode": "json", "body_text": "{}", "post_operations": operations or [], **config}, "assertions": {}}


class ScenarioTests(unittest.TestCase):
    def test_typed_json_strings_arrays_null_and_injection(self):
        values = {"id": 42, "items": [1, "a"], "none": None, "text": 'a"b\\c', "enabled": True}
        rendered = render_json('{"id":"{{id}}","raw":{{id}},"items":"{{items}}","none":{{none}},"s":"x{{text}}","on":"{{enabled}}"}', values)
        self.assertEqual(json.loads(rendered), {"id": 42, "raw": 42, "items": [1, "a"], "none": None, "s": 'xa"b\\c', "on": True})
        with self.assertRaisesRegex(ValueError, "变量不存在"):
            render_text("{{missing}}", values)

    def test_ordered_http_extraction_then_request_and_assertion(self):
        steps = [step("first", [{"id": "extract", "type": "extract", "name": "id", "path": "$.id"}]),
                 step("second", [{"id": "assert", "type": "assertion", "path": "$.id", "value": "{{id}}"}], body_text='{"id":"{{id}}"}',
                      headers=[{"key": "X-Id", "value": "{{id}}"}], params=[{"key": "id", "value": "{{id}}"}])]
        sent = []

        def respond(request):
            sent.append(request)
            if len(sent) == 1:
                return httpx.Response(200, json={"id": 42}, headers={"set-cookie": "fixture=ok; Path=/"})
            self.assertEqual(json.loads(request.content), {"id": 42})
            self.assertEqual(request.headers["x-id"], "42")
            self.assertEqual(request.url.params["id"], "42")
            self.assertIn("fixture=ok", request.headers["cookie"])
            return httpx.Response(200, json={"id": 42})

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            result = run_steps({"steps": steps}, execute=lambda item, variables: execute_step(item, variables, client))
        self.assertEqual(result[0], "passed")
        self.assertEqual(result[2]["id"], 42)
        self.assertEqual(result[2]["steps"]["first"]["outputs"], {"id": 42})
        self.assertNotIn("{{id}}", result[1][1]["request"]["body"])

    def test_initial_context_overwrites_prior_steps_but_rejects_local_duplicates(self):
        operations = [{"id": "one", "type": "extract", "name": "id", "path": "$.id"},
                      {"id": "two", "type": "assertion", "path": "$.id", "value": "{{id}}"}]
        result = evaluate_post_operations(operations, 200, '{"id":42}', initial_variables={"id": 1})
        self.assertTrue(result["post_operations_passed"])
        self.assertEqual(result["variables"], {"id": 42})
        result = evaluate_post_operations(operations + [operations[0]], 200, '{"id":42}', initial_variables={"id": 1})
        self.assertFalse(result["post_operations_passed"])

    def test_sql_namespaced_variables_remain_bound(self):
        sql, params = compile_sql("SELECT {{steps.first.outputs.id}}, '{{inputs.name}}'", {"steps": {"first": {"outputs": {"id": 42}}}, "inputs": {"name": "x' OR 1=1 --"}})
        self.assertEqual(sql, "SELECT %s, %s")
        self.assertEqual(params, (42, "x' OR 1=1 --"))

    def test_run_isolation_failure_skip_disabled_and_stop(self):
        snapshot = {"variables": {"id": 1}, "steps": [step("a"), step("b"), {**step("disabled"), "enabled": False}]}
        seen = []
        def execute(item, variables):
            seen.append(copy.deepcopy(variables))
            return {"status": "failed", "variables": {"id": 42}}
        for _ in range(2):
            status, results, variables = run_steps(snapshot, execute=execute)
            self.assertEqual(status, "failed")
            self.assertEqual([item["status"] for item in results], ["failed", "skipped", "skipped"])
            self.assertEqual(variables["inputs"]["id"], 1)
        self.assertEqual([item["id"] for item in seen], [1, 1])
        self.assertEqual(snapshot["variables"], {"id": 1})
        status, results, _ = run_steps(snapshot, execute=execute, cancelled=lambda: True)
        self.assertEqual(status, "cancelled")
        self.assertTrue(all(item["status"] == "skipped" for item in results))

    def test_missing_variables_fail_before_request(self):
        item = step("missing", body_text='{"id":"{{missing}}"}')
        with httpx.Client(transport=httpx.MockTransport(lambda _: self.fail("request must not be sent"))) as client:
            status, results, _ = run_steps({"steps": [item]}, execute=lambda item, variables: execute_step(item, variables, client))
        self.assertEqual(status, "failed")
        self.assertIn("变量不存在", results[0]["error"])

    def test_file_snapshot_survives_source_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "case-1" / "example.txt"
            source.parent.mkdir()
            source.write_text("fixture", encoding="utf-8")
            snapshot = {"steps": [step("file", form=[{"key": "file", "type": "file", "file_path": "case-1/example.txt"}])]}
            with patch("app.integration.snapshots.resolve_api_test_file", side_effect=lambda path: root / path):
                copied = copy_snapshot_files(snapshot, 1)
            source.unlink()
            stored = copied["steps"][0]["config"]["form"][0]["file_path"]
            self.assertEqual((root / stored).read_text(), "fixture")
            self.assertEqual(snapshot["steps"][0]["config"]["form"][0]["file_path"], "case-1/example.txt")

    def test_duplicate_step_ids_and_reserved_variables_rejected(self):
        with self.assertRaises(ValueError):
            ScenarioIn(name="a", steps=[{"id": "same", "case_id": 1}, {"id": "same", "case_id": 2}])
        with self.assertRaises(ValueError):
            ScenarioIn(name="a", variables={"steps": 1})
        self.assertEqual(ScenarioIn(name=" a ", group_name=" a / b ").group_name, "a/b")


if __name__ == "__main__":
    unittest.main(verbosity=2)
