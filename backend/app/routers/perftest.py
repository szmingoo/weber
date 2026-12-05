from __future__ import annotations

import asyncio
import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import SessionLocal, get_db
from app.models import PerfReport
from app.perftest.runner import k6_available, run_k6
from app.perftest.sse_runner import run_sse
from app.perftest.script import generate_k6_script
from app.routers.url_lock import acquire, heartbeat, normalize_url, release
from app.schemas import PerfReportListOut, PerfReportOut
from app.services.api_case_runner import cases_run_active
from app.services.api_test_concurrency import BUSY_DETAIL

router = APIRouter(prefix="/api/perftest", tags=["perftest"])

# 安全上限：受控负载测试，避免被滥用。
MAX_CONCURRENCY = 2000  # 单接口最大 VU（k6 单进程可轻松支撑）
MAX_ACTIVE_RUNS = 10  # 同时压测的接口数上限（单机资源/端口保护），满了直接拒绝
MAX_DURATION_SECONDS = 60 * 60  # 单次最长 60 分钟
MAX_STEPS = 100
MAX_RUNS = 100
MAX_RETURN_SAMPLES = 30000


class PerfPair(BaseModel):
    key: str = ""
    value: str = ""
    enabled: bool = True


class PerfRunRequest(BaseModel):
    method: str = Field(default="GET")
    url: str
    interface_id: int | None = None
    headers: list[PerfPair] = Field(default_factory=list)
    params: list[PerfPair] = Field(default_factory=list)
    body: str | None = None
    timeout: float = Field(default=30, gt=0, le=600)
    verify_ssl: bool = False
    # fixed | staircase
    mode: str = Field(default="fixed")
    # 固定模式
    concurrency: int = Field(default=10, ge=1, le=MAX_CONCURRENCY)
    duration_seconds: float = Field(default=60, gt=0, le=MAX_DURATION_SECONDS)
    # 阶梯模式
    start_concurrency: int = Field(default=1, ge=1, le=MAX_CONCURRENCY)
    step_seconds: float = Field(default=60, gt=0, le=MAX_DURATION_SECONDS)
    step_increment: int = Field(default=1, ge=1)
    total_steps: int = Field(default=3, ge=1, le=MAX_STEPS)


@dataclass
class StepBucket:
    """单个阶梯（固定模式即整体）的统计桶"""

    latencies: list[int] = field(default_factory=list)
    oks: list[bool] = field(default_factory=list)
    total_count: int = 0
    error_count: int = 0
    ttft: list[int] = field(default_factory=list)
    tpot: list[float] = field(default_factory=list)


@dataclass
class RunState:
    id: str
    req: PerfRunRequest
    interface_id: int | None
    total_seconds: float
    max_workers: int
    step_count: int
    status: str = "running"
    started_at: float = 0.0
    finished_at: float | None = None
    latencies: list[int] = field(default_factory=list)  # 每次请求耗时 ms（整体，可能抽样）
    statuses: list[int] = field(default_factory=list)  # 对应状态码，异常为 0
    oks: list[bool] = field(default_factory=list)
    total_count: int = 0  # 总请求数（精确，不受抽样上限影响）
    error_count: int = 0
    errors: list[str] = field(default_factory=list)
    buckets: list[StepBucket] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    active: int = 0
    cancel: bool = False
    task: asyncio.Task | None = None
    is_sse: bool = False


RUNS: dict[str, RunState] = {}

# ---- Redis 控制面（跨进程可见）----
# 重数据（latencies 流）仍由跑 k6 的 worker 本地持有；Redis 只存轻量控制信息，
# 使多副本下「活跃上限 / 状态查询 / 停止信号」跨进程生效。
import json as _json

from app.services.redis_locks import redis_client as _redis_client

_RUN_NS = "autotest:perftest:run"
_RUN_TTL_BUFFER = 600  # 结束后多保留 10 分钟供查询兜底


def _run_redis_key(run_id: str) -> str:
    return f"{_RUN_NS}:{run_id}"


