"""Isolated acceptance: save -> design -> capture -> compare, with a real local login."""
import asyncio
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
import secrets
import tempfile
import threading
from unittest.mock import patch

import verify_design_automation as f
from app.services import design_workflow as worker

async def main():
    site = f.ThreadingHTTPServer(("0.0.0.0", 0), f.Site)
    thread = threading.Thread(target=site.serve_forever, daemon=True); thread.start()
    _, script = f.compile_steps(f"打开 http://autotest-worker-ai:{site.server_port}/login\n填写 Username=fixture-user\n填写 Password=fixture-password\n点击 Login\n等待 Logged in\n点击 Save\n等待 Saved")
    schema = "verify_ui_stages_" + secrets.token_hex(5)
    with f.sync_engine.begin() as conn: conn.execute(f.text(f'CREATE SCHEMA "{schema}"'))
    bind = f.sync_engine.execution_options(schema_translate_map={None: schema})
    sessions = f.sessionmaker(bind, expire_on_commit=False)
    async_sessions = f.async_sessionmaker(f.engine.execution_options(schema_translate_map={None: schema}), expire_on_commit=False)
    app = f.FastAPI(); app.include_router(f.api.router); app.include_router(f.automation_api.router)
    async def db_override():
        async with async_sessions() as db: yield db
    app.dependency_overrides[f.get_db] = db_override
    try:
        with bind.begin() as conn:
            f.Base.metadata.create_all(conn, tables=[m.__table__ for m in (f.BusinessAutomationCase, f.BusinessAutomationRun, f.DesignComparison, f.PlatformUser, f.PlatformRoleModuleVisibility)])
        with sessions() as db:
            db.add_all([f.PlatformUser(id=1, username="tester", phone="13800000001", password_hash="unused", role="user", created_at=f.shanghai_now()),
                        f.PlatformUser(id=2, username="other", phone="13800000002", password_hash="unused", role="user", created_at=f.shanghai_now()),
                        f.PlatformRoleModuleVisibility(role="user", modules=["/design-comparison", "/business-tests/automation"])])
            case = f.BusinessAutomationCase(owner_key="user:1", title="Fixture login", steps_text="synthetic credentials", script=script, actions=[], record_status="recorded", created_at=f.shanghai_now(), updated_at=f.shanghai_now(), heartbeat_at=f.shanghai_now())
            db.add(case); db.commit(); case_id = case.id
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            for target, name, value in [(f.settings, "design_comparison_dir", temp), (f.settings, "auth_secret_key", "isolated-stage-test"),
                                        (worker, "SyncSessionLocal", sessions), (f.dispatcher, "SyncSessionLocal", sessions),
                                        (worker, "SHOT_DIR", Path(temp) / "automation-shots"), (f.automation_api, "SHOT_DIR", Path(temp) / "automation-shots")]:
                stack.enter_context(patch.object(target, name, value))
            token = stack.enter_context(patch.object(f.api, "figma_token", return_value="fixture"))
            publish = stack.enter_context(patch.object(f.jobs, "publish_task"))
            figma = stack.enter_context(patch.object(worker, "fetch_figma_design", side_effect=f.figma))
            model = stack.enter_context(patch.object(worker, "comparison_model", return_value=({"model": "fixture-vision"}, "")))
            vision = stack.enter_context(patch.object(worker, "compare_images", side_effect=f.vision))
            from app.business_automation.runner import _perform
            perform = stack.enter_context(patch("app.business_automation.runner._perform", wraps=_perform))
            capture = stack.enter_context(patch.object(worker, "_capture", wraps=worker._capture))
            async with f.httpx.AsyncClient(transport=f.httpx.ASGITransport(app=app), base_url="http://test", cookies={f.settings.auth_cookie_name: f.issue_session("tester")}) as client:
                root = f.ROOT
                other = {"Cookie": f.settings.auth_cookie_name + "=" + f.issue_session("other")}
                task = (await client.get(f"{root}/automation/tasks/{case_id}")).json()
                payload = {"task_id": case_id, "revision": task["revision"], "targets": [{"figma_url": f.URL, "auto_ignore_dynamic": True, "dynamic_selectors": [".fixture-dynamic-unmatched"]}], "tolerance": 1}
                response = await client.post(root + "/automation", json=payload)
                assert response.status_code == 201, response.text
                assert response.json()["automation"]["targets"][0]["dynamic_selectors"] == [".fixture-dynamic-unmatched"]
                row_id = response.json()["id"]
                second = (await client.post(root + "/automation", json=payload)).json()["id"]
                assert response.json()["status"] == "draft"
                assert not publish.called and not figma.called and not perform.called and not model.called and not token.called
                with sessions() as db:
                    assert not db.scalars(f.select(f.BusinessAutomationRun)).all()
                    db.get(f.DesignComparison, row_id).created_at -= timedelta(days=2); db.commit()
                assert (await client.post(root, data={"figma_url": f.URL}, files={"image": ("removed.png", b"removed", "image/png")})).status_code == 405
                assert (await client.post(f"{root}/{row_id}/capture")).status_code == 409
                assert (await client.post(f"{root}/{row_id}/compare")).status_code == 409
                print("PASS create only saves configuration: no queue, Figma request, browser, model or automation run")

                async def get(): return (await client.get(f"{root}/{row_id}")).json()
                async def deliver(operation=None): await asyncio.to_thread(f.dispatcher.execute_comparison, row_id, operation)
                queued = await client.post(f"{root}/{row_id}/prepare")
                assert queued.status_code == 202, queued.text
                op_design = queued.json()["automation"]["operation_id"]
                assert (await client.get(f"{root}/{row_id}")).json()["status"] == "queued", "Old drafts must not instantly expire when queued"
                await client.post(f"{root}/{row_id}/prepare")
                assert publish.call_count == 1
                await deliver("wrong-operation")
                assert (await get())["status"] == "queued"
                await deliver(op_design)
                ready = await get()
                assert ready["status"] == "ready" and ready["design"]["width"] == 320
                assert figma.call_count == 1 and not perform.called and not model.called
                assert (await client.get(f"{root}/{row_id}/images/design")).status_code == 200
                assert (await client.get(f"{root}/{row_id}/images/screenshot")).status_code == 404
                print("PASS entering workspace prepares only Figma; old messages and duplicate prepare are harmless")

                queued = (await client.post(f"{root}/{row_id}/capture")).json()
                op_capture = queued["automation"]["operation_id"]
                run_id = queued["automation"]["run_id"]
                assert (await client.post(f"{root}/{row_id}/capture")).status_code == 409
                assert (await client.post(f"{root}/{second}/prepare")).status_code == 409
                assert (await client.get(root + "?page=100&page_size=1")).json()["active"]["id"] == row_id
                assert (await client.get(root, headers=other)).json()["active"] is None
                await deliver(op_capture)
                captured = await get()
                assert captured["status"] == "captured" and captured["screenshot"]["ready"]
                assert not captured["result"] and not captured["pages"][0]["result"]
                assert perform.call_count == 7 and capture.call_count == 1 and not model.called and not vision.called
                assert figma.call_count == 1
                with sessions() as db:
                    row = db.get(f.DesignComparison, row_id)
                    assert "fixture-password" not in str(row.pages)
                    assert any(e["properties"]["text"] == "Saved" for e in row.pages[0]["dom"]["elements"])
                    run = db.get(f.BusinessAutomationRun, run_id)
                    assert run.status == "completed" and run.screenshot_version == 1 and len(run.steps) == 7
                image = await client.get(f"{root}/{row_id}/images/screenshot")
                assert image.status_code == 200
                assert (await client.get(f"/api/business-automation/runs/{run_id}/screenshot")).content == image.content
                await deliver(op_capture)
                assert perform.call_count == 7
                assert (await client.get(f"{root}/{row_id}/report")).status_code == 409
                print("PASS get screenshot runs complete login task exactly once, saves final DOM/image, and does not analyse")

                queued = (await client.post(f"{root}/{row_id}/compare")).json()
                op_compare = queued["automation"]["operation_id"]
                await deliver(op_capture)
                assert (await get())["status"] == "queued", "Old capture delivery must not claim the analysis operation"
                await deliver(op_compare)
                completed = await get()
                assert completed["status"] == "completed" and perform.call_count == 7 and capture.call_count == 1
                assert vision.call_count == 1 and figma.call_count == 1
                assert (await client.get(f"{root}/{row_id}/images/screenshot")).content == image.content
                result = completed["pages"][0]["result"]
                pixel = result["pixel_diff"]
                assert pixel["different_pixels"] > 0 and pixel["diff_percent"] > 0
                assert pixel["ssim"] is not None and pixel["ssim"] < 1 and len(pixel["regions"]) >= 16
                heatmap = await client.get(f"{root}/{row_id}/images/diff")
                assert heatmap.status_code == 200 and heatmap.headers["content-type"] == "image/png"
                assert any(".fixture-dynamic-unmatched" in warning for warning in result["warnings"])
                assert any(m["metric"] == "width" and m["expected"] == 100 and m["actual"] == 108 and m["delta"] == 8 for m in result["measurements"])
                assert any(m["metric"] == "text" and m["actual"] == "Saved" and not m["passed"] for m in result["measurements"])
                assert any(m["metric"] == "backgroundColor" and m["actual"] == [0, 0, 255, 255] for m in result["measurements"])
                assert all(m["passed"] for m in result["measurements"] if m["metric"] in {"x", "y"})
                assert result["visual_suppressed"] and any(i["source"] == "visual" for i in result["issues"])
                report = await client.get(f"{root}/{row_id}/report")
                assert report.status_code == 200 and report.text.count("data:image/png;base64,") == 3
                assert "像素差异热力图" in report.text and "SSIM" in report.text
                assert "DOM 实测" in report.text and "fixture-password" not in report.text
                for suffix in ("", "/images/screenshot", "/images/diff", "/report"):
                    assert (await client.get(f"{root}/{row_id}{suffix}", headers=other)).status_code == 404
                for suffix in ("prepare", "capture", "compare"):
                    assert (await client.post(f"{root}/{row_id}/{suffix}", headers=other)).status_code == 404
                print("PASS explicit compare uses saved evidence only, exact DOM differences, visual fallback, offline report and owner isolation")

                selector = next(e["selector"] for e in completed["pages"][0]["dom_elements"] if e["name"] == "Actual notice")
                rebound = await client.put(f"{root}/{row_id}/dom-bindings", json={"page_index": 0, "bindings": {"20:4": selector}})
                assert rebound.status_code == 200 and perform.call_count == 7 and vision.call_count == 1
                assert rebound.json()["pages"][0]["result"]["pixel_diff"]["version"] == pixel["version"]
                assert rebound.json()["automation"]["targets"][0]["bindings"] == {"20:4": selector}
                with patch.object(worker, "comparison_model", side_effect=f.ComparisonError("model unavailable")):
                    await client.post(f"{root}/{row_id}/compare"); await deliver()
                    assert (await get())["status"] == "completed" and (await get())["pages"][0]["result"]["warnings"]
                assert perform.call_count == 7

                await client.post(f"{root}/{row_id}/capture")
                assert (await client.get(f"{root}/{row_id}/images/screenshot")).status_code == 404
                assert (await client.get(f"{root}/{row_id}/images/diff")).status_code == 404
                def fail_last(page, action, **kwargs):
                    if action["kind"] == "wait" and action.get("text") == "Saved": raise RuntimeError("fixture secret")
                    return _perform(page, action, **kwargs)
                with patch("app.business_automation.runner._perform", side_effect=fail_last): await deliver()
                failed = await get()
                assert failed["status"] == "failed" and not failed["result"] and capture.call_count == 1
                assert "secret" not in failed["error"]
                assert (await client.get(f"{root}/{row_id}/images/screenshot")).status_code == 404
                assert (await client.post(f"{root}/{row_id}/compare")).status_code == 409
                assert (await client.get(f"{root}/{row_id}/report")).status_code == 409
                print("PASS calibration without replay, optional vision, and final-step failure cannot expose old capture/report")

                queued = (await client.post(f"{root}/{row_id}/capture")).json()
                with sessions() as db:
                    db.get(f.DesignComparison, row_id).heartbeat_at -= timedelta(minutes=31); db.commit()
                assert (await get())["status"] == "failed"
                with sessions() as db: assert db.get(f.BusinessAutomationRun, queued["automation"]["run_id"]).status == "failed"
                with patch.object(f.jobs, "publish_task", side_effect=RuntimeError("fixture broker outage")), patch.object(f.api.logger, "exception"):
                    assert (await client.post(f"{root}/{row_id}/capture")).status_code == 503
                with sessions() as db:
                    assert not db.scalars(f.select(f.BusinessAutomationRun).where(f.BusinessAutomationRun.status.in_(["queued", "running"]))).all()
                assert (await client.delete(f"{root}/{second}")).status_code == 204
                assert (await client.delete(f"{root}/{row_id}")).status_code == 204
                print("PASS stale operation cleanup, queue failure recovery, draft deletion and cross-page active status")
    finally:
        site.shutdown(); site.server_close(); thread.join(timeout=2)
        with f.sync_engine.begin() as conn: conn.execute(f.text(f'DROP SCHEMA "{schema}" CASCADE'))
    print("All staged UI comparison checks passed; existing business data unchanged")

if __name__ == "__main__": asyncio.run(main())
