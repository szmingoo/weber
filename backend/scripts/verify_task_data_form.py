"""Check client task name-only edits and duplicate bindings without external requests."""
import asyncio
import secrets
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import delete, func, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import SyncSessionLocal
from app.main import app
from app.models import PlatformUser, TaskExecution, TestClientData, TestTask, TaskStatus, TaskType
from app.services.schedule_timing import shanghai_now


async def main():
    prefix = "task-form-" + secrets.token_hex(6)
    data_ids = []
    user_id = None
    try:
        with SyncSessionLocal() as db:
            user = PlatformUser(username="FormQa" + secrets.token_hex(6), phone="139" + f"{secrets.randbelow(100000000):08d}",
                                password_hash="unused", role="admin", created_at=shanghai_now())
            db.add(user); db.flush(); user_id = user.id
            cookie = f"{settings.auth_cookie_name}={issue_session(user.username)}"
            for index in range(4):
                data = TestClientData(name=f"{prefix}-file-{index}", project_part_file_type="STEP",
                                      online_engineering_id=f"qa-online-{index}", offline_engineering_id=f"qa-offline-{index}")
                db.add(data); db.flush(); data_ids.append(data.id)
            db.commit()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local", headers={"Cookie": cookie}) as client:
            payload = {"name": prefix, "type": "data_upload", "sub_type": "client",
                       "test_client_data_id": data_ids[0], "data_name": f"{prefix}-file-0"}
            created = await client.post("/api/tasks", json=payload)
            assert created.status_code == 201, created.text
            task_id = created.json()["id"]
            assert created.json()["test_client_data_id"] == data_ids[0]
            assert created.json()["data_name"] == f"{prefix}-file-0"
            with SyncSessionLocal() as db:
                task = db.get(TestTask, task_id)
                assert (task.online_engineering_id, task.offline_engineering_id) == ("qa-online-0", "qa-offline-0")
            print("PASS task and selected data saved together, including both engineering IDs")

            async def available():
                with patch("app.routers.tasks.sync_catalog", return_value={"unchanged": 1}):
                    response = await client.get("/api/tasks/available-data", params={"name": prefix})
                assert response.status_code == 200, response.text
                return {row["id"]: row for row in response.json()["items"]}

            assert (await available())[data_ids[0]]["is_associated"]
            assert not (await available())[data_ids[1]]["is_associated"]
            duplicate = await client.post("/api/tasks", json={**payload, "name": prefix + "-duplicate"})
            assert duplicate.status_code == 409 and "已关联" in duplicate.text, duplicate.text

            invalid = await client.post("/api/tasks", json={**payload, "name": prefix + "-invalid", "test_client_data_id": 2147483647, "data_name": prefix + "-missing"})
            assert invalid.status_code == 404, invalid.text
            with SyncSessionLocal() as db:
                assert db.scalar(select(func.count()).select_from(TestTask).where(TestTask.name == prefix + "-invalid")) == 0
            rematched = await client.post("/api/tasks", json={**payload, "name": prefix + "-rematched", "test_client_data_id": 2147483647, "data_name": f"{prefix}-file-1"})
            assert rematched.status_code == 201 and rematched.json()["test_client_data_id"] == data_ids[1], rematched.text
            print("PASS missing data leaves no orphan task; refreshed catalog IDs rematch by file name")

            with SyncSessionLocal() as db:
                db.get(TestTask, task_id).status = TaskStatus.COMPLETED
                snapshot = TaskExecution(task_id=task_id, phase="done", data_name=f"{prefix}-file-0",
                                         online_engineering_id="qa-online-0", offline_engineering_id="qa-offline-0")
                db.add(snapshot); db.commit(); snapshot_id = snapshot.id
            updated = await client.put(f"/api/tasks/{task_id}", json={"name": prefix + "-edited", "test_client_data_id": data_ids[1], "data_name": f"{prefix}-file-1"})
            assert updated.status_code == 400 and "只能修改任务名称" in updated.text, updated.text
            for forbidden in [{"sub_type": "cloud_upload"}, {"type": "data_upload", "sub_type": "client"},
                              {"test_client_data_id": None}, {"data_name": f"{prefix}-file-1"}]:
                response = await client.put(f"/api/tasks/{task_id}", json={"name": prefix + "-must-not-save", **forbidden})
                assert response.status_code == 400, response.text
            assert (await client.post(f"/api/tasks/{task_id}/data", json={"test_client_data_id": data_ids[1]})).status_code == 400
            renamed = await client.put(f"/api/tasks/{task_id}", json={"name": prefix + "-edited"})
            assert renamed.status_code == 200 and renamed.json()["test_client_data_id"] == data_ids[0] and renamed.json()["status"] == TaskStatus.COMPLETED
            with SyncSessionLocal() as db:
                assert db.get(TestTask, task_id).online_engineering_id == "qa-online-0"
                assert db.get(TaskExecution, snapshot_id).online_engineering_id == "qa-online-0"
            invalid_update = await client.put(f"/api/tasks/{task_id}", json={"name": prefix + "-rollback", "test_client_data_id": 2147483647})
            assert invalid_update.status_code == 400
            with SyncSessionLocal() as db:
                task = db.get(TestTask, task_id)
                assert task.name == prefix + "-edited" and task.test_client_data_id == data_ids[0]
                task.status = TaskStatus.RUNNING; db.commit()
            busy = await client.put(f"/api/tasks/{task_id}", json={"name": prefix, "test_client_data_id": data_ids[0]})
            assert busy.status_code == 400 and "执行中" in busy.text
            print("PASS only the name can change; both binding APIs reject changes; type, data, status and history are preserved")

            with patch("app.routers.tasks.compare_gate_async", AsyncMock(return_value=False)):
                blocked = await client.post("/api/tasks", json=payload)
                blocked_edit = await client.put(f"/api/tasks/{task_id}", json={"name": prefix, "test_client_data_id": data_ids[0]})
                assert blocked.status_code == blocked_edit.status_code == 409
            legacy = await client.post("/api/tasks", json={"name": prefix + "-legacy", "type": "data_upload", "sub_type": "client"})
            assert legacy.status_code == 201 and legacy.json()["test_client_data_id"] is None
            listing = await client.get("/api/tasks", params={"name": prefix, "page_size": 1})
            assert listing.json()["items"][0]["id"] != task_id
            assert (await available())[data_ids[0]]["is_associated"]
            concurrent = await asyncio.gather(*[client.post("/api/tasks", json={**payload, "name": prefix + f"-concurrent-{index}",
                "test_client_data_id": data_ids[2], "data_name": f"{prefix}-file-2"}) for index in range(2)])
            assert sorted(response.status_code for response in concurrent) == [201, 409], [response.text for response in concurrent]
            with SyncSessionLocal() as db:
                assert db.scalar(select(func.count()).select_from(TestTask).where(TestTask.name.startswith(prefix + "-concurrent-"))) == 1
                row = db.get(TestTask, rematched.json()["id"])
                row.test_client_data_id = row.online_engineering_id = row.offline_engineering_id = None
                for kind in ("cloud", "deleted", "system"):
                    db.add(TestTask(name=prefix + "-" + kind, type=TaskType.DATA_UPLOAD, sub_type="cloud_upload" if kind == "cloud" else "client",
                        status=0, delete=kind == "deleted", system_owned=kind == "system", config={}, created_at=shanghai_now(), updated_at=shanghai_now(),
                        test_client_data_id=data_ids[3], data_name=f"{prefix}-file-3"))
                db.commit()
            flags = await available()
            assert flags[data_ids[1]]["is_associated"] and not flags[data_ids[3]]["is_associated"]
            assert (await client.post("/api/tasks", json={**payload, "test_client_data_id": data_ids[1], "data_name": f"{prefix}-file-1"})).status_code == 409
            client_only = await client.post("/api/tasks", json={**payload, "name": prefix + "-client-only", "test_client_data_id": data_ids[3], "data_name": f"{prefix}-file-3"})
            assert client_only.status_code == 201, client_only.text
            assert (await client.delete(f"/api/tasks/{task_id}")).status_code == 204
            assert not (await available())[data_ids[0]]["is_associated"]
            assert (await client.post("/api/tasks", json={**payload, "name": prefix + "-reused"})).status_code == 201
            print("PASS duplicate guard across pages and concurrent requests, stable-name matching and reuse after delete; cloud/hidden tasks excluded")
    finally:
        with SyncSessionLocal() as db:
            owned_tasks = select(TestTask.id).where(TestTask.name.startswith(prefix))
            db.execute(delete(TaskExecution).where(TaskExecution.task_id.in_(owned_tasks)))
            db.execute(delete(TestTask).where(TestTask.name.startswith(prefix)))
            if data_ids:
                db.execute(delete(TestClientData).where(TestClientData.id.in_(data_ids)))
            if user_id is not None:
                db.execute(delete(PlatformUser).where(PlatformUser.id == user_id))
            db.commit()
    print("All task form checks passed; temporary fixtures cleaned")


if __name__ == "__main__":
    asyncio.run(main())
