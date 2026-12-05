"""Sequential scenario execution; a delivery can claim a run only once."""
from __future__ import annotations

import copy
import http.cookiejar
import logging
import threading
import time
from types import SimpleNamespace

import httpx
from sqlalchemy import update

from app.apitest.post_operations import case_post_operations, evaluate_post_operations
from app.apitest.pre_operations import execute_pre_operations
from app.apitest.variables import render_request_config, request_variables
from app.apitest.request_view import public_value, preview_body, request_view
from app.database import SyncSessionLocal
from app.models import IntegrationRun
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)
MAX_RESPONSE = 2 * 1024 * 1024


def execute_step(step: dict, variables: dict, client: httpx.Client, *, cancelled=None) -> dict:
    from app.services.api_case_runner import _build_payload
    from app.routers.apitest import _request_kwargs

    started = time.perf_counter()
    prerequisites = execute_pre_operations(step["config"].get("pre_operations", []), variables, cancelled=cancelled)
    stopped = prerequisites.pop("cancelled")
    if stopped or (cancelled and cancelled()):
        return {"status": "cancelled", "error": "运行已停止，未发送请求", **prerequisites}
    if prerequisites["pre_operations_passed"] is False:
        return {"status": "failed", "error": "前置操作失败，未发送请求", **prerequisites}
    context = request_variables(variables)
    config = render_request_config(step["config"], context)
    payload = _build_payload(SimpleNamespace(config=config))
    method, kwargs = _request_kwargs(payload)
    request_info = request_view(payload)
    # SSL verification is configured per client by the runner; requests never retry automatically.
    with client.stream(method, payload.url, timeout=payload.timeout, **kwargs) as response:
        chunks, size, truncated = [], 0, False
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > MAX_RESPONSE:
                truncated = True
                break
            chunks.append(chunk)
        body = b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")
        processed = evaluate_post_operations(
            case_post_operations(config, step.get("assertions") or {}), response.status_code,
            body, dict(response.headers), truncated=truncated, initial_variables=context,
        )
        passed = processed["post_operations_passed"]
        # An unasserted response uses HTTP success as its default success criterion.
        ok = passed if passed is not None else 200 <= response.status_code < 400
        return {"status": "passed" if ok else "failed", "elapsed_ms": round((time.perf_counter() - started) * 1000),
                "request": request_info, "status_code": response.status_code, "body": preview_body(body),
                "headers": public_value(dict(response.headers)), "truncated": truncated, **prerequisites, **processed}


def run_steps(snapshot: dict, *, execute, cancelled=lambda: False, progress=lambda results, variables: None) -> tuple[str, list, dict]:
    variables = copy.deepcopy(snapshot.get("variables") or {})
    variables.update(inputs=copy.deepcopy(variables), steps={})
    results, failed, stopped = [], False, False
    for step in snapshot["steps"]:
        record = {"id": step["id"], "case_id": step["case_id"], "case_name": step["case_name"],
                  "interface_name": step["interface_name"]}
        if not step["enabled"]:
            record.update(status="skipped", error="已禁用")
        elif failed or stopped:
            record.update(status="skipped", error="前序步骤失败" if failed else "运行已停止")
        elif cancelled():
            stopped = True
            record.update(status="skipped", error="运行已停止")
        else:
            try:
                record.update(execute(step, variables))
            except Exception as exc:
                logger.info("scenario step failed: %s", type(exc).__name__)
                # Driver messages may contain credentials: only user validation errors are exposed.
                record.update(status="failed", error=str(exc) if isinstance(exc, ValueError) else f"请求执行失败（{type(exc).__name__}）")
            stopped = record["status"] == "cancelled"
            failed = record["status"] not in {"passed", "cancelled"}
            outputs = record.get("variables") or {}
            variables.update(outputs)
            variables["steps"][step["id"]] = {"outputs": copy.deepcopy(outputs)}
        results.append(record)
        progress(results, variables)
    return "failed" if failed else "cancelled" if stopped else "passed", results, variables


def execute_run(run_id: int):
    now = shanghai_now()
    with SyncSessionLocal() as db:
        claimed = db.execute(update(IntegrationRun).where(IntegrationRun.id == run_id, IntegrationRun.status == "queued")
                             .values(status="running", started_at=now, heartbeat_at=now)).rowcount
        db.commit()
        if not claimed:
            return
        snapshot = copy.deepcopy(db.get(IntegrationRun, run_id).snapshot)
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(10):
            try:
                with SyncSessionLocal() as db:
                    db.execute(update(IntegrationRun).where(IntegrationRun.id == run_id, IntegrationRun.status == "running").values(heartbeat_at=shanghai_now()))
                    db.commit()
            except Exception:
                logger.exception("scenario heartbeat failed")

    def cancelled():
        with SyncSessionLocal() as db:
            row = db.get(IntegrationRun, run_id)
            return row is None or row.cancel_requested or row.status != "running"

    def progress(results, variables):
        with SyncSessionLocal() as db:
            db.execute(update(IntegrationRun).where(IntegrationRun.id == run_id, IntegrationRun.status == "running").values(
                results=copy.deepcopy(results), variables=copy.deepcopy(variables), heartbeat_at=shanghai_now()))
            db.commit()

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        # Keep cookies within a run, while honouring each source case's TLS setting.
        cookies = http.cookiejar.CookieJar()
        with httpx.Client(follow_redirects=True, verify=False, cookies=cookies) as insecure, httpx.Client(follow_redirects=True, verify=True, cookies=cookies) as secure:
            def execute(step, variables):
                client = secure if step["config"].get("verify_ssl") else insecure
                return execute_step(step, variables, client, cancelled=cancelled)
            status, results, variables = run_steps(snapshot, execute=execute, cancelled=cancelled, progress=progress)
        with SyncSessionLocal() as db:
            db.execute(update(IntegrationRun).where(IntegrationRun.id == run_id, IntegrationRun.status == "running").values(
                status=status, results=results, variables=variables, finished_at=shanghai_now(), heartbeat_at=shanghai_now()))
            db.commit()
    except Exception:
        logger.exception("scenario run failed: %s", run_id)
        with SyncSessionLocal() as db:
            db.execute(update(IntegrationRun).where(IntegrationRun.id == run_id, IntegrationRun.status == "running").values(
                status="failed", error="运行中断，请检查执行服务", finished_at=shanghai_now()))
            db.commit()
    finally:
        stop.set()
        thread.join(timeout=1)
