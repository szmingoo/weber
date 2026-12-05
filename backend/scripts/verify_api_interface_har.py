"""HAR import regressions using synthetic requests and an in-memory session stub.

Run: python backend/scripts/verify_api_interface_har.py
No captured credentials, database records or remote HTTP requests are used.
"""
from __future__ import annotations

import base64
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.database import get_db
from app.routers.interfaces import router
from app.services.api_interface_har import parse_api_interface_har


EXAMPLE_URL = "https://api.designorder.cn/designBackend/v3/doMistServer/esResource/findByConditionPlus?pageNumber=1&pageSize=45&currentApp=shanshe-enterprise"
EXAMPLE_PATH = "/designBackend/v3/doMistServer/esResource/findByConditionPlus"


def request(url=EXAMPLE_URL, method="GET", **extra):
    return {"method": method, "url": url, "headers": [], "queryString": [], "cookies": [], **extra}


def encode(*requests):
    archive = {"log": {"version": "1.2", "creator": {"name": "Charles Proxy", "version": "4.6.7"},
                       "entries": [{"request": item, "response": {"status": 200}} for item in requests]}}
    return base64.b64encode(json.dumps(archive, ensure_ascii=False).encode("utf-8-sig")).decode()


class HarParserTests(unittest.TestCase):
    def test_name_is_path_and_query_is_not_duplicated(self):
        item = parse_api_interface_har(encode(request()))[0]
        self.assertEqual(item["name"], EXAMPLE_PATH)
        self.assertEqual(item["url"], "https://api.designorder.cn" + EXAMPLE_PATH)
        self.assertEqual([(p["key"], p["value"]) for p in item["config"]["params"]],
                         [("pageNumber", "1"), ("pageSize", "45"), ("currentApp", "shanshe-enterprise")])

    def test_duplicate_blank_and_encoded_query_values_and_root_path(self):
        items = parse_api_interface_har(encode(request("https://fixture.invalid/a%2Fb?q=%E4%B8%AD%E6%96%87&q=a%2Bb&empty=&space=+#ignored"),
                                              request("https://fixture.invalid", queryString=[{"name": "key", "value": "value"}])))
        self.assertEqual(items[0]["name"], "/a%2Fb")
        self.assertEqual([(p["key"], p["value"]) for p in items[0]["config"]["params"]],
                         [("q", "中文"), ("q", "a+b"), ("empty", ""), ("space", " ")])
        self.assertEqual(items[0]["url"], "https://fixture.invalid/a%2Fb")
        self.assertEqual(items[1]["name"], "/")
        self.assertEqual(items[1]["config"]["params"][0]["value"], "value")

    def test_json_text_and_business_headers_are_preserved(self):
        body = '{"text":"中文 \\\"quoted\\\"", "items": [1, 2]}'
        headers = [{"name": key, "value": value} for key, value in
                   [("Authorization", "Bearer synthetic"), ("X-Access-Token", "synthetic-token"), ("tenant-id", "synthetic-tenant"),
                    ("Host", "old.invalid"), ("Content-Length", "999"), ("Connection", "keep-alive, X-Hop"),
                    ("X-Hop", "old-connection"), (":authority", "old.invalid"), ("Accept-Encoding", "gzip")]]
        item = parse_api_interface_har(encode(request(method="POST", headers=headers,
            cookies=[{"name": "session", "value": "synthetic-session"}],
            postData={"mimeType": "application/json;charset=UTF-8", "text": body})))[0]
        config = item["config"]
        self.assertEqual(config["body_mode"], "json")
        self.assertEqual(config["body_text"], body)
        self.assertEqual({h["key"]: h["value"] for h in config["headers"]},
                         {"Authorization": "Bearer synthetic", "X-Access-Token": "synthetic-token", "tenant-id": "synthetic-tenant",
                          "Content-Type": "application/json;charset=UTF-8", "Cookie": "session=synthetic-session"})

    def test_cookie_header_is_not_duplicated(self):
        config = parse_api_interface_har(encode(request(headers=[{"name": "Cookie", "value": "from=header"}],
            cookies=[{"name": "from", "value": "array"}])))[0]["config"]
        self.assertEqual(config["headers"], [{"key": "Cookie", "value": "from=header", "enabled": True}])

    def test_form_xml_text_and_raw_multipart_bodies(self):
        raw_multipart = '--fixture\r\nContent-Disposition: form-data; name="field"\r\n\r\nvalue\r\n--fixture--\r\n'
        for mime_type, text, mode in [("application/x-www-form-urlencoded", "tag=one&tag=two&empty=", "form"),
                                       ("application/problem+json", '{"detail":"fixture"}', "json"),
                                       ("application/soap+xml", "<root />", "xml"),
                                       ("text/plain", "hello", "text"),
                                       ("multipart/form-data; boundary=fixture", raw_multipart, "text")]:
            with self.subTest(mime_type=mime_type):
                config = parse_api_interface_har(encode(request(method="POST", postData={"mimeType": mime_type, "text": text})))[0]["config"]
                self.assertEqual(config["body_mode"], mode)
                if mode == "form":
                    self.assertEqual([(f["key"], f["value"]) for f in config["form"]], [("tag", "one"), ("tag", "two"), ("empty", "")])
                else:
                    self.assertEqual(config["body_text"], text)
                    self.assertEqual(config["headers"][0]["value"], mime_type)

    def test_form_parameter_exports_and_missing_file_content(self):
        fields = [{"name": "tag", "value": "one"}, {"name": "tag", "value": "two"}]
        for mime, mode in [("application/x-www-form-urlencoded", "form"), ("multipart/form-data", "multipart")]:
            with self.subTest(mime=mime):
                config = parse_api_interface_har(encode(request(method="POST", postData={"mimeType": mime, "params": fields})))[0]["config"]
                self.assertEqual(config["body_mode"], mode)
                self.assertEqual([field["value"] for field in config["form"]], ["one", "two"])
                if mode == "multipart":
                    self.assertFalse(any(h["key"].lower() == "content-type" for h in config["headers"]))
        with self.assertRaisesRegex(ValueError, "第 1 条请求.*文件内容"):
            parse_api_interface_har(encode(request(postData={"mimeType": "multipart/form-data", "params": [{"name": "file", "fileName": "fixture.pdf"}]})))

    def test_duplicate_requests_and_options_keep_capture_order(self):
        items = parse_api_interface_har(encode(request(), request(method="OPTIONS"), request()))
        self.assertEqual([item["entry"] for item in items], [1, 2, 3])
        self.assertEqual([item["method"] for item in items], ["GET", "OPTIONS", "GET"])
        self.assertTrue(all(item["name"] == EXAMPLE_PATH for item in items))

    def test_bad_files_and_request_shapes_produce_actionable_errors(self):
        for content, error in [("!", "编码无效"), ("", "为空"),
                               (base64.b64encode(b"not json").decode(), "有效 .har"),
                               (base64.b64encode(b"{}").decode(), "log.entries"),
                               (encode(), "没有可导入")]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                parse_api_interface_har(content)
        for bad_request in [None, request(url="file:///tmp/capture"), request(url="https://fixture.invalid:bad/"),
                            request(method=""), request(headers={}), request(postData={"text": {}})]:
            with self.subTest(request=bad_request), self.assertRaisesRegex(ValueError, "第 2 条请求"):
                parse_api_interface_har(encode(request(), bad_request))


