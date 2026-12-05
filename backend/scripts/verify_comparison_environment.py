"""Isolated PostgreSQL-schema checks; never delete/reparse live remote files."""
import asyncio
import importlib
import json
import secrets
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.main import app
from app.models import ClientReparseItem, ClientReparseRun, PlatformUser, TaskExecution, TestClientData, TestTask, TaskType
from app.services import comparison_environment as env
from app.services import client_json_artifacts as artifacts
from app.services.private_http import connect_host, host_scope
from app.services.schedule_timing import shanghai_now
from app.workers import tasks as worker


async def main():
    schema = "qa_client_env_" + secrets.token_hex(6)
    with sync_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    qa_engine = sync_engine.execution_options(schema_translate_map={None: schema})
    sessions = sessionmaker(qa_engine, expire_on_commit=False)
    async_sessions = async_sessionmaker(engine.execution_options(schema_translate_map={None: schema}), expire_on_commit=False)
    original_overrides = dict(app.dependency_overrides)
    async def qa_db():
        async with async_sessions() as session:
            yield session
    app.dependency_overrides[get_db] = qa_db
    try:
        Base.metadata.create_all(qa_engine)
        with tempfile.TemporaryDirectory(prefix="client-env-check-") as folder, \
             patch.object(settings, "client_json_local_dir", folder), patch.object(env, "SyncSessionLocal", sessions), \
             patch.object(worker, "SyncSessionLocal", sessions), patch.object(importlib.import_module("app.main"), "SessionLocal", async_sessions), \
             patch("app.workers.data_sync.catalog_sync_in_progress", return_value=False):
            def route(target):
                source = env.sources(target)[1]
                with host_scope(source["hosts"]):
                    return connect_host("api.designorder.cn"), connect_host("dtf.designorder.cn"), connect_host("designorder.oss-cn-shanghai.aliyuncs.com")
            with ThreadPoolExecutor(max_workers=3) as pool:
                routing = list(pool.map(route, ["pre89", "pre223", "production"]))
            assert routing[0][:2] == ("47.103.98.89", "47.103.98.89")
            assert routing[1][:2] == ("47.102.138.223", "10.20.10.66")
            assert routing[2][:2] == ("api.designorder.cn", "dtf.designorder.cn")
            assert all(row[2] == "designorder.oss-cn-shanghai.aliyuncs.com" for row in routing)
            assert connect_host("api.designorder.cn") == "api.designorder.cn"
            print("PASS concurrent per-request routing: pre89 / pre223 API and DTF / production DNS / public OSS")

            now = shanghai_now()
            with sessions() as db:
                user = PlatformUser(username="EnvQa" + secrets.token_hex(5), phone="139" + f"{secrets.randbelow(100000000):08d}", password_hash="unused", role="admin", created_at=now)
                db.add(user)
                row = TestClientData(name="selected-file", online_engineering_id="old-online", offline_engineering_id="old-offline")
                db.add(row); db.flush()
                task = TestTask(name="existing", type=TaskType.DATA_UPLOAD, sub_type="client", data_name=row.name, test_client_data_id=row.id,
                                online_engineering_id=row.online_engineering_id, offline_engineering_id=row.offline_engineering_id, created_at=now, updated_at=now)
                db.add(task); db.commit(); task_id = task.id
                cookie = f"{settings.auth_cookie_name}={issue_session(user.username)}"
            assert env.change_environment("pre89")["environment"] == "pre89"
            with sessions() as db:
                task = db.get(TestTask, task_id)
                assert task.data_name == "selected-file" and task.test_client_data_id is None and task.online_engineering_id is None
                assert db.scalar(select(TestClientData)) is None
                active = ClientReparseRun(created_by="qa", status="queued", environment="pre89", source_configs=[], created_at=now, heartbeat_at=now)
                db.add(active); db.commit(); active_id = active.id
            try:
                env.change_environment("pre223"); raise AssertionError("Changed environment during reparse")
            except ValueError as exc:
                assert "正在进行" in str(exc)
            with sessions() as db:
                db.get(ClientReparseRun, active_id).status = "cancelled"
                execution = TaskExecution(task_id=task_id, phase="queued")
                db.add(execution); db.commit(); execution_id = execution.id
            try:
                env.change_environment("production"); raise AssertionError("Changed environment during comparison")
            except ValueError:
                pass
            with sessions() as db:
                db.get(TaskExecution, execution_id).phase = "done"; db.commit()
            assert env.change_environment("pre223")["environment"] == "pre223"
            assert env.change_environment("production")["environment"] == "production"
            env.change_environment("pre89")
            print("PASS persisted switching clears previous IDs, preserves selected names, and rejects active jobs")

            with sessions() as db:
                run = ClientReparseRun(created_by="qa", status="completed", environment="pre89", environment_revision=env.environment_revision(db), source_configs=[], created_at=now, heartbeat_at=now)
                db.add(run); db.flush(); run_id = run.id
                row = TestClientData(name="selected-file", online_engineering_id="1001", offline_engineering_id="1002")
                db.add(row); db.flush(); data_id = row.id
                for side, identifier in (("online", "1001"), ("offline", "1002")):
                    db.add(ClientReparseItem(run_id=run_id, side=side, name="selected-file", original_id="old-" + side, parent_id="qa-pid",
                                            production_json="root/source.json", new_ids=[identifier], status="ready", response={}, dtf={}))
                db.commit()
            bodies = {}
            for identifier in ("1001", "1002"):
                bodies[identifier] = {"data": {"total": 1, "records": [{"id": identifier + "-task", "engineeringId": identifier,
                    "taskType": "model-data-preprocess", "status": "COMPLETED", "processInstanceId": "instance-" + identifier,
                    "inputVariables": json.dumps({"name": "fixture", "partName": "fixture"}),
                    "outputVariables": json.dumps({"projectPartTree": "root/tree.json"})}]}}
            def request(source, method, url, body=None, **kwargs):
                if method == "GET":
                    return {"data": {"instance": {"status": "COMPLETED"}}}
                return bodies[body["filter"]["engineeringId"]]
            downloads = []
            def stream(url, dest, **kwargs):
                downloads.append((url, connect_host(__import__("urllib.parse", fromlist=["urlsplit"]).urlsplit(url).hostname)))
                value = {"name": "fixture", "featureCollect": "root/features.json", "children": []} if url.endswith("tree.json") else {"elements": []}
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(json.dumps(value), encoding="utf-8")
            with patch("app.services.client_reparse.request_json", side_effect=request), patch.object(artifacts, "https_stream_to_path", side_effect=stream):
                bodies["1002"]["data"]["records"][0]["status"] = "PROCESSING"
                assert artifacts.prepare_item_json(run_id + 100, env.sources("pre89")[0], ["1002"]) is None
                assert not (artifacts.artifact_dir(run_id + 100, "offline", "1002") / "ready.json").exists()
                bodies["1002"]["data"]["records"][0]["status"] = "COMPLETED"
                source = env.sources("pre89")[0]
                for state in ("RUNNING", "FAILED", "CANCELLED", "TERMINATED"):
                    with patch("app.services.client_reparse.request_json", side_effect=[bodies["1002"], {"data": {"instance": {"status": state}}}]):
                        try:
                            result = artifacts.prepare_item_json(run_id + 100, source, ["1002"])
                        except ValueError as exc:
                            assert state != "RUNNING" and "DTF 流程失败" in str(exc)
                        else:
                            assert state == "RUNNING" and result is None
                    assert not (artifacts.artifact_dir(run_id + 100, "offline", "1002") / "ready.json").exists()
                with patch("app.services.client_reparse.request_json", side_effect=[bodies["1002"], {"data": {"instance": {"state": "COMPLETED"}}}]):
                    assert artifacts.prepare_item_json(run_id + 100, source, ["1002"])
                downloads.clear()
                for source in env.sources("pre89"):
                    identifier = "1002" if source["side"] == "offline" else "1001"
                    assert artifacts.prepare_item_json(run_id, source, [identifier])
            assert len(downloads) == 4 and any(host == "10.20.60.100" for _, host in downloads)
            with sessions() as db:
                assert artifacts.prepared_pair_run(db, "pre89", "1001", "1002") == run_id
                assert artifacts.prepared_pair_run(db, "pre223", "1001", "1002") is None
                single_run = ClientReparseRun(created_by="qa", status="completed", environment="pre89", environment_revision=env.environment_revision(db),
                                             task_id=task_id, data_name="another-file", source_configs=[], created_at=now, heartbeat_at=now)
                db.add(single_run); db.flush(); single_run_id = single_run.id
                for side, identifier in (("online", "2001"), ("offline", "2002")):
                    db.add(ClientReparseItem(run_id=single_run.id, side=side, name="another-file", original_id="old-single-" + side,
                                            parent_id="qa-pid", production_json="root/another.json", new_ids=[identifier], status="ready", response={}, dtf={}))
                db.commit()
                assert artifacts.prepared_pair_run(db, "pre89", "2001", "2002") == single_run_id
                assert artifacts.prepared_pair_run(db, "pre89", "1001", "1002") == run_id
            try:
                artifacts.validate_prepared_pair(run_id, "production", "1001", "1002"); raise AssertionError("Cross-environment snapshot accepted")
            except ValueError:
                pass
            print("PASS complete DTF workflow and recursive OSS snapshots, markers, and environment isolation")

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local", headers={"Cookie": cookie}) as client:
                current = await client.get("/api/client-reparse/environment")
                assert current.status_code == 200 and current.json()["environment"] == "pre89"
                assert (await client.put("/api/client-reparse/environment", json={"environment": "invalid"})).status_code == 422
                async def task_availability():
                    listing = await client.get("/api/tasks", params={"name": "existing"})
                    assert listing.status_code == 200, listing.text
                    return next(item for item in listing.json()["items"] if item["id"] == task_id)
                assert (await task_availability())["comparison_ready"] is True
                for scope_task in (None, task_id):
                    with sessions() as db:
                        active_run = ClientReparseRun(created_by="qa", status="queued", environment="pre89", environment_revision=env.environment_revision(db),
                                                     task_id=scope_task, data_name="selected-file" if scope_task else None, source_configs=[], created_at=now, heartbeat_at=now)
                        db.add(active_run); db.commit(); blocked_run_id = active_run.id
                    for phase in ("queued", "running"):
                        with sessions() as db:
                            db.get(ClientReparseRun, blocked_run_id).status = phase; db.commit()
                        availability = await task_availability()
                        assert availability["comparison_ready"] is False and "重解析" in availability["comparison_block_reason"]
                        blocked = await client.post(f"/api/tasks/{task_id}/execute")
                        assert blocked.status_code == 409 and "重解析" in blocked.text
                    with sessions() as db:
                        db.get(ClientReparseRun, blocked_run_id).status = "failed"
                        db.add(ClientReparseItem(run_id=blocked_run_id, side="online", name="selected-file", original_id="failed-online", parent_id="qa-pid",
                                                production_json="root/failed.json", new_ids=[], status="failed", response={}, dtf={}))
                        db.commit()
                    assert (await task_availability())["comparison_ready"] is False
                    with patch("app.routers.tasks.ensure_catalog", return_value={}):
                        incomplete = await client.post(f"/api/tasks/{task_id}/execute")
                    assert incomplete.status_code == 400 and incomplete.json()["detail"] == env.PREPARE_REQUIRED
                    with sessions() as db:
                        # Only remove this isolated-schema fixture; the older prepared pair is still valid.
                        db.delete(db.get(ClientReparseRun, blocked_run_id)); db.commit()
                assert (await task_availability())["comparison_ready"] is True
                print("PASS batch/single queued and running jobs disable comparison; unfinished attempts cannot reuse an older JSON generation")
                marker = artifacts.artifact_dir(run_id, "online", "1001") / "ready.json"
                saved_marker = marker.read_bytes(); marker.unlink()
                try:
                    assert (await task_availability())["comparison_ready"] is False
                    with patch("app.routers.tasks.ensure_catalog", return_value={}):
                        not_ready = await client.post(f"/api/tasks/{task_id}/execute")
                    assert not_ready.status_code == 400 and not_ready.json()["detail"] == env.PREPARE_REQUIRED
                finally:
                    marker.write_bytes(saved_marker)
                assert (await task_availability())["comparison_ready"] is True
                with patch("app.routers.tasks.ensure_catalog", return_value={}), patch("app.routers.tasks.dispatch_next_for_pair"):
                    executed = await client.post(f"/api/tasks/{task_id}/execute")
                assert executed.status_code == 200, executed.text
                executed_id = executed.json()["execution_id"]
                with sessions() as db:
                    execution = db.get(TaskExecution, executed_id)
                    assert execution.comparison_environment == "pre89" and execution.json_source_run_id == run_id
                with patch.object(worker, "_current_queue", return_value="client_json_small"), patch.object(worker, "touch_pair_run"), \
                     patch.object(worker, "save_pair_bytes"), patch.object(worker, "release_and_dispatch"), patch.object(worker, "release_and_dispatch_ids"), \
                     patch.object(worker, "pair_lock_heartbeat", return_value=nullcontext()), \
                     patch("app.services.private_http._HTTPSConnection", side_effect=AssertionError("Execution attempted HTTP")), \
                     patch("app.services.json_measure.https_content_length", side_effect=AssertionError("Execution attempted HEAD")), \
                     patch("app.compare.json_compare.https_stream_to_path", side_effect=AssertionError("Execution attempted OSS download")):
                    result = worker.execute_test_task.run(executed_id)
                assert result["ok"], result
                with sessions() as db:
                    execution = db.get(TaskExecution, executed_id)
                    report = json.loads(execution.compare_json_result)
                    assert report["result"] == "通过", report
                    assert execution.phase == "done"
                    db.delete(db.get(TestClientData, data_id)); db.commit()
                with patch("app.routers.tasks.ensure_catalog", return_value={}):
                    missing = await client.post(f"/api/tasks/{task_id}/execute")
                assert missing.status_code == 400 and missing.json()["detail"] == env.MISSING_DATA, missing.text
            env.change_environment("production"); env.change_environment("pre89")
            with sessions() as db:
                assert artifacts.prepared_pair_run(db, "pre89", "1001", "1002") is None
            print("PASS API snapshots chosen environment; worker compares only local JSON; deleted data returns exact requested message")
            print("PASS unfinished JSON is blocked and switching away/back invalidates previous prepared generation")
    finally:
        app.dependency_overrides.clear(); app.dependency_overrides.update(original_overrides)
        assert schema.startswith("qa_client_env_") and schema.removeprefix("qa_client_env_").isalnum()
        with sync_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    print("All environment checks passed; isolated schema and temporary files cleaned")


if __name__ == "__main__":
    asyncio.run(main())
