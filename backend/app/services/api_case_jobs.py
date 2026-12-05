"""后台全量用例任务，复用巡检执行器与全局互斥，状态保存在 Redis。"""
from __future__ import annotations

import json
import logging
import uuid

from app.services.api_case_runner import (
    CasesRunBusy,
    _GLOBAL_RUN_KEY,
    _GLOBAL_RUN_TTL,
    _run_all_api_cases_inner,
)
from app.services.redis_locks import redis_client, safe_release
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)
_JOB_TTL = 86400
_PREFIX = "autotest:apitest:all_cases:"
_LATEST_KEY = _PREFIX + "latest"


def _key(job_id: str) -> str:
    return _PREFIX + job_id


def get_job(job_id: str) -> dict | None:
    rc = redis_client()
    raw = rc.get(_key(job_id))
    if not raw:
        return None
    state = json.loads(raw)
    # 崩溃或长时间未被消费的任务不能永远显示“执行中”。
    if state["status"] in {"queued", "running"} and rc.get(_GLOBAL_RUN_KEY) != job_id:
        state.update(status="failed", error="执行任务已中断或过期，请重新运行", finished_at=shanghai_now().isoformat())
        rc.set(_key(job_id), json.dumps(state, ensure_ascii=False), ex=_JOB_TTL)
    return state


def latest_job() -> dict:
    rc = redis_client()
    job_id = rc.get(_LATEST_KEY)
    return {"job": get_job(job_id) if job_id else None, "busy": rc.get(_GLOBAL_RUN_KEY) is not None}


def start_job() -> dict:
    from app.workers.api_cases import run_all_cases_job

    rc = redis_client()
    job_id = uuid.uuid4().hex
    # 在入队前获取执行器同一把锁，防止连续点击、多人和定时巡检重复派发。
    if not rc.set(_GLOBAL_RUN_KEY, job_id, nx=True, ex=_GLOBAL_RUN_TTL):
        raise CasesRunBusy("已有接口用例任务正在运行，请等待完成")
    state = {
        "id": job_id, "status": "queued", "total": 0, "completed": 0,
        "passed": 0, "failed": 0, "interface_name": "", "run_id": None,
        "error": None, "started_at": shanghai_now().isoformat(), "finished_at": None,
    }
    try:
        rc.set(_key(job_id), json.dumps(state, ensure_ascii=False), ex=_JOB_TTL)
        rc.set(_LATEST_KEY, job_id, ex=_JOB_TTL)
        run_all_cases_job.apply_async(args=[job_id], task_id=job_id, queue="celery")
    except Exception:
        safe_release(rc, _GLOBAL_RUN_KEY, job_id)
        rc.delete(_key(job_id))
        raise
    return state


def execute_job(job_id: str) -> None:
    rc = redis_client()
    # Celery 的消息重投不能导致同一轮请求再次发往被测服务。
    if not rc.set(_key(job_id) + ":claimed", "1", nx=True, ex=_JOB_TTL):
        return
    state = get_job(job_id)
    if not state or state["status"] != "queued":
        return

    def publish(values: dict) -> None:
        state.update(values)
        rc.set(_key(job_id), json.dumps(state, ensure_ascii=False), ex=_JOB_TTL)

    try:
        publish({"status": "running"})
        stats = _run_all_api_cases_inner(None, job_id, progress=publish)
        publish({
            "status": "completed", "run_id": stats["id"], "total": stats["total"],
            "completed": stats["total"], "passed": stats["passed"], "failed": stats["failed"],
            "interface_name": "", "finished_at": shanghai_now().isoformat(),
        })
    except Exception:
        logger.exception("all API cases job failed: %s", job_id)
        publish({"status": "failed", "error": "执行任务异常，请查看服务日志", "finished_at": shanghai_now().isoformat()})
    finally:
        safe_release(rc, _GLOBAL_RUN_KEY, job_id)
