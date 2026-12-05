"""Exercise frame uploads and task management using an isolated DB and directory."""
import asyncio
import importlib
import secrets
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.main import app
from app.models import FrameComparisonRun, FrameReparseRun, FrameUploadFile, FrameUploadTask, PlatformRoleModuleVisibility, PlatformUser, TestTask
from app.services.frame_upload_storage import ensure_frame_directories, resolve_file
from app.services.schedule_timing import shanghai_now

BASE = "/api/frame-upload"


async def main():
    schema = "qa_frame_" + secrets.token_hex(6)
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
        with tempfile.TemporaryDirectory(prefix="frame-upload-check-") as folder, \
             patch.object(settings, "frame_upload_dir", folder), patch.object(settings, "frame_upload_max_bytes", 1024), \
             patch.object(importlib.import_module("app.main"), "SessionLocal", async_sessions):
            ensure_frame_directories()
            assert (Path(folder) / "cad").is_dir() and (Path(folder) / "catia").is_dir()
            with sessions() as db:
                admin = PlatformUser(username="FrameQa" + secrets.token_hex(4), phone="138" + f"{secrets.randbelow(100000000):08d}", password_hash="unused", role="admin", created_at=shanghai_now())
                restricted = PlatformUser(username="NoFrame" + secrets.token_hex(4), phone="139" + f"{secrets.randbelow(100000000):08d}", password_hash="unused", role="restricted", created_at=shanghai_now())
                db.add_all([admin, restricted, PlatformRoleModuleVisibility(role="restricted", modules=["/dashboard"])])
                db.commit()
                cookie = f"{settings.auth_cookie_name}={issue_session(admin.username)}"
                restricted_cookie = f"{settings.auth_cookie_name}={issue_session(restricted.username)}"
            transport = httpx.ASGITransport(app)
            async with httpx.AsyncClient(transport=transport, base_url="http://local", headers={"Cookie": cookie}) as client:
                config = await client.get(BASE + "/config")
                assert config.status_code == 200 and config.json()["max_file_bytes"] == 1024
                records = []
                for kind in ("cad", "cad", "catia"):
                    content = f"fixture-{kind}-{len(records)}".encode()
                    uploaded = await client.post(BASE + "/files", data={"frame_type": kind}, files={"file": ("同名图框.dwg", content)})
                    assert uploaded.status_code == 201, uploaded.text
                    record = uploaded.json(); records.append(record)
                    assert record["frame_type"] == kind and record["size"] == len(content)
                    with sessions() as db:
                        row = db.get(FrameUploadFile, record["id"])
                        assert row.stored_path.startswith(kind + "/") and resolve_file(row.stored_path).read_bytes() == content
                assert len(list((Path(folder) / "cad").iterdir())) == 2
                for invalid_type, content in (("cad", b""), ("cad", b"x" * 1025), ("invalid", b"ok")):
                    rejected = await client.post(BASE + "/files", data={"frame_type": invalid_type}, files={"file": ("bad.dwg", content)})
                    assert rejected.status_code in (413, 422), rejected.text
                assert sum(len(list((Path(folder) / kind).iterdir())) for kind in ("cad", "catia")) == 3
                with sessions() as db:
                    assert db.scalar(select(func.count()).select_from(FrameUploadFile)) == 3
                try:
                    resolve_file("../outside"); raise AssertionError("Escaped frame directory")
                except ValueError:
                    pass
                listing = (await client.get(BASE + "/files", params={"frame_type": "cad", "page_size": 1})).json()
                assert listing["total"] == 2 and len(listing["items"]) == 1
                print("PASS CAD/CATIA directory routing, duplicate filenames, byte integrity, file paging, upload bounds and path containment")

                tasks = []
                for index in (0, 2):
                    file = records[index]
                    response = await client.post(BASE + "/tasks", json={"name": f"任务{index}", "task_type": file["frame_type"], "file_id": file["id"]})
                    assert response.status_code == 201, response.text
                    task = response.json(); tasks.append(task)
                    assert task["status"] == 0 and task["parse_status"] == "pending" and not task["comparison_ready"]
                for file_id in (records[0]["id"], records[1]["id"]):
                    duplicate = await client.post(BASE + "/tasks", json={"name": "重复CAD类型", "task_type": "cad", "file_id": file_id})
                    assert duplicate.status_code == 409 and "已存在" in duplicate.text, duplicate.text
                filtered = (await client.get(BASE + "/tasks", params={"name": "不存在的任务"})).json()
                assert not filtered["items"] and set(filtered["used_types"]) == {"cad", "catia"}
                all_files = (await client.get(BASE + "/files", params={"frame_type": "cad", "page_size": 100})).json()["items"]
                assert next(row for row in all_files if row["id"] == records[0]["id"])["references"] == 1
                edit_files = (await client.get(BASE + "/files", params={"frame_type": "cad", "exclude_task_id": tasks[0]["id"]})).json()["items"]
                assert next(row for row in edit_files if row["id"] == records[0]["id"])["references"] == 0

                for payload in (
                    {"name": " ", "task_type": "cad", "file_id": records[0]["id"]},
                    {"name": "错类型", "task_type": "catia", "file_id": records[0]["id"]},
                    {"name": "不存在", "task_type": "cad", "file_id": 999999},
                    {"name": "不能绕过解析", "task_type": "cad", "file_id": records[0]["id"], "parse_status": "completed"},
                    {"name": "不能多选", "task_type": "cad", "file_id": [records[0]["id"], records[1]["id"]]},
                ):
                    assert (await client.post(BASE + "/tasks", json=payload)).status_code in (400, 422)
                with sessions() as db:
                    missing = db.get(FrameUploadFile, records[1]["id"])
                    resolve_file(missing.stored_path).unlink()
                assert (await client.post(BASE + "/tasks", json={"name": "文件被删", "task_type": "cad", "file_id": records[1]["id"]})).status_code == 400
                with sessions() as db:
                    resolve_file(db.get(FrameUploadFile, records[1]["id"]).stored_path).write_bytes(b"fixture-cad-1")
                selected = (await client.get(BASE + "/tasks", params={"name": "任务2"})).json()
                assert selected["total"] == 1 and selected["items"][0]["id"] == tasks[1]["id"]
                assert (await client.get(BASE + "/tasks", params={"task_type": "catia"})).json()["total"] == 1
                assert (await client.get(BASE + "/tasks", params={"status": 0})).json()["total"] == 2
                assert (await client.get(BASE + "/tasks", params={"status": 1})).json()["total"] == 0
                assert (await client.get(BASE + "/tasks", params={"name": "%"})).json()["total"] == 0
                with sessions() as db:
                    row = db.get(FrameUploadTask, tasks[0]["id"]); row.updated_at = datetime(2026, 1, 2, 23, 59, 59); db.commit()
                bounded = (await client.get(BASE + "/tasks", params={"start_date": "2026-01-02", "end_date": "2026-01-02"})).json()
                assert bounded["total"] == 1 and bounded["items"][0]["id"] == tasks[0]["id"]
                assert (await client.get(BASE + "/tasks", params={"start_date": "2026-01-03", "end_date": "2026-01-02"})).status_code == 422
                assert (await client.get(BASE + "/tasks", params={"end_date": "9999-12-31"})).status_code == 200

                for forbidden in ({"task_type": "catia"}, {"file_id": None}, {"parse_status": "completed"}):
                    rejected = await client.put(BASE + f"/tasks/{tasks[0]['id']}", json={"name": "不能保存", "file_id": records[0]["id"], "version": 1, **forbidden})
                    assert rejected.status_code == 422, rejected.text
                assert (await client.put(BASE + f"/tasks/{tasks[0]['id']}", json={"name": "缺少数据", "version": 1})).status_code == 422
                with sessions() as db:
                    now = shanghai_now()
                    row = db.get(FrameUploadTask, tasks[0]["id"]); row.status, row.parse_status = 2, "completed"
                    parsed = FrameReparseRun(task_id=row.id, status="completed", environment="fixture", environment_revision=0,
                        created_by="qa", file_snapshot={"id": records[0]["id"], "name": records[0]["name"]}, created_at=now, heartbeat_at=now)
                    db.add(parsed); db.flush()
                    report = FrameComparisonRun(task_id=row.id, reparse_run_id=parsed.id, status="completed", environment="fixture",
                        environment_revision=0, created_by="qa", file_snapshot={"id": records[0]["id"]}, report={"has_differences": False}, created_at=now, heartbeat_at=now)
                    db.add(report); db.commit(); parse_id, report_id = parsed.id, report.id
                renamed = await client.put(BASE + f"/tasks/{tasks[0]['id']}", json={"name": "  修改名称  ", "file_id": records[0]["id"], "version": 1})
                assert renamed.status_code == 200 and renamed.json()["name"] == "修改名称", renamed.text
                assert renamed.json()["status"] == 2 and renamed.json()["parse_status"] == "completed" and renamed.json()["version"] == 2
                edited = await client.put(BASE + f"/tasks/{tasks[0]['id']}", json={"name": "更换数据", "file_id": records[1]["id"], "version": 2})
                assert edited.status_code == 200, edited.text
                assert edited.json()["task_type"] == "cad" and edited.json()["file_id"] == records[1]["id"] and edited.json()["version"] == 3
                assert edited.json()["status"] == 0 and edited.json()["parse_status"] == "pending" and not edited.json()["comparison_ready"]
                with sessions() as db:
                    assert db.get(FrameReparseRun, parse_id).file_snapshot["id"] == records[0]["id"]
                    assert db.get(FrameComparisonRun, report_id).file_snapshot["id"] == records[0]["id"]
                wrong_type = await client.put(BASE + f"/tasks/{tasks[0]['id']}", json={"name": "无效更换", "file_id": records[2]["id"], "version": 3})
                assert wrong_type.status_code == 400
                assert (await client.put(BASE + f"/tasks/{tasks[0]['id']}", json={"name": "过期修改", "file_id": records[0]["id"], "version": 1})).status_code == 409
                with sessions() as db:
                    assert db.get(FrameUploadTask, tasks[0]["id"]).name == "更换数据"
                    db.get(FrameUploadTask, tasks[1]["id"]).status = 1
                    db.get(FrameUploadTask, tasks[0]["id"]).parse_status = "queued"; db.commit()
                assert (await client.put(BASE + f"/tasks/{tasks[0]['id']}", json={"name": "忙碌修改", "file_id": records[0]["id"], "version": 3})).status_code == 409
                assert (await client.delete(BASE + f"/tasks/{tasks[1]['id']}", params={"version": 1})).status_code == 409
                with sessions() as db:
                    db.get(FrameUploadTask, tasks[0]["id"]).parse_status = "pending"; db.commit()
                assert (await client.delete(BASE + f"/tasks/{tasks[0]['id']}", params={"version": 3})).status_code == 204
                assert (await client.get(BASE + "/tasks")).json()["used_types"] == ["catia"]
                attempts = await asyncio.gather(*[client.post(BASE + "/tasks", json={"name": f"并发新建-{index}", "task_type": "cad", "file_id": records[index]["id"]}) for index in range(2)])
                assert sorted(response.status_code for response in attempts) == [201, 409], [response.text for response in attempts]
                winner = next(response.json() for response in attempts if response.status_code == 201)
                assert (await client.delete(BASE + f"/tasks/{winner['id']}", params={"version": winner["version"]})).status_code == 204
                with sessions() as db:
                    assert db.scalar(select(func.count()).select_from(TestTask)) == 0
                print("PASS one live task per CAD/CATIA type, global availability despite filters, concurrent different-file creates and reuse after delete")
                print("PASS required editable data, immutable type, self-selection, parse invalidation, optimistic conflicts and immutable history")
                management = "/api/project-config/frame-data"
                uploaded = await client.post(management, data={"frame_type": "cad"}, files={"file": ("managed-frame.dwg", b"physical-delete-fixture")})
                assert uploaded.status_code == 201, uploaded.text
                managed_id = uploaded.json()["id"]
                task = await client.post(BASE + "/tasks", json={"name": "managed-task", "task_type": "cad", "file_id": managed_id})
                task_id = task.json()["id"]
                assert (await client.get(BASE + f"/tasks/{task_id}/validate-data")).json()["valid"] is True
                listed = (await client.get(management, params={"name": "managed-frame"})).json()
                assert listed["total"] == 1 and listed["items"][0]["references"] == 1
                with sessions() as db:
                    managed_path = resolve_file(db.get(FrameUploadFile, managed_id).stored_path)
                with patch("pathlib.Path.unlink", side_effect=PermissionError("fixture")):
                    failed = await client.delete(management + f"/{managed_id}")
                    assert failed.status_code == 503
                assert managed_path.is_file()
                with sessions() as db:
                    assert db.get(FrameUploadFile, managed_id).deleted is False
                removed = await client.delete(management + f"/{managed_id}")
                assert removed.status_code == 204, removed.text
                assert not managed_path.exists()
                assert (await client.delete(management + f"/{managed_id}")).status_code == 204
                assert (await client.get(management, params={"name": "managed-frame"})).json()["total"] == 0
                assert all(row["id"] != managed_id for row in (await client.get(BASE + "/files")).json()["items"])
                missing = await client.get(BASE + f"/tasks/{task_id}/validate-data")
                assert missing.status_code == 400 and "图框数据不存在" in missing.json()["detail"]
                assert (await client.post(BASE + "/tasks", json={"name": "deleted-file", "task_type": "cad", "file_id": managed_id})).status_code == 400
                listed_task = (await client.get(BASE + "/tasks", params={"name": "managed-task"})).json()["items"][0]
                assert listed_task["file"]["deleted"] is True
                invalid_edit = await client.put(BASE + f"/tasks/{task_id}", json={"name": "managed-task-renamed", "file_id": managed_id, "version": listed_task["version"]})
                assert invalid_edit.status_code == 400, invalid_edit.text
                # Re-uploading the same name must never silently replace a task's selected file.
                replacement = await client.post(management, data={"frame_type": "cad"}, files={"file": ("managed-frame.dwg", b"replacement")})
                assert replacement.status_code == 201 and replacement.json()["id"] != managed_id
                assert (await client.get(BASE + f"/tasks/{task_id}/validate-data")).status_code == 400
                recovered = await client.put(BASE + f"/tasks/{task_id}", json={"name": "managed-task-recovered", "file_id": replacement.json()["id"], "version": listed_task["version"]})
                assert recovered.status_code == 200 and recovered.json()["file_id"] == replacement.json()["id"], recovered.text
                assert (await client.get(BASE + f"/tasks/{task_id}/validate-data")).json()["valid"]
                assert (await client.delete(management + f"/{records[2]['id']}")).status_code == 409  # Referencing task is running.
                print("PASS project frame management uses the shared pool; physical deletion removes bytes; missing/deleted files block reparse validation; same-name replacements stay isolated")
            async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
                assert (await client.get(BASE + "/tasks")).status_code == 401
                assert (await client.get(BASE + "/files", headers={"Cookie": restricted_cookie})).status_code == 403
                denied = await client.post(BASE + "/files", headers={"Cookie": restricted_cookie}, data={"frame_type": "cad"}, files={"file": ("denied.dwg", b"deny")})
                assert denied.status_code == 403
                assert (await client.delete(f"/api/project-config/frame-data/{records[0]['id']}", headers={"Cookie": restricted_cookie})).status_code == 403
            print("PASS data-comparison module permissions protect files and tasks")
    finally:
        app.dependency_overrides.clear(); app.dependency_overrides.update(overrides)
        assert schema.startswith("qa_frame_") and schema.removeprefix("qa_frame_").isalnum()
        with sync_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    print("All frame upload checks passed; temporary database/files cleaned")


if __name__ == "__main__":
    asyncio.run(main())
