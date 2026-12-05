"""Database/HTTP contract checks for batch reparsing. All external calls mocked."""
import asyncio
import copy
import json
import secrets
import sys
import itertools
import shutil
import threading
import importlib
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import Base, SyncSessionLocal, engine, get_db, sync_engine
from app.main import app
from app.models import ClientReparseItem, ClientReparseRun, FrameComparisonRun, FrameReparseRun, FrameUploadFile, FrameUploadTask, PlatformUser, TaskExecution, TestTask, TaskStatus, TaskType
from app.services import client_reparse as service
from app.services.client_reparse_guard import compare_gate
from app.services.schedule_timing import shanghai_now
from app.services.client_json_artifacts import artifact_root
from app.services.comparison_environment import MISSING_DATA


def source(side):
    return {"side": side, "label": side, "data_url": f"https://{side}.invalid/doMistServer/esResource/findByConditionPlus",
        "api_base": f"https://{side}.invalid", "pid": side + "-pid", "dtf_url": f"https://{side}.invalid/api/tasks", "token": "test-only-secret",
        "environment": service.selected_environment(), "environment_revision": service.environment_revision()}


def file(side, identifier, name=None, **extra):
    return {"id": identifier, "type": "file", "pid": side + "-pid", "name": name or identifier,
        "projectParty_production_json": f"root/{identifier}.json", "projectPart_convert_result": "2", **extra}


class Remote:
    def __init__(self, rows):
        self.rows = copy.deepcopy(rows); self.calls = []; self.next_id = 1000; self.empty = set(); self.no_dtf = False; self.cancel_on_delete = None

    def catalog(self, config):
        return copy.deepcopy(self.rows[config["side"]])

    def request(self, config, method, url, body=None, **kwargs):
        self.calls.append((config["side"], method, url, body))
        if "/api/instances/" in url:
            return {"data": {"instance": {"state": "COMPLETED"}}}
        if "/api/tasks" in url:
            identifier = body["filter"]["engineeringId"]
            records = [] if self.no_dtf else [{"id": identifier + "-task", "engineeringId": identifier, "taskType": "read-json-tree", "status": "COMPLETED", "processInstanceId": "qa-instance"}]
            return {"data": {"records": records, "total": len(records)}}
        if method == "DELETE":
            assert "ids=" in url and isinstance(body["ids"], list)
            identifier = body["ids"][0]
            assert any(row["id"] == identifier for row in self.rows[config["side"]]), "Deleted stale ID"
            self.rows[config["side"]] = [row for row in self.rows[config["side"]] if row["id"] != identifier]
            if self.cancel_on_delete:
                with SyncSessionLocal() as db:
                    db.get(ClientReparseRun, self.cancel_on_delete).cancel_requested = True; db.commit()
            return {"success": True, "code": 200, "result": "删除成功！"}
        if "uploadProjectResourceBatch" in url:
            assert set(body) == {"pid", "projectPartTree"} and body["pid"] == config["pid"]
            identifier = body["projectPartTree"][0].removeprefix("root/").removesuffix(".json")
            if identifier in self.empty:
                return {"success": True, "code": 200, "result": {}}
            self.next_id += 1
            self.rows[config["side"]].append(file(config["side"], str(self.next_id), name=identifier))
            return {"success": True, "code": 200, "result": {"qa-root": str(self.next_id)}}
        raise AssertionError("Unexpected external call")