def _redis_write_run(run_id: str, ttl: int, **fields) -> None:
    if not fields:
        return
    client = _redis_client()
    key = _run_redis_key(run_id)
    client.hset(key, mapping={k: ("" if v is None else str(v)) for k, v in fields.items()})
    client.expire(key, max(60, int(ttl)))


def _redis_read_run(run_id: str) -> dict | None:
    data = _redis_client().hgetall(_run_redis_key(run_id))
    return data or None


def _redis_delete_run(run_id: str) -> None:
    _redis_client().delete(_run_redis_key(run_id))


def _active_count() -> int:
    """全局（跨副本）正在 running 的压测数。"""
    client = _redis_client()
    n = 0
    for key in client.scan_iter(match=f"{_RUN_NS}:*", count=100):
        if client.hget(key, "status") == "running":
            n += 1
    return n


def _redis_set_cancel(run_id: str) -> None:
    _redis_write_run(run_id, _RUN_TTL_BUFFER, cancel="1")


def redis_is_cancelled(run_id: str) -> bool:
    """供 run_k6 轮询：停止信号是否已置位（可能来自其它副本）。"""
    try:
        return _redis_client().hget(_run_redis_key(run_id), "cancel") == "1"
    except Exception:  # noqa: BLE001
        return False


def _publish_run_state(state: RunState, ttl: int | None = None) -> None:
    """把运行态快照写入 Redis（供跨副本查询）。"""
    _redis_write_run(
        state.id,
        ttl if ttl is not None else int(state.total_seconds + _RUN_TTL_BUFFER),
        status=state.status,
        started_wall=getattr(state, "started_wall", 0.0) or 0.0,
        total_seconds=state.total_seconds,
        mode=state.req.mode,
        url=state.req.url,
        config=_json.dumps(state.req.model_dump(mode="json"), ensure_ascii=False),
        cancel="1" if getattr(state, "cancel", False) else "0",
    )


def _publish_run_metrics(state: RunState) -> None:
    """把实时指标快照写入 Redis（best-effort，绝不影响压测本身），供其它副本查询。"""
    try:
        snap = _metrics_snapshot(state)
        _redis_write_run(
            state.id,
            int(state.total_seconds + _RUN_TTL_BUFFER),
            metrics=_json.dumps(snap, ensure_ascii=False),
        )
    except Exception:  # noqa: BLE001
        pass


def _redis_run_view(run_id: str, data: dict) -> dict:
    """非本副本持有 run 时，从 Redis 快照构造完整视图。
    优先用实时指标快照（metrics 字段），无快照时退回最小空视图。"""
    total_seconds = float(data.get("total_seconds") or 0)
    started = float(data.get("started_wall") or 0)
    cfg = {}
    try:
        cfg = _json.loads(data.get("config") or "{}")
    except Exception:  # noqa: BLE001
        cfg = {}

    base = {
        "id": run_id,
        "status": data.get("status") or "running",
        "mode": data.get("mode") or "fixed",
        "duration_ms": int(total_seconds * 1000),
        "config": cfg,
    }

    snap = None
    raw = data.get("metrics")
    if raw:
        try:
            snap = _json.loads(raw)
        except Exception:  # noqa: BLE001
            snap = None
    if isinstance(snap, dict):
        # 快照里没有时，用墙钟估算 elapsed_ms，保证进度条能走
        if not snap.get("elapsed_ms") and started:
            snap["elapsed_ms"] = max(0, int((time.time() - started) * 1000))
        return {**base, **snap}

    elapsed_ms = max(0, int((time.time() - started) * 1000)) if started else 0
    return {
        **base,
        "elapsed_ms": elapsed_ms,
        "total_requests": 0,
        "error_count": 0,
        "success_rate": 0,
        "qps": 0.0,
        "current_concurrency": 0,
        "current_target": None,
        "stats": None,
        "steps": [],
        "errors": [],
    }


def _clean_pairs(pairs: list[PerfPair]) -> list[tuple[str, str]]:
    return [(p.key, p.value) for p in pairs if p.enabled and p.key.strip()]


