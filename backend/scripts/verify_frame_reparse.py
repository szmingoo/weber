"""Isolated PostgreSQL/API regression checks. Never writes to real CAD services."""
import asyncio
import copy
import gzip
import hashlib
import importlib
import json
import secrets
import sys
import tempfile
import threading
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker
from kombu.exceptions import OperationalError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.main import app
from app.models import ClientReparseRun, FrameReparseRun, FrameUploadFile, FrameUploadTask, PlatformUser, TaskExecution, TestTask, TaskType
from app.services import comparison_environment as env
from app.services import client_reparse as http_service
from app.services import frame_reparse as service
from app.services.frame_upload_storage import ensure_frame_directories, resolve_file
from app.services.private_http import connect_host
from app.services.schedule_timing import shanghai_now


class Remote:
    def __init__(self):
        self.calls = []
        self.reset()

    def reset(self, *, existing=True, fail=None, polls=None, missing_resource=False, standards=None):
        self.calls.clear()
        self.route_sources = []
        self.fail = fail
        self.missing_resource = missing_resource
        self.pending_deletions = {}
        self.deleted_rows = {}
        self.verify_read_failed = False
        self.delete_started = set()
        self.first_delete_ids = {}
        self.flaky_lookups = {side: 2 for side in ("offline", "online")}
        self.reappeared = set()
        self.expected_bytes = CONTENT
        self.status_errors = {side: 0 for side in ("offline", "online")}
        self.presence_errors = {side: 0 for side in ("offline", "online")}
        self.rows = {}
        self.polls = {side: list(polls or [0, 40, 100]) for side in ("offline", "online")}
        for side in ("offline", "online"):
            standard = standards[side] if standards else "left-std" if side == "offline" else "right-std"
            self.rows[side] = {"standard": {"id": standard, "code": "manufacturerStandardLibrary", "name": side + " CAD"},
                "libraries": [{"id": side + "-old-library", "pid": standard, "code": "dwgProjectLibrary", "name": "old-library", "dwgProjectLibraryType": service.CAD_TYPE}] if existing else [],
                "templates": [{"id": side + "-old-frame", "pid": side + "-old-library", "code": "dwgTemplate", "name": "任务.关联图框"}] if existing else []}

    def request(self, source, method, url, body=None, **kwargs):
        parsed = urlparse(url)
        endpoint, query, side = parsed.path.rsplit("/", 1)[-1], parse_qs(parsed.query), source["side"]
        self.calls.append((side, method, endpoint, copy.deepcopy(body), query))
        if self.fail == (side, endpoint):
            raise service.ReparseError("remote fixture failure")
        if "/doFileBackend/" in parsed.path:
            if endpoint == "getFileBySHA1":
                raise AssertionError("Remote SHA1/cache lookup must never be used")
            elif endpoint == "getSignature":
                assert query["suffix"] == [".DWG"]
                result = {"uploadUrl": "https://files.example.test/signed", "fileOssPath": "root/new-original.dwg", "mime": "application/octet-stream"}
            elif endpoint == "insertFile":
                assert body["sha1"] == hashlib.sha1(self.expected_bytes).hexdigest()
                result = True
            else:
                raise AssertionError(endpoint)
            return {"code": 200, "data": result}
        assert query["currentApp"] == ["shanshe-enterprise"]
        rows = self.rows[side]
        if endpoint == "findByCondition":
            if "id" in body:
                if body["id"] == rows["standard"]["id"]:
                    result = [rows["standard"]]
                elif body["id"] == side + "-new-frame":
                    if self.presence_errors[side]:
                        self.presence_errors[side] -= 1
                        raise service.ReparseTransportError("fixture presence response lost")
                    result = [] if self.missing_resource and side == "online" else [{"id": side + "-new-frame"}]
                else:
                    pending = self.pending_deletions.get(side)
                    if pending:
                        pending["reads"] -= 1
                        if pending["reads"] <= 0:
                            rows["templates"] = [r for r in rows["templates"] if r["id"] not in pending["ids"]]
                            rows["libraries"] = [r for r in rows["libraries"] if r["id"] not in pending["ids"]]
                            del self.pending_deletions[side]
                    found = [r for r in rows["libraries"] + rows["templates"] if r["id"] == body["id"]]
                    result = [] if self.fail == (side, "delete_lookup_gap") and side in self.delete_started else found
            elif body.get("resourceCode") == "dwgProjectLibrary":
                if (self.fail == (side, "verify_read_lost") and side in self.delete_started
                        and not self.verify_read_failed):
                    self.verify_read_failed = True
                    raise service.ReparseTransportError("fixture verification response lost")
                if (self.fail == (side, "delete_lookup_flaky") and side in self.delete_started
                        and self.flaky_lookups[side] > 0):
                    self.flaky_lookups[side] -= 1
                    result = []  # catalog briefly hides a container that was never deleted
                else:
                    result = rows["libraries"]
            else:
                # Only the live library's own directory, never a standard-wide
                # recursive template query.
                assert body["resourceCode"] == "dwgTemplate" and "name" not in body
                assert not body.get("includeAllChildren")
                result = [r for r in rows["templates"] if r.get("pid") == body["pid"] and r.get("code") == "dwgTemplate"]
        elif endpoint == "deleteAllResourceByIds":
            self.delete_started.add(side)
            library_ids = sorted(row["id"] for row in rows["libraries"])
            assert method == "DELETE" and body["ids"] == query["ids"][0].split(",")
            assert kwargs.get("timeout") in (service.DELETE_REQUEST_SECONDS, service.DELETE_RETRY_SECONDS)
            if side not in self.first_delete_ids:
                self.first_delete_ids[side] = body["ids"]
                # UI-style deletion: only library container IDs, never template
                # IDs from a standard-wide recursive lookup.
                assert body["ids"] == library_ids, (body["ids"], library_ids)
            else:
                assert all(i in self.first_delete_ids[side] for i in body["ids"]), (body["ids"], self.first_delete_ids[side])
            if self.fail == (side, "delete_ambiguous_pending"):
                raise service.ReparseTransportError("fixture delete response missing; library still present")
            if (self.fail == (side, "delete_never_effective")
                    or self.fail == (side, "delete_lookup_flaky")
                    or (self.fail == (side, "old_reappears_stubborn") and side in self.reappeared)):
                return {"success": True, "code": 200, "result": "删除成功！"}
            if self.fail in ((side, "partial_delete"), (side, "retry_response_lost")):
                if len(body["ids"]) > 1:
                    kept = body["ids"][0]
                    rows["libraries"] = [r for r in rows["libraries"] if r["id"] == kept]
                    rows["templates"] = [r for r in rows["templates"] if r.get("pid") == kept]
                    return {"success": True, "code": 200, "result": "删除成功！"}
                if self.fail[1] == "retry_response_lost":
                    raise service.ReparseTransportError("fixture retry response missing")
            if self.fail in ((side, "delete_response_delayed"), (side, "delete_success_delayed")):
                self.pending_deletions[side] = {"ids": body["ids"], "reads": 3}
                if self.fail[1] == "delete_response_delayed":
                    raise service.ReparseTransportError("服务请求未收到明确响应，请核实实际结果")
                return {"success": True, "code": 200, "result": True}
            deleted_libraries = {row["id"] for row in rows["libraries"] if row["id"] in body["ids"]}
            self.deleted_rows[side] = [row for row in rows["templates"] if row.get("pid") in deleted_libraries]
            rows["libraries"] = [row for row in rows["libraries"] if row["id"] not in body["ids"]]
            rows["templates"] = [row for row in rows["templates"] if row.get("pid") not in deleted_libraries]
            if self.fail == (side, "new_frame_after_delete"):
                # An externally created library appearing between deletion and
                # upload must stop the run before the upload is submitted.
                rows["libraries"].append({"id": side + "-concurrent-library", "pid": rows["standard"]["id"],
                                          "code": "dwgProjectLibrary", "name": "外部新增图框库",
                                          "dwgProjectLibraryType": service.CAD_TYPE})
                rows["templates"].append({"id": side + "-concurrent-frame", "pid": side + "-concurrent-library",
                                          "code": "dwgTemplate", "name": "新增的其他图框"})
            if self.fail == (side, "delete_response_lost"):
                raise service.ReparseTransportError("服务请求未收到明确响应，请核实实际结果")
            result = True
        elif endpoint == "updateResourceById":
            assert method == "POST" and body["id"] == rows["standard"]["id"]
            assert body["properties"]["manufacturerStandardLibraryDwgType"] in ("", service.CAD_TYPE)
            rows["standard"]["dwg_type"] = body["properties"]["manufacturerStandardLibraryDwgType"]
            result = True
        elif endpoint == "saveResource":
            assert body["resourceCode"] == "dwgProjectLibrary" and body["pid"] == rows["standard"]["id"]
            assert body["properties"]["dwgProjectLibraryType"] == service.CAD_TYPE
            result = side + "-new-library"
            rows["libraries"] = [{"id": result, "pid": body["pid"], "code": "dwgProjectLibrary", "dwgProjectLibraryType": service.CAD_TYPE}]
        elif endpoint == "uploadDwgTemplate":
            library_id = rows["libraries"][0]["id"]
            assert method == "POST" and body["name"] == "任务.关联图框" and body["pid"] == library_id
            assert body["properties"] == {"dwgTemplateProjectId": library_id, "dwgTemplateFileAddress": "root/new-original.dwg", "dwgTemplateFirstEdit": True}
            result = side + "-new-frame"
            rows["templates"].append({"id": result, "pid": library_id, "code": "dwgTemplate", "name": body["name"]})
        elif endpoint == "getDwgTemplateConvertStatus":
            assert query["resourceId"] == [side + "-new-frame"] and query["dwgTemplateType"] == [service.CAD_TYPE]
            if self.status_errors[side]:
                self.status_errors[side] -= 1
                raise service.ReparseTransportError("fixture progress response lost")
            result = self.polls[side].pop(0) if self.polls[side] else 100
            if (result == 100 and self.fail in ((side, "old_reappears"), (side, "old_reappears_stubborn"))
                    and not any(r["id"] == side + "-old-library" for r in rows["libraries"])):
                # Simulate a rolled-back deletion: the library container and
                # its children reappear after the upload.
                self.reappeared.add(side)
                rows["libraries"].append({"id": side + "-old-library", "pid": rows["standard"]["id"],
                                          "code": "dwgProjectLibrary", "name": "old-library",
                                          "dwgProjectLibraryType": service.CAD_TYPE})
                rows["templates"].extend(self.deleted_rows.pop(side, []))
            if result == 100 and self.fail == (side, "new_frame_during_parse") and not any(r["id"] == "concurrent-frame" for r in rows["templates"]):
                rows["templates"].append({"id": "concurrent-frame", "pid": rows["libraries"][0]["id"], "code": "dwgTemplate", "name": "外部新增图框"})
        else:
            raise AssertionError(endpoint)
        return {"success": True, "code": 200, "result": copy.deepcopy(result)}