async def main():
    actor = "ReparseQa" + secrets.token_hex(5)
    run_ids, user_ids, task_ids = [], [], []
    configs = [source("offline"), source("online")]
    rows = {"offline": [file("offline", "off-match", "matched"), file("offline", "off-only"),
                        file("offline", "off-missing", projectParty_production_json=""), file("offline", "off-running", projectPart_convert_result="1")],
            "online": [file("online", "on-match", "matched"), file("online", "on-only")]}
    with SyncSessionLocal() as db:
        assert not db.scalar(select(ClientReparseRun.id).where(ClientReparseRun.status.in_(["queued", "running"]))), "Live reparse already active"
    try:
        # Pagination must not silently assume the service honored pageSize.
        pages = [[file("offline", "a")], [file("offline", "b")], []]
        with patch.object(service, "request_json", side_effect=[{"result": page} for page in pages]) as request:
            assert len(service.live_catalog(configs[0])) == 2 and request.call_count == 3
        with patch.object(service, "request_json", return_value={"result": pages[0]}):
            try:
                service.live_catalog(configs[0]); raise AssertionError("Repeated pagination accepted")
            except service.ReparseError:
                pass
        with patch("app.services.client_reparse.https_request", return_value=(200, "application/json", b'{"success":false,"code":401,"result":{}}', "peer")):
            try:
                service.request_json(configs[0], "DELETE", "https://offline.invalid/test", {}); raise AssertionError("Business failure accepted")
            except service.ReparseError as exc:
                assert "401" in str(exc) and "secret" not in str(exc)
        print("PASS complete pagination, repeated-page detection and business-level error validation")

        remote = Remote(rows)
        with patch.object(service, "source_settings", return_value=configs), patch.object(service, "live_catalog", side_effect=remote.catalog), \
             patch.object(service, "request_json", side_effect=remote.request), patch("app.workers.client_reparse.reparse_clients_job.apply_async") as dispatch, \
             patch("app.workers.data_sync.sync_catalog", return_value={}), patch("app.services.catalog_run.continue_catalog_run"), patch.object(service.settings, "client_parse_poll_seconds", 0):
            with SyncSessionLocal() as db:
                assert db.scalar(select(TestTask.id).limit(1)) is None
            preview = service.preview()
            assert preview["total"] == 6 and sum(r["eligible"] for r in preview["sources"]) == 4
            run_id = service.start_run(actor); run_ids.append(run_id)
            with SyncSessionLocal() as db:
                assert not compare_gate(db)
                assert db.get(ClientReparseRun, run_id).source_configs[0]["token_encrypted"] != configs[0]["token"]
            try:
                service.start_run(actor); raise AssertionError("Concurrent run accepted")
            except service.ReparseError:
                pass
            dispatch.assert_called_once()
            service.execute_run(run_id); calls = len(remote.calls); service.execute_run(run_id)
            assert len(remote.calls) == calls
            result = service.run_view(run_id)
            assert result["task_id"] is None and result["total"] == 6  # Directory scope even with an empty task list.
            assert result["status"] == "completed" and result["counts"]["ready"] == 4 and result["counts"]["skipped"] == 2
            assert {r["original_id"] for r in result["items"] if r["status"] == "ready"} == {"off-match", "off-only", "on-match", "on-only"}
            assert "token" not in json.dumps(result)
            with SyncSessionLocal() as db:
                assert db.get(ClientReparseRun, run_id).source_configs == []
            print("PASS empty task list still reparses both complete directories including unpaired files; missing/in-progress files preserved; duplicate delivery ignored; credentials not exposed")

        def start_case(remote, task_id=None):
            with patch.object(service, "source_settings", return_value=configs), patch.object(service, "live_catalog", side_effect=remote.catalog), patch("app.workers.client_reparse.reparse_clients_job.apply_async"):
                identifier = service.start_run(actor, task_id=task_id); run_ids.append(identifier); return identifier

        def execute_case(remote, identifier):
            with patch.object(service, "live_catalog", side_effect=remote.catalog), patch.object(service, "request_json", side_effect=remote.request), \
                 patch("app.workers.data_sync.sync_catalog", return_value={}), patch("app.services.catalog_run.continue_catalog_run"), patch.object(service.settings, "client_parse_poll_seconds", 0), patch.object(service.time, "monotonic", side_effect=itertools.count(0, 1000)):
                service.execute_run(identifier)
            return service.run_view(identifier)

        with SyncSessionLocal() as db:
            single_task = TestTask(name=actor + "-single", type=TaskType.DATA_UPLOAD, sub_type="client", status=TaskStatus.COMPLETED,
                                  data_name="matched", online_engineering_id="on-match", offline_engineering_id="off-match", config={},
                                  created_at=shanghai_now(), updated_at=shanghai_now())
            db.add(single_task); db.commit(); single_task_id = single_task.id; task_ids.append(single_task_id)
        remote = Remote(rows)
        with patch.object(service, "source_settings", return_value=configs), patch.object(service, "live_catalog", side_effect=remote.catalog):
            scoped_preview = service.preview(single_task_id)
        assert scoped_preview["task_id"] == single_task_id and scoped_preview["data_name"] == "matched"
        assert scoped_preview["total"] == 2 and all(side["total"] == 1 for side in scoped_preview["sources"])
        # The reverse direction is independent too: active frame operations never
        # participate in model comparison or reparse admission.
        with SyncSessionLocal() as db:
            now = shanghai_now()
            frame_file = FrameUploadFile(name="independent-frame.dwg", frame_type="cad", stored_path="cad/unused-qa.dwg", size=1, created_at=now)
            db.add(frame_file); db.flush()
            frame_task = FrameUploadTask(name="independent-frame", task_type="cad", file_id=frame_file.id, parse_status="running", created_at=now, updated_at=now)
            db.add(frame_task); db.flush()
            frame_parse = FrameReparseRun(task_id=frame_task.id, status="running", environment=configs[0]["environment"],
                environment_revision=configs[0]["environment_revision"], created_by=actor, created_at=now, heartbeat_at=now)
            db.add(frame_parse); db.commit()
            frame_file_id, frame_task_id, frame_parse_id = frame_file.id, frame_task.id, frame_parse.id
        with SyncSessionLocal() as db:
            assert compare_gate(db), "Frame parsing must not block model comparison admission"
        remote = Remote(rows); identifier = start_case(remote, single_task_id)
        assert execute_case(remote, identifier)["status"] == "completed"
        with SyncSessionLocal() as db:
            assert db.get(FrameReparseRun, frame_parse_id).status == "running"
            db.get(FrameReparseRun, frame_parse_id).status = "completed"
            task = db.get(FrameUploadTask, frame_task_id); task.parse_status, task.status = "completed", 1
            frame_compare = FrameComparisonRun(task_id=frame_task_id, reparse_run_id=frame_parse_id, status="running",
                environment=configs[0]["environment"], environment_revision=configs[0]["environment_revision"],
                created_by=actor, created_at=shanghai_now(), heartbeat_at=shanghai_now())
            db.add(frame_compare); db.commit(); frame_compare_id = frame_compare.id
        with SyncSessionLocal() as db:
            assert compare_gate(db), "Frame comparison must not block model comparison admission"
        remote = Remote(rows); identifier = start_case(remote, single_task_id)
        assert execute_case(remote, identifier)["status"] == "completed"
        with SyncSessionLocal() as db:
            assert db.get(FrameComparisonRun, frame_compare_id).status == "running"
            db.delete(db.get(FrameComparisonRun, frame_compare_id)); db.flush()
            db.delete(db.get(FrameReparseRun, frame_parse_id)); db.flush()
            db.delete(db.get(FrameUploadTask, frame_task_id)); db.flush()
            db.delete(db.get(FrameUploadFile, frame_file_id)); db.commit()
        print("PASS model reparse/comparison admission is independent of active frame parsing/comparison; frame jobs are preserved")
        remote = Remote(rows)
        identifier = start_case(remote, single_task_id); result = execute_case(remote, identifier)
        assert result["task_id"] == single_task_id and result["data_name"] == "matched" and result["counts"]["ready"] == 2
        deletes = {(side, body["ids"][0]) for side, method, _url, body in remote.calls if method == "DELETE"}
        assert deletes == {("offline", "off-match"), ("online", "on-match")}
        assert any(row["id"] == "off-only" for row in remote.rows["offline"]) and any(row["id"] == "on-only" for row in remote.rows["online"])
        with SyncSessionLocal() as db:
            assert db.get(TestTask, single_task_id).status == TaskStatus.PENDING
        for invalid_rows in (
            {"offline": [file("offline", "off-match", "matched")], "online": []},
            {"offline": [file("offline", "off-match", "matched", projectParty_production_json="")], "online": [file("online", "on-match", "matched")]},
            {"offline": [file("offline", "duplicate-a", "matched"), file("offline", "duplicate-b", "matched")], "online": [file("online", "on-match", "matched")]},
        ):
            remote_invalid = Remote(invalid_rows)
            with patch.object(service, "source_settings", return_value=configs), patch.object(service, "live_catalog", side_effect=remote_invalid.catalog), patch("app.workers.client_reparse.reparse_clients_job.apply_async") as dispatch:
                try:
                    service.start_run(actor, task_id=single_task_id); raise AssertionError("Invalid single-file scope accepted")
                except service.ReparseError:
                    pass
                dispatch.assert_not_called()
            assert not remote_invalid.calls
        remote = Remote(rows); identifier = start_case(remote, single_task_id)
        with SyncSessionLocal() as db:
            db.get(TestTask, single_task_id).delete = True; db.commit()
        result = execute_case(remote, identifier)
        assert result["status"] == "cancelled" and result["counts"]["cancelled"] == 2 and not remote.calls
        with SyncSessionLocal() as db:
            db.get(TestTask, single_task_id).delete = False; db.commit()
        print("PASS single-task reparse selects one file per side; unrelated files preserved; missing/ambiguous/unready files and deleted tasks never trigger deletes")

        # A barrier would time out if either environment waited for the other to
        # finish. Then hold the first environment until the second has saved JSON.
        for scoped_task in (single_task_id, None):
            parallel_catalogs = {side: [file(side, side + "-match", "matched"), file(side, side + "-extra")] for side in ("offline", "online")}
            remote = Remote(parallel_catalogs)
            identifier = start_case(remote, scoped_task)
            barrier = threading.Barrier(2)
            online_ready = threading.Event()
            original_prepare = service.prepare_side_json
            observed = []
            def concurrent_json(run_id, config, cancelled, stop):
                barrier.wait(timeout=10)
                if config["side"] == "offline":
                    assert online_ready.wait(10), "Second environment was held behind the first"
                    with SyncSessionLocal() as db:
                        online_items = list(db.scalars(select(ClientReparseItem).where(ClientReparseItem.run_id == run_id, ClientReparseItem.side == "online")))
                        assert online_items and all(item.status == "ready" for item in online_items)
                        assert db.get(ClientReparseRun, run_id).status == "running"
                    observed.append("online JSON ready while offline pending")
                    return original_prepare(run_id, config, cancelled, stop)
                original_prepare(run_id, config, cancelled, stop)
                online_ready.set()
            with patch.object(service, "live_catalog", side_effect=remote.catalog), patch.object(service, "request_json", side_effect=remote.request), \
                 patch.object(service, "prepare_side_json", side_effect=concurrent_json), patch("app.workers.data_sync.sync_catalog", return_value={}), \
                 patch("app.services.catalog_run.continue_catalog_run"), patch.object(service.settings, "client_parse_poll_seconds", 0):
                service.execute_run(identifier)
            result = service.run_view(identifier)
            assert observed and result["status"] == "completed" and result["counts"]["ready"] == (2 if scoped_task else 4), result
        print("PASS single and batch runs process both environments concurrently; a slow first environment does not block second-side JSON readiness")

        remote = Remote({side: [file(side, side + "-first"), file(side, side + "-untouched")] for side in ("offline", "online")})
        identifier = start_case(remote); remote.cancel_on_delete = identifier
        delete_barrier = threading.Barrier(2)
        def cancel_during_deletes(config, method, url, body=None, **kwargs):
            if method == "DELETE":
                delete_barrier.wait(timeout=10)
            return remote.request(config, method, url, body, **kwargs)
        with patch.object(service, "live_catalog", side_effect=remote.catalog), patch.object(service, "request_json", side_effect=cancel_during_deletes), \
             patch("app.workers.data_sync.sync_catalog", return_value={}), patch("app.services.catalog_run.continue_catalog_run"):
            service.execute_run(identifier)
        result = service.run_view(identifier)
        assert result["status"] == "cancelled" and result["counts"]["cancelled"] == 2 and result["counts"]["unconfirmed"] == 2, result
        assert sum("uploadProjectResourceBatch" in call[2] for call in remote.calls) == 2
        assert all(any(row["id"] == side + "-untouched" for row in remote.rows[side]) for side in ("offline", "online"))
        print("PASS cancellation completes both already-deleted files' uploads and leaves unstarted files untouched")

        with SyncSessionLocal() as db:
            siblings = []
            for name in ("parallel", "matched"):
                task = TestTask(name=actor + "-" + name, type=TaskType.DATA_UPLOAD, sub_type="client", status=TaskStatus.PENDING,
                    data_name=name, config={}, created_at=shanghai_now(), updated_at=shanghai_now())
                db.add(task); db.flush(); siblings.append(task.id); task_ids.append(task.id)
            db.commit()
        parallel_rows = {side: [*rows[side], file(side, side + "-parallel", "parallel")] for side in rows}
        remote = Remote(parallel_rows)
        first_id = start_case(remote, single_task_id)
        for blocked_task in (None, single_task_id, siblings[1]):
            try:
                start_case(remote, blocked_task); raise AssertionError("Batch or same-data overlap accepted")
            except service.ReparseError:
                pass
        second_id = start_case(remote, siblings[0])
        assert {row["id"] for row in service.run_state()["active"]} == {first_id, second_id}
        assert service.run_view(first_id)["data_name"] == "matched" and service.run_view(second_id)["data_name"] == "parallel"
        barrier = threading.Barrier(2)
        def concurrent_request(config, method, url, body=None, **kwargs):
            if method == "DELETE" and config["side"] == "offline":
                barrier.wait(timeout=10)  # Both runs must reach execution before either proceeds.
            return remote.request(config, method, url, body, **kwargs)
        with patch.object(service, "live_catalog", side_effect=remote.catalog), patch.object(service, "request_json", side_effect=concurrent_request), \
             patch("app.workers.data_sync.sync_catalog", return_value={}), patch("app.services.catalog_run.continue_catalog_run"), \
             patch.object(service.settings, "client_parse_poll_seconds", 0):
            await asyncio.gather(asyncio.to_thread(service.execute_run, first_id), asyncio.to_thread(service.execute_run, second_id))
        assert all(service.run_view(identifier)["status"] == "completed" for identifier in (first_id, second_id))
        assert not service.run_state()["active"]

        def attempt(task_id):
            try:
                return service.start_run(actor, task_id=task_id)
            except service.ReparseError:
                return None
        # Race admission itself, including a batch against a single-task submission.
        for contenders in ((single_task_id, single_task_id), (None, single_task_id)):
            remote = Remote(parallel_rows)
            with patch.object(service, "source_settings", return_value=configs), patch.object(service, "live_catalog", side_effect=remote.catalog), \
                 patch("app.workers.client_reparse.reparse_clients_job.apply_async") as dispatch:
                accepted = [identifier for identifier in await asyncio.gather(*[asyncio.to_thread(attempt, task_id) for task_id in contenders]) if identifier is not None]
            assert len(accepted) == dispatch.call_count == 1, accepted
            run_ids.extend(accepted)
            with SyncSessionLocal() as db:
                active = db.get(ClientReparseRun, accepted[0]); active.status = "cancelled"; active.source_configs = []; db.commit()
        print("PASS independent single tasks execute concurrently; same-data/duplicate and batch-single races remain mutually exclusive; progress is isolated")

        remote = Remote({"offline": [file("offline", "empty")], "online": [file("online", "continues")]}); remote.empty.add("empty")
        identifier = start_case(remote); result = execute_case(remote, identifier)
        assert result["status"] == "partial" and result["counts"]["failed"] == 1 and result["counts"]["ready"] == 1
        failed = next(item for item in result["items"] if item["status"] == "failed")
        assert failed["delete_succeeded"] and "空 result" in failed["error"] and failed["production_json"]

        remote = Remote({"offline": [file("offline", "stale")], "online": []})
        identifier = start_case(remote); remote.rows["offline"] = [file("offline", "changed")]
        result = execute_case(remote, identifier)
        assert result["counts"]["failed"] == 1 and not remote.calls

        remote = Remote({"offline": [file("offline", "cancel-first"), file("offline", "untouched")], "online": []})
        identifier = start_case(remote); remote.cancel_on_delete = identifier
        result = execute_case(remote, identifier)
        assert result["status"] == "cancelled" and result["counts"]["unconfirmed"] == 1 and result["counts"]["cancelled"] == 1
        assert any("uploadProjectResourceBatch" in call[2] for call in remote.calls)
        assert any(row["id"] == "untouched" for row in remote.rows["offline"])

        remote = Remote({"offline": [file("offline", "waiting-dtf")], "online": []}); remote.no_dtf = True
        identifier = start_case(remote); result = execute_case(remote, identifier)
        assert result["status"] == "partial" and result["counts"]["unconfirmed"] == 1 and result["items"][0]["new_ids"]

        remote = Remote({"offline": [file("offline", "crash")], "online": []})
        identifier = start_case(remote)
        with SyncSessionLocal() as db:
            run = db.get(ClientReparseRun, identifier); run.status = "running"; run.heartbeat_at = shanghai_now() - timedelta(minutes=6)
            item = db.scalar(select(ClientReparseItem).where(ClientReparseItem.run_id == identifier)); item.status = "uploading"; item.delete_succeeded = True; db.commit()
        assert service.run_view(identifier)["status"] == "failed"
        print("PASS empty result failure/recovery details, stale ID refusal, cancellation completes current upload, DTF uncertainty, stale-job recovery")

        remote = Remote({"offline": [file("offline", "broker-fail")], "online": []})
        with patch.object(service, "source_settings", return_value=configs), patch.object(service, "live_catalog", side_effect=remote.catalog), patch("app.workers.client_reparse.reparse_clients_job.apply_async", side_effect=RuntimeError("broker unavailable")):
            try:
                service.start_run(actor); raise AssertionError("Dispatch failure accepted")
            except service.ReparseError:
                pass
        with SyncSessionLocal() as db:
            failed_run = db.scalar(select(ClientReparseRun).where(ClientReparseRun.created_by == actor).order_by(ClientReparseRun.id.desc()))
            run_ids.append(failed_run.id)
            failed_id = failed_run.id
        assert service.run_view(failed_id)["counts"]["cancelled"] == 1

        with SyncSessionLocal() as db:
            task = TestTask(name=actor, type=TaskType.DATA_UPLOAD, sub_type="client", status=TaskStatus.PENDING, config={}, created_at=shanghai_now(), updated_at=shanghai_now())
            db.add(task); db.flush(); task_ids.append(task.id)
            execution = TaskExecution(task_id=task.id, phase="queued", execution_time=shanghai_now()); db.add(execution); db.commit()
        try:
            start_case(Remote({"offline": [file("offline", "blocked")], "online": []})); raise AssertionError("Overlapping comparison accepted")
        except service.ReparseError as exc:
            assert "数据对比" in str(exc)
        with SyncSessionLocal() as db:
            db.execute(delete(TaskExecution).where(TaskExecution.task_id.in_(task_ids))); db.commit()

        with SyncSessionLocal() as db:
            for index, role in enumerate(["admin", "qa_hidden"]):
                user = PlatformUser(username="ReparseUi" + ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz') for _ in range(10)), phone="139" + f"{secrets.randbelow(100000000):08d}", password_hash="unused", role=role, created_at=shanghai_now())
                db.add(user); db.flush(); user_ids.append((user.id, user.username))
            db.commit()
        headers = [{"Cookie": f"{settings.auth_cookie_name}={issue_session(name)}"} for _id, name in user_ids]
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
            assert (await client.get("/api/client-reparse/runs/latest")).status_code == 401
            assert (await client.get("/api/client-reparse/runs/latest", headers=headers[1])).status_code == 403
            assert (await client.get("/api/client-reparse/runs/latest", headers=headers[0])).status_code == 200
            remote = Remote(rows)
            task_preview_url = f"/api/client-reparse/tasks/{single_task_id}/preview"
            task_run_url = f"/api/client-reparse/tasks/{single_task_id}/runs"
            assert (await client.get(task_preview_url, headers=headers[1])).status_code == 403
            with patch.object(service, "source_settings", return_value=configs), patch.object(service, "live_catalog", side_effect=remote.catalog), patch("app.workers.client_reparse.reparse_clients_job.apply_async") as dispatch:
                task_preview = await client.get(task_preview_url, headers=headers[0])
                assert task_preview.status_code == 200 and task_preview.json()["total"] == 2, task_preview.text
                request = {"environment": scoped_preview["environment"], "revision": scoped_preview["revision"], "data_name": "matched"}
                changed = await client.post(task_run_url, headers=headers[0], json={**request, "data_name": "old-selection"})
                assert changed.status_code == 409 and "已变更" in changed.text
                dispatch.assert_not_called()
                submitted = await client.post(task_run_url, headers=headers[0], json=request)
                assert submitted.status_code == 202 and submitted.json()["task_id"] == single_task_id and submitted.json()["total"] == 2, submitted.text
                identifier = submitted.json()["id"]; run_ids.append(identifier)
                dispatch.assert_called_once()
                assert dispatch.call_args.kwargs["queue"] == "client_reparse"
            state = await client.get("/api/client-reparse/runs/state", headers=headers[0])
            assert state.status_code == 200 and any(row["id"] == identifier and row["task_id"] == single_task_id for row in state.json()["active"]), state.text
            assert (await client.get("/api/client-reparse/runs/state", headers=headers[1])).status_code == 403
            assert (await client.get("/api/client-reparse/runs/state")).status_code == 401
            blocked_binding = await client.post(f"/api/tasks/{single_task_id}/data", headers=headers[0], json={"test_client_data_id": 1})
            assert blocked_binding.status_code == 409
            assert (await client.post(f"/api/client-reparse/runs/{identifier}/cancel", headers=headers[0])).status_code == 200
            print("PASS dedicated single-task API, permissions, changed selection refusal and reparse/binding interlock")
            remote = Remote({"offline": [file("offline", "api-cancel")], "online": []})
            identifier = start_case(remote)
            with patch("app.routers.client_reparse.start_run", return_value=identifier):
                submitted = await client.post("/api/client-reparse/runs", headers=headers[0])
                assert submitted.status_code == 202 and submitted.json()["id"] == identifier
            blocked = await client.post(f"/api/tasks/{task_ids[0]}/execute", headers=headers[0])
            assert blocked.status_code == 409 and "重解析" in blocked.text
            cancelled = await client.post(f"/api/client-reparse/runs/{identifier}/cancel", headers=headers[0])
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            assert (await client.get(f"/api/client-reparse/runs/{identifier}", headers=headers[0])).headers["cache-control"] == "no-store"
        print("PASS comparison interlock, module permissions, queued cancellation and private report headers")
    finally:
        with SyncSessionLocal() as db:
            if run_ids:
                db.execute(delete(ClientReparseRun).where(ClientReparseRun.id.in_(run_ids)))
            if task_ids:
                db.execute(delete(TestTask).where(TestTask.id.in_(task_ids)))
            if user_ids:
                db.execute(delete(PlatformUser).where(PlatformUser.id.in_([item[0] for item in user_ids])))
            db.commit()
        for identifier in run_ids:
            shutil.rmtree(artifact_root(identifier), ignore_errors=True)
    print("All client reparse checks passed; temporary fixtures cleaned")


async def isolated_main():
    schema = "qa_client_reparse_" + secrets.token_hex(6)
    with sync_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    qa_engine = sync_engine.execution_options(schema_translate_map={None: schema})
    sessions = sessionmaker(qa_engine, expire_on_commit=False)
    async_sessions = async_sessionmaker(engine.execution_options(schema_translate_map={None: schema}), expire_on_commit=False)
    overrides = dict(app.dependency_overrides)
    async def qa_db():
        async with async_sessions() as session:
            yield session
    app.dependency_overrides[get_db] = qa_db
    try:
        Base.metadata.create_all(qa_engine)
        with tempfile.TemporaryDirectory(prefix="client-reparse-check-") as folder, \
             patch.object(settings, "client_json_local_dir", folder), \
             patch.object(sys.modules[__name__], "SyncSessionLocal", sessions), patch.object(service, "SyncSessionLocal", sessions), \
             patch.object(importlib.import_module("app.services.comparison_environment"), "SyncSessionLocal", sessions), \
             patch.object(importlib.import_module("app.routers.client_reparse"), "SyncSessionLocal", sessions), \
             patch.object(importlib.import_module("app.main"), "SessionLocal", async_sessions):
            await main()
    finally:
        app.dependency_overrides.clear(); app.dependency_overrides.update(overrides)
        assert schema.startswith("qa_client_reparse_") and schema.removeprefix("qa_client_reparse_").isalnum()
        with sync_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


if __name__ == "__main__":
    asyncio.run(isolated_main())
