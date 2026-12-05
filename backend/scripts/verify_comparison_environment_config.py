"""Isolated configuration/API checks; all remote reparse requests are mocked."""
import asyncio
import importlib
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.main import app
from app.models import ClientReparseItem, ClientReparseRun, PlatformRoleModuleVisibility, PlatformUser, TaskExecution, TestClientData, TestTask
from app.services import comparison_environment as env
from app.services import client_reparse as reparse
from app.services.client_json_artifacts import prepared_pair_run
from app.services.private_http import connect_host, host_scope
from app.services.schedule_timing import shanghai_now

URL = "/api/project-config/comparison-environments"


async def main():
    schema = "qa_env_config_" + secrets.token_hex(6)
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
    try:
        Base.metadata.create_all(qa_engine)
        with patch.object(env, "SyncSessionLocal", sessions), patch.object(reparse, "SyncSessionLocal", sessions), \
             patch.object(importlib.import_module("app.main"), "SessionLocal", async_sessions), \
             patch("app.workers.data_sync.catalog_sync_in_progress", return_value=False), \
             patch.object(settings, "online_data_access_token", "public-fixture"), patch.object(settings, "offline_data_access_token", "private-fixture"):
            now = shanghai_now()
            with sessions() as db:
                admin = PlatformUser(username="ConfigQa" + secrets.token_hex(4), phone="138" + f"{secrets.randbelow(100000000):08d}", password_hash="unused", role="admin", created_at=now)
                viewer = PlatformUser(username="ViewQa" + secrets.token_hex(4), phone="139" + f"{secrets.randbelow(100000000):08d}", password_hash="unused", role="tester", created_at=now)
                db.add_all([admin, viewer, PlatformRoleModuleVisibility(role="tester", modules=["/tasks"])])
                db.commit()
                admin_cookie = f"{settings.auth_cookie_name}={issue_session(admin.username)}"
                viewer_cookie = f"{settings.auth_cookie_name}={issue_session(viewer.username)}"
            transport = httpx.ASGITransport(app)
            async with httpx.AsyncClient(transport=transport, base_url="http://local", headers={"Cookie": admin_cookie}) as client:
                value = (await client.get(URL)).json()
                assert value["selected_ids"] == ["test", "production"] and len(value["items"]) == 4
                production = next(item for item in value["items"] if item["id"] == "production")
                assert production["name"] == "线上" and production["hosts"] == "" and production["source"] == "public"
                assert env.sources("production")[1]["hosts"] == {}
                assert "pre223" in value["host_conflicts"]["pre89"]
                assert value["host_conflicts"]["production"] == []
                version = value["version"]
                invalid = await client.post(URL, json={"name": "bad", "hosts": "invalid api.designorder.cn", "version": version})
                assert invalid.status_code == 409
                assert env.parse_hosts("# test\n10.0.0.1 api.designorder.cn dtf.designorder.cn # ok") == {"api.designorder.cn": "10.0.0.1", "dtf.designorder.cn": "10.0.0.1"}
                assert env.parse_hosts("::1 api.example.com")["api.example.com"] == "::1"
                for hosts in ("10.0.0.1 a.cn\n10.0.0.2 a.cn", "10.0.0.1 https://a.cn", "10.0.0.1 a.cn:443"):
                    try:
                        env.parse_hosts(hosts); raise AssertionError("Invalid hosts accepted")
                    except ValueError:
                        pass
                added = await client.post(URL, json={"name": "自定义预发", "source": "public", "hosts": "10.0.0.8 api.designorder.cn dtf.designorder.cn", "version": version})
                assert added.status_code == 201, added.text
                value = added.json()
                custom = value["items"][-1]
                assert value["revision"] == 0
                stale = await client.put(URL + "/selection", json={"selected_ids": ["pre89", "pre223"], "version": version})
                assert stale.status_code == 409
                duplicate = await client.post(URL, json={"name": "自定义预发", "source": "public", "hosts": "", "version": value["version"]})
                assert duplicate.status_code == 409
                for ids in (["pre89"], ["pre89", "pre89"], ["pre89", "missing"], ["pre89", "pre223", "production"]):
                    rejected = await client.put(URL + "/selection", json={"selected_ids": ids, "version": value["version"]})
                    assert rejected.status_code in (409, 422)
                for ids in (["pre89", "pre223"], ["pre89", custom["id"]]):
                    rejected = await client.put(URL + "/selection", json={"selected_ids": ids, "version": value["version"]})
                    assert rejected.status_code == 409 and "相同域名指向不同 IP" in rejected.json()["detail"], rejected.text
                unchanged = (await client.get(URL)).json()
                assert unchanged["selected_ids"] == value["selected_ids"] and unchanged["version"] == value["version"]
                # Matching API/DTF entries are allowed, including normalized domain names.
                shared = await client.post(URL, json={"name": "相同映射", "source": "public", "hosts": "47.103.98.89 API.DESIGNORDER.CN. dtf.designorder.cn", "version": value["version"]})
                assert shared.status_code == 201, shared.text
                value = shared.json(); shared_id = value["items"][-1]["id"]
                assert shared_id not in value["host_conflicts"]["pre89"]
                allowed = await client.put(URL + "/selection", json={"selected_ids": ["pre89", shared_id], "version": value["version"]})
                assert allowed.status_code == 200, allowed.text
                value = allowed.json()
                # Full SwitchHosts profiles share auxiliary domains; they must not block test/pre-release pairs.
                for identifier, address in (("test", "10.20.60.100"), ("pre89", "47.103.98.89"), ("pre223", "47.102.138.223")):
                    profile = next(item for item in value["items"] if item["id"] == identifier)
                    updated = await client.put(URL + "/" + identifier, json={"name": profile["name"], "source": profile["source"],
                        "hosts": profile["hosts"] + f"\n{address} fileview.jeecg.com fileviewhttp.jeecg.com api4.designorder.cn", "version": value["version"]})
                    assert updated.status_code == 200, updated.text
                    value = updated.json()
                assert value["host_conflicts"]["test"] == []
                assert value["host_conflicts"]["production"] == []
                for pair_ids in (("test", "pre89"), ("test", "pre223"), ("test", "production"), ("pre89", "production"), ("pre223", "production"), ("pre89", "pre223")):
                    for ids in (list(pair_ids), list(reversed(pair_ids))):
                        response = await client.put(URL + "/selection", json={"selected_ids": ids, "version": value["version"]})
                        if set(ids) == {"pre89", "pre223"}:
                            assert response.status_code == 409 and "相同域名指向不同 IP" in response.json()["detail"], response.text
                        else:
                            assert response.status_code == 200, response.text
                            value = response.json()
                            assert value["selected_ids"] == ids
                print("PASS all six built-in environment pairs in both orders: only pre89/pre223 conflict; shared fileview/api4 hosts are ignored")
                with sessions() as db:
                    data = TestClientData(name="selected", online_engineering_id="old-right", offline_engineering_id="old-left")
                    db.add(data); db.flush()
                    task = TestTask(name="task", data_name="selected", type="data_upload", sub_type="client", test_client_data_id=data.id,
                                    online_engineering_id=data.online_engineering_id, offline_engineering_id=data.offline_engineering_id, created_at=now, updated_at=now)
                    db.add(task); db.commit(); task_id = task.id
                chosen = await client.put(URL + "/selection", json={"selected_ids": ["pre89", "production"], "version": value["version"]})
                assert chosen.status_code == 200, chosen.text
                value = chosen.json(); pair = value["environment"]; revision = value["revision"]
                assert value["labels"] == {"offline": "预发环境89", "online": "线上"}
                assert (await client.get("/api/client-reparse/environment")).json()["environment"] == pair
                with sessions() as db:
                    task = db.get(TestTask, task_id)
                    assert task.data_name == "selected" and task.test_client_data_id is None and task.status == 0
                    assert db.scalar(select(TestClientData)) is None
                def route(source):
                    with host_scope(source["hosts"]):
                        return (connect_host("api.designorder.cn"), connect_host("dtf.designorder.cn"), source["pid"], source["token"])
                with ThreadPoolExecutor(max_workers=2) as pool:
                    routes = list(pool.map(route, env.sources()))
                assert routes[0][:2] == ("47.103.98.89", "47.103.98.89")
                assert routes[1][:2] == ("api.designorder.cn", "dtf.designorder.cn")
                assert all(row[2:] == (settings.online_data_pid, "public-fixture") for row in routes)
                # Editing a selected environment cannot introduce a hosts conflict or invalidate data.
                conflict_edit = await client.put(URL + "/production", json={"name": "线上", "source": "public", "hosts": "10.0.0.9 api.designorder.cn", "version": value["version"]})
                assert conflict_edit.status_code == 409 and "相同域名指向不同 IP" in conflict_edit.json()["detail"], conflict_edit.text
                unchanged = (await client.get(URL)).json()
                assert unchanged["version"] == value["version"] and unchanged["revision"] == value["revision"]
                assert next(item for item in unchanged["items"] if item["id"] == "production")["hosts"] == ""
                print("PASS API/DTF conflicts reject selection/edits; matching mappings and empty production hosts are allowed; public/public routing remains independent")

                sources = env.sources()
                catalogs = [[{"id": side + "-old", "name": "selected", "type": "file", "pid": source["pid"], "projectPart_production_json": "root/fixture.json"}]
                            for side, source in zip(("offline", "online"), sources)]
                with patch.object(reparse, "prepare", return_value=(sources, catalogs)), patch("app.workers.client_reparse.reparse_clients_job.apply_async"):
                    response = await client.post("/api/client-reparse/runs", json={"environment": pair, "revision": revision})
                assert response.status_code == 202, response.text
                run_id = response.json()["id"]
                assert response.json()["environment_labels"] == value["labels"]
                for status in ("queued", "running"):
                    with sessions() as db:
                        run = db.get(ClientReparseRun, run_id); run.status = status; db.commit()
                    blocked = await client.put(URL + "/selection", json={"selected_ids": ["test", "production"], "version": value["version"]})
                    assert blocked.status_code == 409
                    blocked_edit = await client.put(URL + "/pre89", json={"name": "changed", "source": "public", "hosts": "", "version": value["version"]})
                    assert blocked_edit.status_code == 409
                with sessions() as db:
                    run = db.get(ClientReparseRun, run_id)
                    assert run.source_configs[0]["hosts"]["api.designorder.cn"] == "47.103.98.89"
                    assert run.source_configs[1]["hosts"] == {}
                    assert all("token" not in source for source in run.source_configs)
                    run.status = "completed"; run.source_configs = []
                    for item in db.scalars(select(ClientReparseItem).where(ClientReparseItem.run_id == run_id)):
                        item.status = "ready"; item.new_ids = ["new-" + item.side]
                    execution = TaskExecution(task_id=task_id, phase="done", comparison_environment=pair, environment_labels=value["labels"])
                    db.add(execution); db.commit(); execution_id = execution.id
                    assert prepared_pair_run(db, pair, "new-online", "new-offline") == run_id
                # Changing an active environment's hosts invalidates old JSON even for the same IDs.
                renamed = await client.put(URL + "/pre89", json={"name": "预发环境89新版", "source": "public", "hosts": "47.103.98.90 api.designorder.cn dtf.designorder.cn", "version": value["version"]})
                assert renamed.status_code == 200, renamed.text
                value = renamed.json()
                assert value["revision"] > revision
                with sessions() as db:
                    assert prepared_pair_run(db, pair, "new-online", "new-offline") is None
                    assert db.get(TaskExecution, execution_id).environment_labels["offline"] == "预发环境89"
                assert reparse.run_view(run_id)["environment_labels"]["offline"] == "预发环境89"
                removed_selected = await client.delete(URL + "/pre89", params={"version": value["version"]})
                assert removed_selected.status_code == 409
                # Source credentials follow the environment, rather than the left/right position.
                chosen = await client.put(URL + "/selection", json={"selected_ids": [custom["id"], "test"], "version": value["version"]})
                assert chosen.status_code == 200, chosen.text
                value = chosen.json(); left, right = env.sources()
                assert left["hosts"]["api.designorder.cn"] == "10.0.0.8" and left["token"] == "public-fixture"
                assert right["hosts"]["api.private.designorder.cn"] == "10.20.60.100" and right["token"] == "private-fixture"
                removed = await client.delete(URL + "/pre223", params={"version": value["version"]})
                assert removed.status_code == 200, removed.text
                print("PASS reparse captures selected hosts/names; active jobs block changes; edits invalidate JSON; historical names survive; reversed/custom environments work")
            async with httpx.AsyncClient(transport=transport, base_url="http://local", headers={"Cookie": viewer_cookie}) as client:
                assert (await client.get("/api/client-reparse/environment")).status_code == 200
                assert (await client.get(URL)).status_code == 403
                assert (await client.put("/api/client-reparse/environment", json={"environment": "production"})).status_code == 403
            print("PASS configuration permissions remain separate from data-comparison permissions")
    finally:
        app.dependency_overrides.clear(); app.dependency_overrides.update(original)
        assert schema.startswith("qa_env_config_") and schema.removeprefix("qa_env_config_").isalnum()
        with sync_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    print("All environment configuration checks passed; isolated schema cleaned")


if __name__ == "__main__":
    asyncio.run(main())