def _current_target(req: PerfRunRequest, elapsed: float) -> int:
    if req.mode == "staircase":
        step = min(int(elapsed // max(req.step_seconds, 1e-6)), req.total_steps - 1)
        return max(1, req.start_concurrency + step * req.step_increment)
    return req.concurrency


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(sorted_vals[int(k)])
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def _step_index(req: PerfRunRequest, elapsed: float, step_count: int) -> int:
    if req.mode == "staircase":
        return min(int(elapsed // max(req.step_seconds, 1e-6)), step_count - 1)
    return 0


def _latency_summary(values: list[float] | list[int]) -> dict | None:
    """avg / min / max / p95 / p99。没有样本时返回 None。"""
    if not values:
        return None
    ordered = sorted(float(item) for item in values)
    return {
        "avg": round(sum(ordered) / len(ordered), 2),
        "min": round(ordered[0], 2),
        "max": round(ordered[-1], 2),
        "p95": round(_percentile(ordered, 95), 2),
        "p99": round(_percentile(ordered, 99), 2),
    }


def _sse_metrics(state: RunState, *, qps: float, error_count: int, total: int) -> dict:
    ttft = [item for bucket in state.buckets for item in bucket.ttft]
    tpot = [item for bucket in state.buckets for item in bucket.tpot]
    return {
        "ttft": _latency_summary(ttft),
        "e2e": _latency_summary(state.latencies),
        "tpot": _latency_summary(tpot),
        "qps": qps,
        "error_count": error_count,
        "error_rate": round(error_count / total, 4) if total else 0.0,
    }


def _step_stats(bucket: StepBucket, duration_s: float, concurrency: int) -> dict:
    lat = bucket.latencies
    total = bucket.total_count or len(lat)
    sorted_lat = sorted(lat)
    ok_count = total - bucket.error_count
    result = {
        "concurrency": concurrency,
        "total_requests": total,
        "qps": round(total / duration_s, 2) if duration_s > 0 else 0.0,
        "avg": round(sum(sorted_lat) / len(sorted_lat), 2) if sorted_lat else 0.0,
        "p50": round(_percentile(sorted_lat, 50), 2),
        "p95": round(_percentile(sorted_lat, 95), 2),
        "p99": round(_percentile(sorted_lat, 99), 2),
        "min": int(sorted_lat[0]) if sorted_lat else 0,
        "max": int(sorted_lat[-1]) if sorted_lat else 0,
        "success_rate": round(ok_count / total, 4) if total else 0.0,
        "error_count": bucket.error_count,
    }
    if bucket.ttft or bucket.tpot:
        step_e2e = _latency_summary(lat)
        result.update({
            "sse": {
                "ttft": _latency_summary(bucket.ttft),
                "tpot": _latency_summary(bucket.tpot),
                "e2e": step_e2e,
            },
        })
    return result


def _downsample(values: list, limit: int) -> list:
    if len(values) <= limit:
        return values
    stride = len(values) / limit
    return [values[int(i * stride)] for i in range(limit)]


def _metrics_snapshot(state: RunState) -> dict:
    """从内存 state 计算一份可跨副本传输的精简指标快照（实时指标同步到 Redis 的载体）。"""
    now = time.perf_counter()
    elapsed = (state.finished_at or now) - state.started_at if state.started_at else 0.0
    elapsed_ms = max(0, int(elapsed * 1000))

    total = state.total_count or len(state.latencies)
    error_count = state.error_count or sum(1 for ok in state.oks if not ok)
    qps = round(total / elapsed, 2) if elapsed > 0 else 0.0

    sorted_lat = sorted(state.latencies)
    stats = None
    if sorted_lat:
        stats = {
            "avg": round(sum(sorted_lat) / len(sorted_lat), 2),
            "min": int(sorted_lat[0]),
            "max": int(sorted_lat[-1]),
            "p50": round(_percentile(sorted_lat, 50), 2),
            "p95": round(_percentile(sorted_lat, 95), 2),
            "p99": round(_percentile(sorted_lat, 99), 2),
        }
    sse = _sse_metrics(state, qps=qps, error_count=error_count, total=total) if state.is_sse else None
    if sse is not None:
        stats = {**(stats or {}), "sse": sse}

    # 按阶梯分桶统计
    steps: list[dict] = []
    req = state.req
    for i in range(state.step_count):
        if req.mode == "staircase":
            step_start = i * req.step_seconds
            step_end = min((i + 1) * req.step_seconds, elapsed)
            duration_s = max(0.0, step_end - step_start)
            concurrency = _current_target(req, step_start + 0.001)
        else:
            duration_s = elapsed
            concurrency = req.concurrency
        bucket = state.buckets[i] if i < len(state.buckets) else StepBucket()
        info = _step_stats(bucket, duration_s, concurrency)
        info["step"] = i + 1
        info["duration_ms"] = int(duration_s * 1000)
        steps.append(info)

    return {
        "elapsed_ms": elapsed_ms,
        "total_requests": total,
        "error_count": error_count,
        "success_rate": round((total - error_count) / total, 4) if total else 0,
        "qps": qps,
        "current_concurrency": (
            state.active
            if state.is_sse and state.status == "running"
            else _current_target(state.req, elapsed) if state.status == "running" else state.active
        ),
        "current_target": _current_target(state.req, elapsed) if state.status == "running" else None,
        "stats": stats,
        "sse": sse,
        "steps": steps,
        "errors": state.errors[-20:],
    }


def _run_view(state: RunState) -> dict:
    return {
        "id": state.id,
        "status": state.status,
        "mode": state.req.mode,
        "duration_ms": int(state.total_seconds * 1000),
        "config": state.req.model_dump(mode="json"),
        **_metrics_snapshot(state),
    }


async def _run_loop(state: RunState) -> None:
    script_text = ""
    if not state.is_sse:
        try:
            script_text = generate_k6_script(state.req)
        except Exception as exc:  # noqa: BLE001
            state.status = "error"
            state.errors.append(f"生成 k6 脚本失败: {type(exc).__name__}: {exc}")
            state.finished_at = time.perf_counter()
            _publish_run_state(state)
            await release(state.url_key, state.url_token)
            await _save_report(state)
            return

    state.started_at = time.perf_counter()
    state.started_wall = time.time()
    try:
        with heartbeat(state.url_key, state.url_ttl, state.url_token):
            if state.is_sse:
                await run_sse(state)
            else:
                await run_k6(state, script_text)
    except Exception as exc:  # noqa: BLE001
        state.status = "error"
        state.errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        state.finished_at = time.perf_counter()
        if state.status == "running":
            state.status = "done"
        _publish_run_state(state)
        _publish_run_metrics(state)
        await release(state.url_key, state.url_token)
        await _save_report(state)


@router.post("/runs")
async def start_run(payload: PerfRunRequest) -> dict:
    if not payload.url.strip():
        raise HTTPException(status_code=400, detail="请求地址不能为空")
    if payload.mode not in ("fixed", "staircase"):
        raise HTTPException(status_code=400, detail="mode 仅支持 fixed / staircase")
    is_sse = any(
        p.enabled
        and p.key.strip().lower() in {"accept", "content-type"}
        and "text/event-stream" in p.value.lower()
        for p in payload.headers
    )
    if not is_sse and not k6_available():
        raise HTTPException(
            status_code=400,
            detail="未检测到可用的 k6：容器模式需要 docker 与 grafana/k6 镜像，"
                   "二进制模式需要本机安装 k6（choco install k6）或设置环境变量 K6_BIN",
        )
    if _active_count() >= MAX_ACTIVE_RUNS:
        raise HTTPException(
            status_code=409,
            detail=f"同时压测的接口已达上限（{MAX_ACTIVE_RUNS}），请等待其中一个结束",
        )

    # 与接口用例巡检互斥：巡检整轮执行期间不允许新起压测（等巡检跑完再试）
    if cases_run_active():
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)

    if payload.mode == "staircase":
        total_seconds = payload.step_seconds * payload.total_steps
        max_workers = payload.start_concurrency + (payload.total_steps - 1) * payload.step_increment
    else:
        total_seconds = payload.duration_seconds
        max_workers = payload.concurrency
    if total_seconds > MAX_DURATION_SECONDS:
        raise HTTPException(status_code=400, detail=f"总时长不能超过 {MAX_DURATION_SECONDS} 秒")
    max_workers = min(max(1, max_workers), MAX_CONCURRENCY)
    step_count = payload.total_steps if payload.mode == "staircase" else 1
    run_id = uuid.uuid4().hex[:12]

    # 同一 URL 互斥：已被压测/调试占用则拒绝（TTL=时长+缓冲，配合 heartbeat 续期）
    url_ttl = total_seconds + 120
    url_token, busy = await acquire(payload.url, "perftest", run_id, ttl=url_ttl)
    if busy:
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)

    # 复核巡检状态：上面的前置检查与本次加锁之间若有巡检刚好启动（检查-加锁竞态），
    # 立即归还 URL 锁并拒绝，避免巡检已开始后压测仍启动（防巡检请求污染压测数据）
    if cases_run_active():
        await release(payload.url, url_token)
        raise HTTPException(status_code=409, detail=BUSY_DETAIL)

    # 控制内存：仅保留最近 MAX_RUNS 条（本地 + Redis 同步淘汰）
    while len(RUNS) >= MAX_RUNS:
        oldest = min(RUNS.values(), key=lambda s: s.started_at or 0)
        RUNS.pop(oldest.id, None)
        _redis_delete_run(oldest.id)

    state = RunState(
        id=run_id,
        req=payload,
        interface_id=payload.interface_id,
        total_seconds=total_seconds,
        max_workers=max_workers,
        step_count=step_count,
        buckets=[StepBucket() for _ in range(step_count)],
        is_sse=is_sse,
    )
    state.url_key = normalize_url(payload.url)
    state.url_ttl = url_ttl
    state.url_token = url_token
    state.task = asyncio.create_task(_run_loop(state))
    RUNS[state.id] = state
    _publish_run_state(state)
    return {"id": state.id, "total_seconds": total_seconds, "max_workers": max_workers}


@router.get("/runs/{run_id}")
async def get_run(run_id: str) -> dict:
    state = RUNS.get(run_id)
    if state:
        return _run_view(state)
    data = _redis_read_run(run_id)
    if not data:
        raise HTTPException(status_code=404, detail="压测任务不存在或已过期")
    return _redis_run_view(run_id, data)


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: str) -> dict:
    state = RUNS.get(run_id)
    if not state:
        data = _redis_read_run(run_id)
        if not data:
            raise HTTPException(status_code=404, detail="压测任务不存在或已过期")
        # 非本副本持有：仅置 Redis 停止信号，由跑 k6 的副本轮询到后终止
        _redis_set_cancel(run_id)
        return {"id": run_id, "status": "stopped"}
    state.cancel = True
    if state.status == "running":
        state.status = "stopped"
    _redis_set_cancel(run_id)
    _publish_run_state(state)
    return {"id": run_id, "status": state.status}


async def _save_report(state: RunState) -> None:
    """压测结束后把报告快照落库（需带 interface_id 且至少有一次请求）。"""
    if not state.interface_id or not state.latencies:
        return
    try:
        view = _run_view(state)
        async with SessionLocal() as db:
            db.add(
                PerfReport(
                    interface_id=state.interface_id,
                    run_id=state.id,
                    mode=state.req.mode,
                    status=state.status,
                    config=state.req.model_dump(mode="json"),
                    duration_ms=view["duration_ms"],
                    elapsed_ms=view["elapsed_ms"],
                    total_requests=view["total_requests"],
                    error_count=view["error_count"],
                    success_rate=view["success_rate"],
                    qps=view["qps"],
                    stats=view["stats"] or {},
                    steps=view["steps"],
                    created_at=datetime.now(),
                )
            )
            await db.commit()
    except Exception:  # noqa: BLE001 - 落库失败不影响压测结果返回
        pass


@router.get("/interfaces/{interface_id}/reports", response_model=PerfReportListOut)
async def list_reports(
    interface_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=5, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> PerfReportListOut:
    total = int(
        await db.scalar(select(func.count(PerfReport.id)).where(PerfReport.interface_id == interface_id)) or 0
    )
    result = await db.execute(
        select(PerfReport)
        .where(PerfReport.interface_id == interface_id)
        .order_by(PerfReport.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = list(result.scalars().all())
    return PerfReportListOut(
        items=[PerfReportOut.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )
