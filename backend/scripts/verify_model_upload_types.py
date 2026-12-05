"""Check model-upload task types without executing remote parsing."""
import asyncio
import importlib
import secrets
import sys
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
from app.models import ClientReparseRun, PlatformUser, TaskExecution, TestClientData, TestTask
from app.services import comparison_environment as environment
from app.services.execution_snapshot import rematch_task_catalog
from app.services.schedule_timing import shanghai_now


async def main():
    schema = "qa_model_types_" + secrets.token_hex(6)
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
        with patch.object(environment, "SyncSessionLocal", sessions), patch.object(importlib.import_module("app.main"), "SessionLocal", async_sessions):
            now = shanghai_now()
            with sessions() as db:
                user = PlatformUser(username="ModelQa" + secrets.token_hex(4), phone="139" + f"{secrets.randbelow(100000000):08d}", password_hash="unused", role="admin", created_at=now)
                data = TestClientData(name="model-fixture", online_engineering_id="model-online", offline_engineering_id="model-offline")
                db.add_all([user, data]); db.commit(); data_id = data.id
                cookie = f"{settings.auth_cookie_name}={issue_session(user.username)}"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local", headers={"Cookie": cookie}) as client:
                tasks = []
                for kind in ("client", "cloud_upload"):
                    response = await client.post("/api/tasks", json={"name": "model-" + kind, "type": "data_upload", "sub_type": kind,
                        "test_client_data_id": data_id, "data_name": "model-fixture"})
                    assert response.status_code == 201, response.text
                    task = response.json(); tasks.append(task)
                    assert task["sub_type"] == kind and task["test_client_data_id"] == data_id
                for value, expected in (("client_upload", "client"), ("cloud_upload", "cloud_upload")):
                    listing = await client.get("/api/tasks", params={"type": value})
                    assert listing.status_code == 200 and listing.json()["total"] == 1, listing.text
                    assert listing.json()["items"][0]["sub_type"] == expected
                cloud = (await client.get("/api/tasks", params={"type": "cloud_upload"})).json()["items"][0]
                assert not cloud["comparison_ready"] and "云上传" in cloud["comparison_block_reason"]
                assert (await client.post(f"/api/tasks/{cloud['id']}/execute")).status_code == 400
                with sessions() as db:
                    task = db.get(TestTask, tasks[0]["id"]); task.status = 2
                    history = TaskExecution(task_id=task.id, phase="done", data_name="history-model", online_engineering_id="old-online", offline_engineering_id="old-offline")
                    db.add(history); db.commit(); execution_id = history.id
                updated = await client.put(f"/api/tasks/{tasks[0]['id']}", json={"name": "model-converted", "type": "data_upload", "sub_type": "cloud_upload"})
                assert updated.status_code == 400 and "只能修改任务名称" in updated.text, updated.text
                renamed = await client.put(f"/api/tasks/{tasks[0]['id']}", json={"name": "model-renamed"})
                assert renamed.status_code == 200 and renamed.json()["status"] == 2 and renamed.json()["sub_type"] == "client", renamed.text
                with sessions() as db:
                    assert db.get(TaskExecution, execution_id).online_engineering_id == "old-online"
                    rematch_task_catalog(db); db.commit()
                    assert all(task.test_client_data_id == data_id for task in db.scalars(select(TestTask)))
                switched_back = await client.put(f"/api/tasks/{tasks[0]['id']}", json={"name": "model-client-again", "sub_type": "client"})
                assert switched_back.status_code == 400, switched_back.text
                bad = await client.post("/api/tasks", json={"name": "projection-still-closed", "type": "projection"})
                assert bad.status_code == 400
                with sessions() as db:
                    active = ClientReparseRun(created_by="qa", status="queued", source_configs=[], created_at=now, heartbeat_at=now)
                    db.add(active); db.commit(); active_id = active.id
                blocked = await client.put(f"/api/tasks/{tasks[0]['id']}", json={"sub_type": "cloud_upload"})
                assert blocked.status_code == 409
                with sessions() as db:
                    db.get(ClientReparseRun, active_id).status = "cancelled"; db.commit()
                environment.change_environment("pre89")
                with sessions() as db:
                    for task in db.scalars(select(TestTask)):
                        assert task.data_name == "model-fixture" and task.test_client_data_id is None and task.online_engineering_id is None
                print("PASS client/cloud creation, type persistence/filtering, client name-only editing, history preservation and catalog rebinding")
                print("PASS cloud execution remains closed; reparse blocks type changes; environment changes invalidate both types' IDs")
    finally:
        app.dependency_overrides.clear(); app.dependency_overrides.update(overrides)
        assert schema.startswith("qa_model_types_") and schema.removeprefix("qa_model_types_").isalnum()
        with sync_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    print("All model upload type checks passed; isolated schema cleaned")


if __name__ == "__main__":
    asyncio.run(main())
