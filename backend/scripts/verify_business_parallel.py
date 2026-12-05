"""Verify one account's two generation and two review jobs; --live uses the real AI worker."""
import argparse
import asyncio
import io
import json
import secrets
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import httpx
from openpyxl import load_workbook
from sqlalchemy import delete, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import SyncSessionLocal
from app.functional_testing.files import export_cases
from app.main import app
from app.models import FunctionalTestJob, PlatformUser
from app.requirement_review.ai import model_configuration
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import BUSINESS_AI_QUEUE


async def main(live):
    config, _key = model_configuration()
    if live:
        assert config.get("provider") == "local", "Live verification only calls the configured local model"
    suffix = secrets.token_hex(5)
    username = "ParallelQa" + suffix
    with SyncSessionLocal() as db:
        user = PlatformUser(username=username, phone="137" + f"{secrets.randbelow(100_000_000):08d}",
                            password_hash="unused-test", role="admin", created_at=shanghai_now())
        db.add(user); db.commit()
        user_id, owner = user.id, f"user:{user.id}"
    ids = []
    try:
        headers = {"Cookie": f"{settings.auth_cookie_name}={issue_session(username)}"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local", headers=headers) as client:
            async def submit(index, kind):
                title = f"并发验收{index}"
                text = "申请编号不能为空。编号为空时提交应拒绝且不创建申请；编号非空时提交成功并创建申请。"
                files = [("files", (title + ".txt", text.encode()))]
                if kind == "review":
                    cases = [{"id":"001", "name":"空编号拒绝提交", "precondition":"已登录成功", "steps":["清空申请编号后提交申请"], "expected":["拒绝提交且不创建申请"]}]
                    files.append(("case_file", ("用例.xlsx", export_cases(cases))))
                response = await client.post("/api/business-tests/jobs", data={"kind":kind, "title":title, "description":"检查申请编号提交规则"}, files=files)
                assert response.status_code == 202, response.text
                ids.append(response.json()["id"])
            with ExitStack() as stack:
                if not live:
                    dispatch = stack.enter_context(patch("app.workers.functional_testing.functional_test_job.apply_async"))
                await asyncio.gather(*(submit(index, kind) for index, kind in enumerate(("generate","generate","review","review"), 1)))
                assert len(set(ids)) == 4
                if not live:
                    assert dispatch.call_count == 4 and all(call.kwargs["queue"] == BUSINESS_AI_QUEUE for call in dispatch.call_args_list)
                    await submit(5, "generate")
                    assert len(ids) == 5, "Execution capacity must not become an account limit"
            print(json.dumps({"jobs_submitted":len(ids), "one_account":True, "live":live}), flush=True)
            if live:
                peak, deadline = 0, time.monotonic() + 600
                while True:
                    with SyncSessionLocal() as db:
                        rows = list(db.scalars(select(FunctionalTestJob).where(FunctionalTestJob.owner_key == owner)))
                    running = sum(row.status == "running" for row in rows)
                    if running > peak:
                        peak = running
                        print(json.dumps({"simultaneously_running":peak}), flush=True)
                    if len(rows) == 4 and all(row.status in {"completed","failed","cancelled"} for row in rows):
                        break
                    assert time.monotonic() < deadline, "Live jobs did not finish within 10 minutes"
                    await asyncio.sleep(1)
                assert peak == 4, f"Only {peak} jobs ran concurrently"
                assert all(row.status == "completed" for row in rows), [(row.id,row.status,row.error) for row in rows]
                for row in rows:
                    assert row.result["cases"] and any(source.get("filename") == row.title + ".txt" for source in row.sources)
                    response = await client.get(f"/api/business-tests/jobs/{row.id}/export")
                    assert response.status_code == 200
                    book = load_workbook(io.BytesIO(response.content), read_only=True)
                    assert book["用例"].max_row == len(row.result["cases"]) + 1
                    book.close()
                print(json.dumps({"passed":True, "peak_running":peak, "completed":len(rows), "kinds":[row.kind for row in rows], "exports_verified":True}), flush=True)
            else:
                print("PASS concurrent submissions and a fifth queued job from one account; dedicated AI queue", flush=True)
    finally:
        # Only this temporary account's fixtures are touched. Let in-flight model
        # calls observe cancellation before removing their records.
        with SyncSessionLocal() as db:
            rows = list(db.scalars(select(FunctionalTestJob).where(FunctionalTestJob.owner_key == owner)))
            for row in rows:
                if row.status in {"queued","running"}:
                    row.cancel_requested = True
                    if row.status == "queued":
                        row.status = "cancelled"
            db.commit()
        deadline = time.monotonic() + 260
        while True:
            with SyncSessionLocal() as db:
                active = db.scalar(select(FunctionalTestJob.id).where(FunctionalTestJob.owner_key == owner, FunctionalTestJob.status == "running"))
                if active is None:
                    db.execute(delete(FunctionalTestJob).where(FunctionalTestJob.owner_key == owner))
                    db.execute(delete(PlatformUser).where(PlatformUser.id == user_id))
                    db.commit()
                    break
            assert time.monotonic() < deadline, f"Temporary account {owner} still has an active job; fixtures preserved for cleanup"
            await asyncio.sleep(1)
        print("Temporary parallel-test fixtures cleaned", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    asyncio.run(main(parser.parse_args().live))
