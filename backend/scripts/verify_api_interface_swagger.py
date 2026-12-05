"""Regression tests for Swagger preview and atomic interface import."""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.database import get_db
from app.routers.interfaces import router


class SwaggerImportTests(unittest.TestCase):
    def setUp(self):
        self.db = SimpleNamespace(add_all=Mock(), commit=AsyncMock())
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def preview(self, source):
        response = self.client.post("/api/interfaces/parse-swagger", json=source)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["items"]

    def test_relative_server_parameters_and_referenced_body(self):
        schema_ref = {"$ref": "#/components/schemas/Job"}
        query = {"name": "page", "in": "query", "schema": {"type": "integer", "default": 1}}
        items = self.preview({
            "openapi": "3.0.1", "servers": [{"url": ".."}],
            "paths": {"/jobs/{id}": {
                "parameters": [{"in": "path", "name": "id", "required": True, "schema": {"type": "integer"}}, query],
                "get": {"operationId": "getJob"},
                "put": {"summary": "更新任务", "parameters": [
                    {**query, "schema": {"default": 2}},
                    {"$ref": "#/components/parameters/Token"},
                    {"in": "query", "name": "enabled", "schema": {"type": "boolean"}},
                ], "requestBody": {"$ref": "#/components/requestBodies/Job"}},
            }},
            "components": {
                "parameters": {"Token": {"name": "X-Token", "in": "header", "example": "sample"}},
                "requestBodies": {"Job": {"content": {"application/json": {"schema": schema_ref}}}},
                "schemas": {"Job": {"type": "object", "required": ["name"], "properties": {
                    "name": {"type": "string"}, "parent": schema_ref, "active": {"default": False},
                    "roles": {"type": "array", "items": {"enum": ["guest"]}}, "id": {"readOnly": True},
                }}},
            },
        })
        self.assertEqual([(item["name"], item["method"]) for item in items], [("getJob", "GET"), ("更新任务", "PUT")])
        request = items[1]
        self.assertEqual(request["url"], "../jobs/{id}")
        self.assertEqual(request["path_params"], [{"key": "id", "value": ""}])
        config = request["config"]
        self.assertEqual(config["params"], [
            {"key": "page", "value": "2", "enabled": True}, {"key": "enabled", "value": "", "enabled": False},
        ])
        self.assertIn({"key": "X-Token", "value": "sample", "enabled": True}, config["headers"])
        self.assertEqual(json.loads(config["body_text"]), {"name": "", "parent": "", "active": False, "roles": ["guest"]})
        self.assertEqual(request["schema"]["required"], ["name"])
        self.db.add_all.assert_not_called()
        response = self.client.post("/api/interfaces/import-swagger", json=[request])
        self.assertEqual(response.json(), {"created": 1})
        saved, = self.db.add_all.call_args.args[0]
        self.assertEqual((saved.name, saved.url, saved.config, saved.schema_), (request["name"], request["url"], config, request["schema"]))
        self.db.commit.assert_awaited_once()

    def test_swagger2_form_and_referenced_json(self):
        source = {
            "swagger": "2.0", "schemes": ["https"], "host": "example.test", "basePath": "/v1",
            "definitions": {"Pet": {"type": "object", "properties": {"age": {"default": 0}}}},
            "paths": {"/pets": {
                "post": {"parameters": [{"in": "body", "name": "pet", "schema": {"$ref": "#/definitions/Pet"}}]},
                "put": {"consumes": ["multipart/form-data"], "parameters": [
                    {"in": "formData", "name": "photo", "type": "file", "required": True},
                ]},
            }},
        }
        post, put = self.preview(source)
        self.assertEqual(post["name"], "POST /pets")
        self.assertEqual(post["url"], "https://example.test/v1/pets")
        self.assertEqual(json.loads(post["config"]["body_text"]), {"age": 0})
        self.assertEqual(put["config"]["body_mode"], "multipart")
        self.assertEqual(put["config"]["form"][0]["type"], "file")

    def test_errors_leave_batch_unsaved(self):
        for source in [{}, {"openapi": "3.0.1", "paths": {}}, {"openapi": "3.0.1", "paths": {
            "/jobs": {"get": {"parameters": [{"$ref": "#/components/parameters/Unknown"}]}},
        }}]:
            self.assertEqual(self.client.post("/api/interfaces/parse-swagger", json=source).status_code, 400)
        valid = {"name": "job", "method": "GET", "url": "/jobs"}
        for batch in [[], [valid, {**valid, "method": "TRACE"}]]:
            self.assertEqual(self.client.post("/api/interfaces/import-swagger", json=batch).status_code, 400)
        self.db.add_all.assert_not_called()
        self.db.commit.assert_not_awaited()


if __name__ == "__main__":
    unittest.main(verbosity=2)
