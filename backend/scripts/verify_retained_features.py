"""Integration smoke check against a local backend and a loopback-only fixture.

Run inside the backend container:
    docker exec autotest-backend python scripts/verify_retained_features.py
Only the records created by this check are removed afterwards.
"""

from __future__ import annotations

import json
import secrets
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from sqlalchemy import delete, func

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.compare.json_compare import compare_json_files, format_compare_json_result
from app.database import SyncSessionLocal
from app.models import ApiCaseRun, ApiInterface, ApiTestCase, PerfReport, PlatformUser, TaskExecution, TestClientData, TestTask
from app.config import settings
from app.services.execution_snapshot import execution_json_paths
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import celery_app


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/sse":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for value in ("first", "second", "[DONE]"):
                time.sleep(0.02)
                self.wfile.write(f"data: {value}\n\n".encode())
                self.wfile.flush()
            return
        time.sleep(0.02)  # Bound smoke-check load, including the k6 run.
        body = b'{"message":"fixture-ok","value":42}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def main() -> None:
    fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    thread = threading.Thread(target=fixture.serve_forever, daemon=True)
    thread.start()
    target = f"http://127.0.0.1:{fixture.server_port}/echo"
    iface_id = None
    run_id = None
    task_id = None
    execution_id = None
    catalog_id = None
    execution_folder = None
    performance_ids = []
    auth_username = ""
    try:
        with httpx.Client(base_url="http://127.0.0.1:8000", timeout=60, trust_env=False) as api:
            if settings.auth_enabled:
                auth_username = "Verify" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(6))
                login = api.post("/api/auth/register", json={
                    "phone": "139" + f"{secrets.randbelow(100_000_000):08d}",
                    "username": auth_username,
                    "password": "verify-pass",
                })
                login.raise_for_status()
            def call(method, path, **kwargs):
                response = api.request(method, path, **kwargs)
                response.raise_for_status()
                return response.json() if response.content else None

            paths = call("GET", "/openapi.json")["paths"]
            assert not any("unit-test" in path for path in paths)
            for path in ("/api/interfaces", "/api/perftest/runs", "/api/tasks"):
                assert path in paths

            prefix = "feature-smoke-" + uuid.uuid4().hex[:8]
            iface = call("POST", "/api/interfaces", json={"name": prefix, "method": "GET", "url": target})
            iface_id = iface["id"]
            generated = call("POST", f"/api/interfaces/{iface_id}/cases/generate", json={"case_types": ["pos_default"]})
            assert generated["created"] > 0
            case = generated["items"][0]
            call("PATCH", f"/api/interfaces/cases/{case['id']}", json={
                "assertions": {"expected_status": "200", "checks": [{"id": "message", "path": "message", "op": "eq", "value": "fixture-ok"}]}
            })
            sent = call("POST", "/api/apitest/send", json={"method": "GET", "url": target})
            assert sent["status_code"] == 200 and "fixture-ok" in sent["body"], sent
            ran = call("POST", f"/api/apitest/runs?interface_id={iface_id}")
            run_id = ran["id"]
            assert ran["passed"] == ran["total"] > 0 and ran["failed"] == 0, ran
            print("PASS API: interface, generation, request, assertions, persisted run", flush=True)

            stream_url = target.removesuffix("/echo") + "/sse"
            stream_response = api.post("/api/apitest/send", json={
                "method": "GET", "url": stream_url,
                "headers": [{"key": "Accept", "value": "text/event-stream", "enabled": True}],
            })
            stream_response.raise_for_status()
            events = [json.loads(line) for line in stream_response.text.splitlines() if line.strip()]
            # Pre-operation results precede the streamed response metadata.
            stream_events = [event for event in events if event["event"] != "pre_operations"]
            assert stream_events[0]["event"] == "meta" and stream_events[-1]["event"] == "done", events
            assert "second" in "".join(event.get("text", "") for event in events), events
            print("PASS API streaming: meta/chunk/done events", flush=True)

            for kind in ("fixed", "staircase", "sse"):
                mode = "fixed" if kind == "sse" else kind
                payload = {"method": "GET", "url": target, "interface_id": iface_id,
                           "mode": mode, "concurrency": 1, "duration_seconds": 1,
                           "start_concurrency": 1, "step_seconds": 1, "step_increment": 1, "total_steps": 2}
                if kind == "sse":
                    payload.update(url=stream_url, headers=[{"key": "Accept", "value": "text/event-stream", "enabled": True}])
                started = call("POST", "/api/perftest/runs", json=payload)
                performance_ids.append(started["id"])
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    view = call("GET", f"/api/perftest/runs/{started['id']}")
                    if view["status"] != "running":
                        break
                    time.sleep(0.2)
                assert view["status"] == "done" and view["total_requests"] > 0 and not view["errors"], view
                assert len(view["steps"]) == (2 if mode == "staircase" else 1)
                if kind == "sse":
                    assert view["sse"]["ttft"] is not None and view["sse"]["tpot"] is not None, view
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                reports = call("GET", f"/api/perftest/interfaces/{iface_id}/reports")
                if reports["total"] == 3:
                    break
                time.sleep(0.1)
            assert reports["total"] == 3, reports
            print("PASS performance: fixed/staircase k6 and SSE, metrics and saved reports", flush=True)

            envelope = {"data": {"records": [{"id": "fixture", "taskType": "calc-volume",
                         "inputVariables": {"partName": "fixture"}, "outputVariables": {"properties": {"volume": 42}}}]}}
            with tempfile.TemporaryDirectory(prefix="comparison-smoke-") as folder:
                online = Path(folder) / "online.json"
                offline = Path(folder) / "offline.json"
                online.write_text(json.dumps(envelope), encoding="utf-8")
                offline.write_text(json.dumps(envelope), encoding="utf-8")
                assert compare_json_files(online, offline)["passed"]
                changed = json.loads(json.dumps(envelope))
                changed["data"]["records"][0]["outputVariables"]["properties"]["volume"] = 43
                offline.write_text(json.dumps(changed), encoding="utf-8")
                mismatch = compare_json_files(online, offline)
                assert not mismatch["passed"] and mismatch["diffCount"] > 0
                assert json.loads(format_compare_json_result(mismatch))["result"] == "不通过"

            # Exercise RabbitMQ dispatch, JSON lane routing and persisted report.
            now = shanghai_now()
            with SyncSessionLocal() as db:
                catalog = TestClientData(name=prefix, online_engineering_id=prefix + "-online",
                                         offline_engineering_id=prefix + "-offline")
                db.add(catalog)
                db.flush()
                catalog_id = catalog.id
                task = TestTask(name=prefix, type="data_upload", sub_type="client", status=1,
                                config={}, created_at=now, updated_at=now,
                                data_name=prefix, test_client_data_id=catalog_id,
                                online_engineering_id=prefix + "-online", offline_engineering_id=prefix + "-offline")
                db.add(task)
                db.flush()
                task_id = task.id
                execution = TaskExecution(task_id=task.id, phase="queued", execution_time=now, data_name=prefix,
                                          online_engineering_id=task.online_engineering_id,
                                          offline_engineering_id=task.offline_engineering_id)
                db.add(execution)
                db.flush()
                execution_id = execution.id
                db.commit()
            online, offline = execution_json_paths(execution_id)
            execution_folder = online.parent
            execution_folder.mkdir(parents=True, exist_ok=True)
            for path in (online, offline):
                path.write_text(json.dumps(envelope), encoding="utf-8")
            celery_app.send_task("execute_test_task", args=[execution_id], kwargs={"skip_download": True}, queue="client_json_prepare")
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                with SyncSessionLocal() as db:
                    execution = db.get(TaskExecution, execution_id)
                    phase, comparison = execution.phase, execution.compare_json_result
                if phase in ("done", "failed"):
                    break
                time.sleep(0.2)
            assert phase == "done" and json.loads(comparison)["result"] == "通过", (phase, comparison)
            report = call("GET", f"/api/tasks/{task_id}/report")
            assert report["execution"]["id"] == execution_id
            print("PASS comparison: equal/different JSON, queued worker execution and report", flush=True)
    finally:
        fixture.shutdown()
        fixture.server_close()
        thread.join(timeout=2)
        with SyncSessionLocal() as db:
            if run_id is not None:
                db.execute(delete(ApiCaseRun).where(ApiCaseRun.id == run_id))
            if iface_id is not None:
                db.execute(delete(PerfReport).where(PerfReport.interface_id == iface_id))
                db.execute(delete(ApiTestCase).where(ApiTestCase.interface_id == iface_id))
                db.execute(delete(ApiInterface).where(ApiInterface.id == iface_id))
            if task_id is not None:
                db.execute(delete(TaskExecution).where(TaskExecution.task_id == task_id))
                db.execute(delete(TestTask).where(TestTask.id == task_id))
            if catalog_id is not None:
                db.execute(delete(TestClientData).where(TestClientData.id == catalog_id))
            if auth_username:
                db.execute(delete(PlatformUser).where(func.lower(PlatformUser.username) == auth_username.lower()))
            db.commit()
        if execution_folder is not None and execution_folder.exists():
            for name in ("online.json", "offline.json"):
                (execution_folder / name).unlink(missing_ok=True)
            if not any(execution_folder.iterdir()):
                execution_folder.rmdir()


if __name__ == "__main__":
    main()