CONTENT = b"selected task original DWG bytes\x00\xff"
BASE = "/api/frame-upload"


async def main():
    schema = "qa_frame_reparse_" + secrets.token_hex(6)
    with sync_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    qa_engine = sync_engine.execution_options(schema_translate_map={None: schema})
    sessions = sessionmaker(qa_engine, expire_on_commit=False)
    async_sessions = async_sessionmaker(engine.execution_options(schema_translate_map={None: schema}), expire_on_commit=False)
    original = dict(app.dependency_overrides)
    async def qa_db():
        async with async_sessions() as session:
            yield session
    app.dependency_overrides[get_db] = qa_db
    remote = Remote()
    puts = []
    routed_calls = []
    def remote_transport(url, **kwargs):
        if kwargs["method"] == "PUT":
            assert gzip.decompress(kwargs["data"]) == remote.expected_bytes
            assert "X-Access-Token" not in kwargs["headers"]
            puts.append(url)
            return 200, None, b"", "fixture"
        assert "/designBackend/" in url
        hostname = urlparse(url).hostname
        peer = connect_host(hostname)
        if remote.route_sources:
            matches = [source for source in remote.route_sources if urlparse(source["api_base"]).hostname == hostname
                       and source["hosts"].get(hostname, hostname) == peer]
            assert len(matches) == 1, (hostname, peer)
            source = matches[0]
        else:
            source = {"side": "offline" if ".private." in url else "online"}
        side = source["side"]
        assert kwargs["headers"]["X-Access-Token"] == ("private-fixture" if ".private." in url else "public-fixture")
        routed_calls.append((side, kwargs["method"], urlparse(url).path.rsplit("/", 1)[-1], hostname, peer))
        body = json.loads(kwargs["data"]) if kwargs.get("data") else None
        result = remote.request(source, kwargs["method"], url, body, timeout=kwargs.get("timeout"))
        return 200, "application/json", json.dumps(result).encode(), "fixture"
    try:
        Base.metadata.create_all(qa_engine)
        with tempfile.TemporaryDirectory(prefix="frame-reparse-") as folder, \
             patch.object(settings, "frame_upload_dir", folder), \
             patch.object(settings, "offline_frame_standard_id", "left-std"), patch.object(settings, "online_frame_standard_id", "right-std"), \
             patch.object(settings, "offline_data_access_token", "private-fixture"), patch.object(settings, "online_data_access_token", "public-fixture"), \
             patch.object(service, "SyncSessionLocal", sessions), patch.object(env, "SyncSessionLocal", sessions), \
             patch.object(importlib.import_module("app.main"), "SessionLocal", async_sessions), \
             patch.object(service, "request_json", side_effect=remote.request), patch.object(service, "https_request", side_effect=remote_transport), patch.object(service.logger, "exception"), \
             patch.object(service.time, "sleep"), patch("app.workers.frame_reparse.reparse_frame_job.apply_async") as publish, \
             patch("app.workers.data_sync.catalog_sync_in_progress", return_value=False):
            ensure_frame_directories()
            path = resolve_file("cad/selected.DWG"); path.write_bytes(CONTENT)
            now = shanghai_now()
            with sessions() as db:
                user = PlatformUser(username="FrameParse" + secrets.token_hex(4), phone="138" + f"{secrets.randbelow(100000000):08d}", password_hash="unused", role="admin", created_at=now)
                file = FrameUploadFile(name="任务.关联图框.DWG", frame_type="cad", stored_path="cad/selected.DWG", size=len(CONTENT), created_at=now)
                db.add_all([user, file]); db.flush()
                task = FrameUploadTask(name="reparse fixture", task_type="cad", file_id=file.id, created_at=now, updated_at=now)
                db.add(task); db.commit(); task_id, file_id = task.id, file.id
                cookie = f"{settings.auth_cookie_name}={issue_session(user.username)}"
            transport = httpx.ASGITransport(app)
            async with httpx.AsyncClient(transport=transport, base_url="http://local", headers={"Cookie": cookie}) as client:
                async def start():
                    preview = await client.get(f"{BASE}/tasks/{task_id}/reparse/preview")
                    assert preview.status_code == 200, preview.text
                    plan = preview.json()
                    payload = {key: plan[key] for key in ("version", "environment", "revision", "plan_key")}
                    response = await client.post(f"{BASE}/tasks/{task_id}/reparse/runs", json=payload)
                    assert response.status_code == 202, response.text
                    return response.json(), payload

                with sessions() as db:
                    model_parse = ClientReparseRun(created_by=user.username, status="running", source_configs=[], created_at=now, heartbeat_at=now)
                    model_task = TestTask(name="independent-model-compare", type=TaskType.DATA_UPLOAD, sub_type="client", status=1,
                        config={}, created_at=now, updated_at=now)
                    db.add_all([model_parse, model_task]); db.flush()
                    model_execution = TaskExecution(task_id=model_task.id, phase="queued", execution_time=now)
                    db.add(model_execution); db.commit()
                    model_parse_id, model_task_id, model_execution_id = model_parse.id, model_task.id, model_execution.id
                expected_ids, expected_templates = {}, {}
                for side, rows in remote.rows.items():
                    rows["templates"].extend([
                        {"id": side + "-other-frame", "pid": side + "-old-library", "code": "dwgTemplate", "name": "东风股份-20240131"},
                        {"id": side + "-duplicate-frame", "pid": side + "-old-library", "code": "dwgTemplate", "name": "东风股份-20240131_1"},
                    ])
                    expected_templates[side] = sorted(row["id"] for row in rows["templates"])
                    expected_ids[side] = [rows["libraries"][0]["id"]]
                created, payload = await start()
                assert created["status"] == "queued"
                assert all(item["existing_ids"] == expected_templates[item["side"]] and len(item["existing_names"]) == 3
                           for item in created["items"])
                with sessions() as db:
                    assert all("token" not in source for source in db.get(FrameReparseRun, created["id"]).source_configs)
                    assert db.get(ClientReparseRun, model_parse_id).status == "running"
                    assert db.get(TaskExecution, model_execution_id).phase == "queued"
                    db.delete(db.get(TaskExecution, model_execution_id)); db.delete(db.get(TestTask, model_task_id))
                    db.delete(db.get(ClientReparseRun, model_parse_id)); db.commit()
                print("PASS frame reparse can start while model reparse/comparison is active and uses the independent frame queue")
                publish.assert_called_once_with(args=[created["id"]], queue="frame_testing", retry=False)
                assert not any(call[1] == "DELETE" for call in remote.calls)
                assert (await client.post(f"{BASE}/tasks/{task_id}/reparse/runs", json=payload)).status_code == 409
                value = env.environment_view()
                rejected = await client.put("/api/project-config/comparison-environments/selection", json={"selected_ids": ["test", "pre89"], "version": value["version"]})
                assert rejected.status_code == 409
                assert (await client.delete(f"/api/project-config/frame-data/{file_id}")).status_code == 409
                assert (await client.put(f"{BASE}/tasks/{task_id}", json={"name": "edited", "file_id": file_id, "version": 2})).status_code == 409
                service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed" and all(item["percent"] == 100 for item in result["items"])
                assert all(item["file_uploaded"] and item["file_sha1"] == hashlib.sha1(CONTENT).hexdigest() for item in result["items"])
                assert all(item["deleted_ids"] == expected_ids[item["side"]] and item["delete_succeeded"] for item in result["items"])
                assert all([row["id"] for row in rows["templates"]] == [side + "-new-frame"] for side, rows in remote.rows.items())
                for side in ("offline", "online"):
                    endpoints = [call[2] for call in remote.calls if call[0] == side]
                    assert endpoints.index("getSignature") < endpoints.index("insertFile") < endpoints.index("deleteAllResourceByIds") < endpoints.index("saveResource") < endpoints.index("uploadDwgTemplate") < endpoints.index("getDwgTemplateConvertStatus")
                    assert [call[3]["properties"]["manufacturerStandardLibraryDwgType"] for call in remote.calls
                            if call[0] == side and call[2] == "updateResourceById"] == ["", service.CAD_TYPE]
                count = len(remote.calls); service.execute_run(created["id"]); assert len(remote.calls) == count
                with sessions() as db:
                    task = db.get(FrameUploadTask, task_id)
                    assert task.parse_status == "completed" and task.status == 0
                assert (await client.get(f"{BASE}/tasks/{task_id}/reparse/latest")).json()["id"] == created["id"]
                print("PASS both environments: preview and delete ALL template names/versions before upload, progress 0/40/100, duplicate job delivery, permissions and active locks")

                async def check_environment_routing():
                    config_url = "/api/project-config/comparison-environments"
                    value = env.environment_view()
                    added = await client.post(config_url, json={"name": "自定义图框验证环境", "source": "public",
                        "hosts": "192.0.2.89 api.designorder.cn dtf.designorder.cn", "version": value["version"]})
                    assert added.status_code == 201, added.text
                    custom_id = added.json()["items"][-1]["id"]
                    with patch.object(service, "request_json", http_service.request_json), \
                         patch.object(http_service, "https_request", side_effect=remote_transport):
                        for ids in (["test", "pre89"], ["test", "pre223"], ["test", "production"],
                                    ["pre89", "test"], ["pre89", "production"], ["production", "pre89"], [custom_id, "test"]):
                            chosen = await client.put(config_url + "/selection", json={"selected_ids": ids, "version": env.environment_view()["version"]})
                            assert chosen.status_code == 200, chosen.text
                            sources = env.sources()
                            standards = {source["side"]: "left-std" if ".private." in source["api_base"] else "right-std" for source in sources}
                            remote.reset(standards=standards); remote.route_sources = sources; routed_calls.clear()
                            created, _payload = await start()
                            with sessions() as db:
                                captured = copy.deepcopy(db.get(FrameReparseRun, created["id"]).source_configs)
                            assert [source["environment_id"] for source in captured] == ids
                            for actual, expected in zip(captured, sources):
                                assert all(actual[key] == expected[key] for key in ("label", "hosts", "api_base", "environment_id"))
                                assert actual["standard_id"] == standards[actual["side"]] and "token" not in actual
                                assert actual["credential_side"] == ("offline" if ".private." in expected["api_base"] else "online")
                            service.execute_run(created["id"])
                            result = service.run_view(run_id=created["id"])
                            assert result["status"] == "completed" and all(item["delete_succeeded"] for item in result["items"]), result
                            for source in sources:
                                hostname = urlparse(source["api_base"]).hostname
                                peer = source["hosts"].get(hostname, hostname)
                                for method, endpoint in (("DELETE", "deleteAllResourceByIds"), ("POST", "uploadDwgTemplate"), ("GET", "getDwgTemplateConvertStatus")):
                                    assert (source["side"], method, endpoint, hostname, peer) in routed_calls
                        print("PASS frame deletion/upload/parsing follows applied settings: pre89, pre223, production, public/public, reversed and custom environments use their own Hosts and credentials")

                        # A confirmation opened before switching environments cannot run against the old pair.
                        plan = (await client.get(f"{BASE}/tasks/{task_id}/reparse/preview")).json()
                        chosen = await client.put(config_url + "/selection", json={"selected_ids": ["test", "pre223"], "version": env.environment_view()["version"]})
                        assert chosen.status_code == 200, chosen.text
                        remote.reset(); remote.route_sources = env.sources(); routed_calls.clear()
                        stale = await client.post(f"{BASE}/tasks/{task_id}/reparse/runs", json={key: plan[key] for key in ("version", "environment", "revision", "plan_key")})
                        assert stale.status_code == 409, stale.text
                        assert not any(call[1] == "DELETE" or call[2] == "uploadDwgTemplate" for call in remote.calls)
                        print("PASS switching applied environments invalidates the old frame confirmation before any deletion/upload")
                    restored = await client.put(config_url + "/selection", json={"selected_ids": ["test", "production"], "version": env.environment_view()["version"]})
                    assert restored.status_code == 200, restored.text

                await check_environment_routing()

                async def check_parallel_execution():
                    inspect = service.inspect_target
                    upload = service.stage_file
                    business = service.business
                    progress = service._progress
                    for slow_phase in ("directory", "original_upload", "parsing"):
                        remote.reset()
                        created, _payload = await start()
                        slow_started = threading.Event()
                        fast_completed = threading.Event()
                        held_directory = False
                        events = []

                        def wait_for_fast():
                            slow_started.set()
                            assert fast_completed.wait(10), "The other environment was blocked by " + slow_phase

                        def inspect_with_delay(source, filename):
                            nonlocal held_directory
                            if slow_phase == "directory":
                                if source["side"] == "offline" and not held_directory:
                                    held_directory = True
                                    wait_for_fast()
                                elif source["side"] == "online":
                                    assert slow_started.wait(10)
                            return inspect(source, filename)

                        def upload_with_delay(source, file, data):
                            if slow_phase == "original_upload":
                                if source["side"] == "offline":
                                    wait_for_fast()
                                else:
                                    assert slow_started.wait(10)
                            return upload(source, file, data)

                        def business_with_delay(source, method, path, body=None, **query):
                            if slow_phase == "parsing" and path.endswith("getDwgTemplateConvertStatus"):
                                if source["side"] == "offline":
                                    wait_for_fast()
                                else:
                                    assert slow_started.wait(10)
                            return business(source, method, path, body, **query)

                        def record_progress(run_id, side, **changes):
                            progress(run_id, side, **changes)
                            events.append((side, changes.get("stage"), changes.get("file_uploaded")))
                            if side == "online" and changes.get("stage") == "completed":
                                fast_completed.set()

                        with patch.object(service, "inspect_target", side_effect=inspect_with_delay), \
                             patch.object(service, "stage_file", side_effect=upload_with_delay), \
                             patch.object(service, "business", side_effect=business_with_delay), \
                             patch.object(service, "_progress", side_effect=record_progress):
                            service.execute_run(created["id"])
                        result = service.run_view(run_id=created["id"])
                        assert result["status"] == "completed" and slow_started.is_set() and fast_completed.is_set(), result
                        assert events.index(("online", "completed", None)) < events.index(("offline", "completed", None))
                        if slow_phase != "parsing":
                            assert events.index(("online", "completed", None)) < events.index(("offline", None, True))
                    print("PASS each environment completes its full pipeline while the other is still checking its directory, preparing its original upload, or waiting for parsing")

                await check_parallel_execution()

                remote.reset(existing=False); puts.clear()
                created, _payload = await start()
                service.execute_run(created["id"])
                assert service.run_view(run_id=created["id"])["status"] == "completed" and len(puts) == 2
                assert not any(call[1] == "DELETE" for call in remote.calls)
                print("PASS absent library skips deletion; each environment receives exact gzip bytes and a locally calculated SHA1")

                remote.reset()
                for rows in remote.rows.values():
                    rows["templates"] = []
                created, _payload = await start(); service.execute_run(created["id"])
                assert service.run_view(run_id=created["id"])["status"] == "completed"
                assert sum(call[2] == "deleteAllResourceByIds" for call in remote.calls) == 2
                assert sum(call[2] == "saveResource" for call in remote.calls) == 2
                assert sum(call[2] == "uploadDwgTemplate" for call in remote.calls) == 2
                assert not any(call[2] == "getFileBySHA1" for call in remote.calls)
                print("PASS an existing but empty library is still deleted and recreated like the UI button; every run uploads original bytes and submits fresh frame parsing without cache lookup")

                remote.reset(fail=("online", "delete_response_lost"))
                created, _payload = await start(); service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed", result
                assert sum(c[0] == "online" and c[1] == "DELETE" for c in remote.calls) == 1
                calls = [c for c in remote.calls if c[0] == "online"]
                delete_at = next(i for i, c in enumerate(calls) if c[1] == "DELETE")
                save_at = next(i for i, c in enumerate(calls) if c[2] == "saveResource")
                checks = [c for c in calls[delete_at + 1:save_at] if c[2] == "findByCondition"]
                assert checks and all(c[3].get("resourceCode") == "dwgProjectLibrary" and c[3].get("pid")
                                      and not c[3].get("force") for c in checks), checks
                assert len(checks) >= service.DELETE_VERIFY_STREAK, checks
                assert not any(c[3].get("id") == "online-old-library" for c in checks)
                online_item = next(item for item in result["items"] if item["side"] == "online")
                assert online_item["delete_succeeded"] and online_item["remaining_delete_ids"] == []
                assert online_item.get("delete_verify_streak") == service.DELETE_VERIFY_STREAK, online_item
                print("PASS a lost DELETE response needs a streak of ordinary library lookups before rebuilding; a single empty lookup is never trusted")

                # A prior failed run may leave several library containers behind;
                # a new reparse must still work and delete every container by ID.
                remote.reset()
                rows = remote.rows["online"]
                rows["libraries"].append({"id": "online-extra-library", "pid": rows["standard"]["id"],
                                          "code": "dwgProjectLibrary", "name": "残留图框库",
                                          "dwgProjectLibraryType": service.CAD_TYPE})
                rows["templates"].append({"id": "online-extra-frame", "pid": "online-extra-library",
                                          "code": "dwgTemplate", "name": "残留图框"})
                created, _payload = await start(); service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed", result
                first_delete = next(c for c in remote.calls if c[0] == "online" and c[1] == "DELETE")
                assert first_delete[3]["ids"] == ["online-extra-library", "online-old-library"], first_delete[3]
                assert sum(c[0] == "online" and c[2] == "saveResource" for c in remote.calls) == 1
                assert sum(c[0] == "online" and c[2] == "uploadDwgTemplate" for c in remote.calls) == 1
                assert [r["id"] for r in remote.rows["online"]["templates"]] == ["online-new-frame"]
                print("PASS leftover library containers from an earlier failed run are all deleted by the UI endpoint; one new library is rebuilt and parsed")

                # After 100% the old containers are rechecked: a targeted resend
                # must remove a resurrected library before the side may complete.
                for failure in ("old_reappears", "new_frame_during_parse", "old_reappears_stubborn"):
                    remote.reset(fail=("online", failure))
                    created, _payload = await start(); service.execute_run(created["id"])
                    result = service.run_view(run_id=created["id"])
                    deletes = [c[3]["ids"] for c in remote.calls if c[0] == "online" and c[1] == "DELETE"]
                    assert sum(c[0] == "online" and c[2] == "uploadDwgTemplate" for c in remote.calls) == 1
                    assert sum(c[0] == "online" and c[2] == "saveResource" for c in remote.calls) == 1
                    online_item = next(item for item in result["items"] if item["side"] == "online")
                    if failure == "new_frame_during_parse":
                        assert result["status"] == "completed", result
                        assert deletes == [["online-old-library"]], deletes
                        assert next(t for t in (await client.get(BASE + "/tasks")).json()["items"] if t["id"] == task_id)["parse_status"] == "completed"
                    elif failure == "old_reappears":
                        assert result["status"] == "completed", result
                        assert deletes == [["online-old-library"], ["online-old-library"]], deletes
                        assert online_item["post_parse_verified"] is True, online_item
                        assert online_item["post_parse_remaining_delete_ids"] == [], online_item
                    else:
                        assert result["status"] == "failed", (failure, result)
                        assert online_item["stage"] == "failed" and "重新解析完成后仍然存在" in online_item["error"], online_item
                        assert online_item["post_parse_remaining_delete_ids"] == ["online-old-library"], online_item
                        assert deletes == [["online-old-library"], ["online-old-library"]], deletes
                        assert next(item for item in result["items"] if item["side"] == "offline")["stage"] == "completed"
                        remote.reset()
                        again, _again_payload = await start()
                        service.execute_run(again["id"])
                        assert service.run_view(run_id=again["id"])["status"] == "completed"
                print("PASS a resurrected old library is rechecked after 100%: targeted resend succeeds, or the side fails explicitly without a second rebuild; the next reparse still starts")

                # A partial cascade: keep verifying, then resend only the ID that
                # is still rendered on the standard page.
                remote.reset(fail=("online", "partial_delete"))
                rows = remote.rows["online"]
                rows["libraries"].append({"id": "online-extra-library", "pid": rows["standard"]["id"],
                                          "code": "dwgProjectLibrary", "name": "残留图框库",
                                          "dwgProjectLibraryType": service.CAD_TYPE})
                rows["templates"].append({"id": "online-extra-frame", "pid": "online-extra-library",
                                          "code": "dwgTemplate", "name": "残留图框"})
                created, _payload = await start(); service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed", result
                deletes = [c[3]["ids"] for c in remote.calls if c[0] == "online" and c[1] == "DELETE"]
                assert deletes == [["online-extra-library", "online-old-library"], ["online-extra-library"]], deletes
                assert sum(c[0] == "online" and c[2] == "saveResource" for c in remote.calls) == 1
                assert sum(c[0] == "online" and c[2] == "uploadDwgTemplate" for c in remote.calls) == 1
                assert [r["id"] for r in remote.rows["online"]["templates"]] == ["online-new-frame"]
                print("PASS a partial cascade is verified repeatedly and only the surviving library ID is resent; one library is rebuilt")

                # Several verification reads are allowed within one attempt: a
                # lost lookup is neither "already deleted" nor a hard failure.
                remote.reset(fail=("online", "verify_read_lost"))
                created, _payload = await start(); service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed", result
                assert sum(c[0] == "online" and c[1] == "DELETE" for c in remote.calls) == 1
                calls = [c for c in remote.calls if c[0] == "online"]
                delete_at = next(i for i, c in enumerate(calls) if c[1] == "DELETE")
                save_at = next(i for i, c in enumerate(calls) if c[2] == "saveResource")
                checks = [c for c in calls[delete_at + 1:save_at] if c[2] == "findByCondition"
                          and c[3] and c[3].get("resourceCode") == "dwgProjectLibrary"]
                assert len(checks) >= 2, checks
                print("PASS repeated verification reads recover from a lost lookup without resending the delete")

                # A flaky catalog that briefly hides a container which was never
                # deleted must not be mistaken for a successful UI deletion.
                remote.reset(fail=("online", "delete_lookup_flaky"))
                created, _payload = await start(); service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "failed", result
                online_item = next(item for item in result["items"] if item["side"] == "online")
                assert online_item["stage"] == "failed" and "仍存在" in online_item["error"], online_item
                assert sum(c[0] == "online" and c[1] == "DELETE" for c in remote.calls) == service.DELETE_MAX_ATTEMPTS
                checks = [c for c in remote.calls if c[0] == "online" and c[2] == "findByCondition"
                          and c[3] and c[3].get("resourceCode") == "dwgProjectLibrary"]
                assert len(checks) >= service.DELETE_VERIFY_ROUNDS, checks
                assert not any(c[0] == "online" and c[2] in ("saveResource", "uploadDwgTemplate", "updateResourceById")
                               for c in remote.calls)
                print("PASS a catalog that briefly hides an undeleted library is never trusted; deletion is resent, then fails without rebuilding or uploading")

                # A deletion that never takes effect: retry, then stop that side
                # before rebuilding so a second library is never accumulated.
                for failure in ("delete_never_effective", "delete_ambiguous_pending"):
                    remote.reset(fail=("online", failure))
                    created, _payload = await start(); service.execute_run(created["id"])
                    result = service.run_view(run_id=created["id"])
                    assert result["status"] == "failed", (failure, result)
                    online_item = next(item for item in result["items"] if item["side"] == "online")
                    assert online_item["stage"] == "failed" and "仍存在" in online_item["error"], online_item
                    assert online_item["remaining_delete_ids"], online_item
                    assert next(item for item in result["items"] if item["side"] == "offline")["stage"] == "completed"
                    assert sum(c[0] == "online" and c[1] == "DELETE" for c in remote.calls) == service.DELETE_MAX_ATTEMPTS, failure
                    assert not any(c[0] == "online" and c[2] in ("saveResource", "uploadDwgTemplate", "updateResourceById")
                                   for c in remote.calls), failure
                    remote.reset()
                    again, _again_payload = await start()
                    assert again["status"] == "queued"
                    service.execute_run(again["id"])
                    assert service.run_view(run_id=again["id"])["status"] == "completed"
                print("PASS a deletion that never takes effect is retried, then fails without rebuilding/uploading; the next reparse still starts")

                remote.reset(); remote.status_errors["online"] = 2; remote.presence_errors["online"] = 2
                created, _payload = await start(); service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed", result
                assert sum(c[0] == "online" and c[2] == "uploadDwgTemplate" for c in remote.calls) == 1
                print("PASS transient progress/presence timeouts retain parsing status and retry reads without repeating upload")

                for failure in (OperationalError("connection reset"), RuntimeError("Acquire on closed pool")):
                    remote.reset(existing=False)
                    publish.side_effect = [failure, None]
                    with patch("app.workers.celery_app._drop_broker_connections") as reconnect:
                        created, _payload = await start()
                    reconnect.assert_called_once()
                    publish.side_effect = None
                    service.execute_run(created["id"])
                    assert service.run_view(run_id=created["id"])["status"] == "completed"
                    assert sum(call[2] == "uploadDwgTemplate" for call in remote.calls) == 2
                print("PASS stale broker connection/closed producer pool reconnects and publishes the same run; both environments upload")

                remote.reset()
                for side, rows in remote.rows.items():
                    rows["templates"] = [
                        {"id": side + "-other", "pid": side + "-old-library", "code": "dwgTemplate", "name": "完全不同的图框"},
                        {"id": side + "-foreign", "pid": side + "-other-standard-library", "code": "dwgTemplate", "name": "其他标准的图框", "scope": "other-standard"},
                        {"id": side + "-other-resource", "pid": side + "-old-library", "code": "otherResource", "name": "其他类型资源"},
                    ]
                created, _payload = await start(); service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed", result
                assert all(item["existing_ids"] == [item["side"] + "-other"] for item in result["items"])
                assert all(item["deleted_ids"] == [item["side"] + "-old-library"] for item in result["items"])
                # Deleting the library container cascades to every child; only a
                # template belonging to another standard survives.
                assert all({row["id"] for row in rows["templates"]} == {side + "-foreign", side + "-new-frame"}
                           for side, rows in remote.rows.items())
                print("PASS the whole library is deleted by its container ID for templates of any filename; other standards are preserved and one library is rebuilt")

                remote.reset(fail=("online", "new_frame_after_delete"))
                created, _payload = await start(); service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed", result
                assert sum(call[0] == "online" and call[2] == "uploadDwgTemplate" for call in remote.calls) == 1
                assert sum(call[0] == "online" and call[1] == "DELETE" for call in remote.calls) == 1
                print("PASS external records appearing after the UI deletion do not fail this run; the next reparse picks them up")

                remote.reset(existing=False)
                for side, rows in remote.rows.items():
                    rows["templates"] = [{"id": side + "-orphan", "pid": side + "-deleted-library", "code": "dwgTemplate", "name": "任务.关联图框"}]
                created, _payload = await start(); service.execute_run(created["id"])
                assert service.run_view(run_id=created["id"])["status"] == "completed"
                assert not any(call[1] == "DELETE" for call in remote.calls)
                assert sum(call[2] == "uploadDwgTemplate" for call in remote.calls) == 2
                assert all(any(row["id"] == side + "-orphan" for row in rows["templates"]) for side, rows in remote.rows.items())
                print("PASS orphan records left by earlier failed runs are ignored without recursive lookup; a new reparse still uploads successfully")

                for removed_sides, remove_library in ((("offline", "online"), True), (("offline",), True), (("online",), False)):
                    remote.reset(); created, _payload = await start()
                    for side in removed_sides:
                        remote.rows[side]["templates"] = []
                        if remove_library:
                            remote.rows[side]["libraries"] = []
                    service.execute_run(created["id"])
                    assert service.run_view(run_id=created["id"])["status"] == "completed"
                    if remove_library:
                        assert not any(call[0] in removed_sides and call[1] == "DELETE" for call in remote.calls)
                    else:
                        assert sum(call[0] in removed_sides and call[1] == "DELETE" for call in remote.calls) == len(removed_sides)
                    assert sum(call[2] == "uploadDwgTemplate" for call in remote.calls) == 2
                print("PASS manual deletion of one/both libraries while queued falls through to upload; a surviving empty library is still replaced")

                remote.reset(existing=False, polls=[0, 0, 0], missing_resource=True)
                created, _payload = await start()
                with patch.object(service, "PRESENCE_CHECK_SECONDS", 0):
                    service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "failed" and "已被外部删除" in result["error"], result
                assert sum(call[2] == "uploadDwgTemplate" for call in remote.calls) == 2
                print("PASS deletion during parsing stops waiting on the original resource; manual replacement is never adopted or uploaded again")

                remote.reset(existing=False, polls=[100], missing_resource=True)
                created, _payload = await start(); service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "failed" and "已被外部删除" in result["error"], result
                print("PASS cached 100 percent for a deleted resource cannot mark parsing complete")

                for failure in (("online", "getSignature"), ("offline", "deleteAllResourceByIds"), ("online", "uploadDwgTemplate")):
                    remote.reset(fail=failure)
                    created, _payload = await start()
                    service.execute_run(created["id"])
                    result = service.run_view(run_id=created["id"])
                    assert result["status"] == "failed", result
                    listed = (await client.get(f"{BASE}/tasks")).json()["items"]
                    assert next(task for task in listed if task["id"] == task_id)["parse_status"] == "failed"
                    failed_side = failure[0]
                    assert next(item for item in result["items"] if item["side"] != failed_side)["stage"] == "completed", result
                    if failure[1] == "getSignature":
                        assert not any(call[0] == failed_side and call[1] == "DELETE" for call in remote.calls)
                    if failure[1] == "deleteAllResourceByIds":
                        assert not any(call[0] == "offline" and call[2] == "uploadDwgTemplate" for call in remote.calls)
                        assert sum(call[0] == "offline" and call[1] == "DELETE" for call in remote.calls) == 1
                remote.reset(polls=[-1]); created, _payload = await start(); service.execute_run(created["id"])
                assert service.run_view(run_id=created["id"])["status"] == "failed"
                listed = (await client.get(f"{BASE}/tasks")).json()["items"]
                assert next(task for task in listed if task["id"] == task_id)["parse_status"] == "failed"
                print("PASS task-list parse status is failed for explicit deletion errors, preparation/upload errors, and negative conversion results")
                print("PASS preparation/deletion/upload failures stop only the affected environment; the other completes; failed preparation never deletes that side")

                # Nothing found after the preview may refuse a new reparse: the
                # live directory is re-read and every container it shows is
                # deleted, whatever changed in between.
                remote.reset(); created, _payload = await start()
                remote.rows["online"]["templates"].append({"id": "concurrent-change", "pid": "online-old-library", "code": "dwgTemplate", "name": "新增的不同名称图框"})
                service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed", result
                assert sum(c[0] == "online" and c[1] == "DELETE" for c in remote.calls) >= 1
                print("PASS a template added after preview is deleted with its container; page changes never block the reparse")

                remote.reset(); created, _payload = await start()
                puts.clear(); path.write_bytes(CONTENT[::-1]); remote.expected_bytes = CONTENT[::-1]
                service.execute_run(created["id"])
                assert service.run_view(run_id=created["id"])["status"] == "completed"
                assert any(c[1] == "DELETE" for c in remote.calls) and len(puts) == 2
                path.write_bytes(CONTENT)
                print("PASS local bytes edited after preview are re-signed and uploaded instead of refusing the reparse")

                # The 89 failure: two leftover containers whose directory order
                # flaps between reads must still produce one complete deletion.
                remote.reset()
                rows = remote.rows["online"]
                rows["libraries"].append({"id": "online-extra-library", "pid": rows["standard"]["id"],
                                          "code": "dwgProjectLibrary", "name": "残留图框库",
                                          "dwgProjectLibraryType": service.CAD_TYPE})
                rows["templates"].append({"id": "online-extra-frame", "pid": "online-extra-library",
                                          "code": "dwgTemplate", "name": "残留图框"})
                directory, flips = service.catalog, {"n": 0}
                def flapping_directory(source, body, **kwargs):
                    found = directory(source, body, **kwargs)
                    if source["side"] == "online" and body.get("resourceCode") == "dwgProjectLibrary":
                        flips["n"] += 1
                        if flips["n"] % 2:
                            found = list(reversed(found))
                    return found
                with patch.object(service, "catalog", side_effect=flapping_directory):
                    created, _payload = await start()
                    service.execute_run(created["id"])
                result = service.run_view(run_id=created["id"])
                assert result["status"] == "completed", result
                assert flips["n"] >= 3
                first_delete = next(c for c in remote.calls if c[0] == "online" and c[1] == "DELETE")
                assert first_delete[3]["ids"] == ["online-extra-library", "online-old-library"], first_delete[3]
                print("PASS flapping multi-library directory order never invalidates a run; all containers are deleted")

                # A stalled/active earlier run is superseded, never a blocker.
                remote.reset()
                live, _payload = await start()
                with sessions() as db:
                    stalled = db.get(FrameReparseRun, live["id"])
                    stalled.status, stalled.heartbeat_at = "running", shanghai_now()
                    db.commit()
                assert (await client.get(f"{BASE}/tasks/{task_id}/reparse/preview")).status_code == 200
                plan = (await client.get(f"{BASE}/tasks/{task_id}/reparse/preview")).json()
                response = await client.post(f"{BASE}/tasks/{task_id}/reparse/runs", json={k: plan[k] for k in ("version", "environment", "revision", "plan_key")})
                assert response.status_code == 202, response.text
                with sessions() as db:
                    assert db.get(FrameReparseRun, live["id"]).status == "cancelled"
                service.execute_run(response.json()["id"])
                assert service.run_view(run_id=response.json()["id"])["status"] == "completed"
                print("PASS a stalled/active earlier run is superseded; the next reparse always starts")

                remote.reset()
                plan = (await client.get(f"{BASE}/tasks/{task_id}/reparse/preview")).json()
                for rows in remote.rows.values():
                    rows["libraries"], rows["templates"] = [], []
                response = await client.post(f"{BASE}/tasks/{task_id}/reparse/runs", json={k: plan[k] for k in ("version", "environment", "revision", "plan_key")})
                assert response.status_code == 202, response.text
                service.execute_run(response.json()["id"])
                assert service.run_view(run_id=response.json()["id"])["status"] == "completed"
                assert not any(call[1] == "DELETE" for call in remote.calls)
                print("PASS manual deletion after preview still uploads both sides; a changed page or local bytes never blocks the reparse")

                # Whatever a previous run left behind (failed, interrupted, or
                # stale cached task flags), the next reparse must always start.
                remote.reset()
                first, _payload = await start(); service.execute_run(first["id"])
                with sessions() as db:
                    stale = db.get(FrameReparseRun, first["id"])
                    stale.status, stale.heartbeat_at = "running", shanghai_now() - timedelta(hours=1)
                    task = db.get(FrameUploadTask, task_id)
                    task.parse_status, task.status = "queued", 1
                    db.commit()
                remote.reset()
                again, _again_payload = await start()
                assert again["status"] == "queued"
                with sessions() as db:
                    assert db.get(FrameReparseRun, first["id"]).status == "failed"
                    assert db.get(FrameUploadTask, task_id).status == 0
                service.execute_run(again["id"])
                again_result = service.run_view(run_id=again["id"])
                assert again_result["status"] == "completed", again_result
                print("PASS any earlier failure or interrupted run is recovered on preview; the next reparse always starts")

                remote.reset(); created, _payload = await start()
                with sessions() as db:
                    run = db.get(FrameReparseRun, created["id"]); run.created_at = now - timedelta(hours=1); db.commit()
                assert service.run_view(run_id=created["id"])["status"] == "failed"
                count = len(remote.calls); service.execute_run(created["id"]); assert len(remote.calls) == count
                with patch("app.workers.frame_reparse.reparse_frame_job.apply_async", side_effect=RuntimeError("unavailable")):
                    plan = (await client.get(f"{BASE}/tasks/{task_id}/reparse/preview")).json()
                    response = await client.post(f"{BASE}/tasks/{task_id}/reparse/runs", json={k: plan[k] for k in ("version", "environment", "revision", "plan_key")})
                    assert response.status_code == 409
                assert not any(call[1] == "DELETE" for call in remote.calls)
                path.unlink()
                assert (await client.get(f"{BASE}/tasks/{task_id}/reparse/preview")).status_code == 400
                path.write_bytes(CONTENT)
                with sessions() as db:
                    task = db.get(FrameUploadTask, task_id); task.task_type = "catia"; db.commit()
                assert (await client.get(f"{BASE}/tasks/{task_id}/reparse/preview")).status_code == 400
                assert (await client.get(f"{BASE}/reparse/runs/9999999")).status_code == 404
                first = await client.get(f"{BASE}/tasks/{task_id}/reparse/history?page=1&page_size=5")
                second = await client.get(f"{BASE}/tasks/{task_id}/reparse/history?page=2&page_size=5")
                assert first.status_code == second.status_code == 200
                assert first.headers["cache-control"] == "no-store"
                history, older = first.json(), second.json()
                with sessions() as db:
                    ids = list(db.scalars(select(FrameReparseRun.id).where(FrameReparseRun.task_id == task_id).order_by(FrameReparseRun.id.desc())))
                assert history["total"] == older["total"] == len(ids) and len(ids) > 5
                assert [row["id"] for row in history["items"]] == ids[:5]
                assert [row["id"] for row in older["items"]] == ids[5:10]
                assert all("source_configs" not in row and "stored_path" not in row["file"] and row["created_at"] and row["finished_at"]
                           for row in history["items"])
                assert (await client.get(f"{BASE}/tasks/{task_id}/reparse/history?page=0")).status_code == 422
                assert (await client.get(f"{BASE}/tasks/9999999/reparse/history")).json()["total"] == 0
                print("PASS parse history retains old file/environment outcomes after task changes, paginates newest first, and does not expose tokens/storage paths")
                print("PASS stale queue and unavailable broker recover without mutation; missing file and CATIA rejected")
            async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
                assert (await client.get(f"{BASE}/tasks/{task_id}/reparse/preview")).status_code == 401
                assert (await client.get(f"{BASE}/tasks/{task_id}/reparse/history")).status_code == 401
    finally:
        app.dependency_overrides.clear(); app.dependency_overrides.update(original)
        assert schema.startswith("qa_frame_reparse_") and schema.removeprefix("qa_frame_reparse_").isalnum()
        with sync_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    print("All frame reparse checks passed; isolated database and files cleaned")


if __name__ == "__main__":
    asyncio.run(main())