class HarEndpointTests(unittest.TestCase):
    def setUp(self):
        self.saved = []
        def add(item):
            item.id = len(self.saved) + 1
            self.saved.append(item)
        self.db = SimpleNamespace(add=Mock(side_effect=add), commit=AsyncMock(), refresh=AsyncMock())
        async def memory_db():
            yield self.db
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_db] = memory_db
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_only_har_files_are_accepted(self):
        for filename in ["capture.csv", "capture.xlsx", "capture.xls", "capture.json", "capture.har.xlsx"]:
            with self.subTest(filename=filename):
                response = self.client.post("/api/interfaces/import-har", json={"filename": filename, "content_b64": encode(request())})
                self.assertEqual(response.status_code, 400)
                self.assertIn("仅支持", response.json()["detail"])
        self.assertEqual(self.client.post("/api/interfaces/import-har", json={"filename": "capture.HAR", "content_b64": encode(request())}).status_code, 200)

    def test_parsed_requests_can_be_saved_without_losing_configuration(self):
        body = '{"name":"synthetic"}'
        response = self.client.post("/api/interfaces/import-har", json={"filename": "capture.har", "content_b64": encode(
            request(method="POST", headers=[{"name": "X-Access-Token", "value": "synthetic"}],
                    postData={"mimeType": "application/json;charset=UTF-8", "text": body}), request())})
        self.assertEqual(response.status_code, 200, response.text)
        for item in response.json()["items"]:
            created = self.client.post("/api/interfaces", json=item)
            self.assertEqual(created.status_code, 201, created.text)
            self.assertEqual(created.json()["name"], EXAMPLE_PATH)
        self.assertEqual(len(self.saved), 2)
        self.assertEqual(self.saved[0].config["body_text"], body)
        self.assertEqual(self.saved[0].config["headers"][0]["value"], "synthetic")
        self.assertEqual(self.saved[0].config["params"][0]["value"], "1")
        self.assertEqual(self.db.commit.await_count, 2)

    def test_invalid_entries_are_rejected_before_importing(self):
        for bad_request in [request(method="TRACE"), request(url="https://fixture.invalid/" + "a" * 128),
                            request(url="invalid"), None]:
            with self.subTest(request=bad_request):
                response = self.client.post("/api/interfaces/import-har", json={"filename": "capture.har", "content_b64": encode(request(), bad_request)})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn("第 2 条请求", response.json()["detail"])
        self.assertEqual(self.saved, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
