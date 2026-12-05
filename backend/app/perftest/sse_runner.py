"""SSE 压测执行器。

请求头 Accept 或 Content-Type 含 text/event-stream 时启用。保持目标并发，直到时长结束或被停止。
每条流记录：

- TTFT：发出请求到第一条 ``data:`` 事件
- E2E：发出请求到流结束（上游关闭、到达超时或被停止）
- TPOT：第一条到最后一条 ``data:`` 的间隔 / (事件数 - 1)，至少两条才有值
"""
from __future__ import annotations

import asyncio
import time

import httpx

from app.apitest.target import normalize_local_target


def _target(req, elapsed: float) -> int:
    if req.mode == "staircase":
        step = min(int(elapsed // max(req.step_seconds, 1e-6)), req.total_steps - 1)
        return max(1, req.start_concurrency + step * req.step_increment)
    return req.concurrency


def _step_index(req, elapsed: float, step_count: int) -> int:
    if req.mode == "staircase":
        return min(int(elapsed // max(req.step_seconds, 1e-6)), step_count - 1)
    return 0


async def _record(state, *, e2e: int, ttft: int | None, tpot: float | None, ok: bool, status: int, error: str | None, elapsed: float) -> None:
    idx = _step_index(state.req, elapsed, state.step_count)
    async with state.lock:
        state.total_count += 1
        state.latencies.append(e2e)
        state.oks.append(ok)
        state.statuses.append(status)
        bucket = state.buckets[idx]
        bucket.total_count += 1
        bucket.latencies.append(e2e)
        bucket.oks.append(ok)
        if ttft is not None:
            bucket.ttft.append(ttft)
        if tpot is not None:
            bucket.tpot.append(tpot)
        if not ok:
            state.error_count += 1
            bucket.error_count += 1
            if error and len(state.errors) < 20:
                state.errors.append(error[:500])


async def _one(state, client: httpx.AsyncClient, started: float) -> None:
    req = state.req
    request_started = time.perf_counter()
    event_times: list[float] = []
    status = 0
    error: str | None = None
    interrupted = False
    ok = False
    async with state.lock:
        state.active += 1
    try:
        headers = {p.key: p.value for p in req.headers if p.enabled and p.key.strip()}
        params = [(p.key, p.value) for p in req.params if p.enabled and p.key.strip()]
        method = (req.method or "GET").upper()
        body = req.body if method not in {"GET", "HEAD"} else None
        # httpx's read timeout is an *idle* timeout. A server sending heartbeat
        # comments can keep it alive forever, so also enforce total request time.
        async with asyncio.timeout(req.timeout):
            async with client.stream(method, normalize_local_target(req.url), params=params or None, headers=headers, content=body) as response:
                status = response.status_code
                event_at: float | None = None
                async for line in response.aiter_lines():
                    if line == "":
                        if event_at is not None:
                            event_times.append(event_at)
                            event_at = None
                    elif (line == "data" or line.startswith("data:")) and event_at is None:
                        # An SSE event can contain multiple data lines. Count
                        # once at its blank-line boundary, not once per line.
                        event_at = time.perf_counter()
    except (TimeoutError, httpx.TimeoutException) as exc:
        error = "SSE request timeout" if isinstance(exc, TimeoutError) else f"SSE {type(exc).__name__}"
    except asyncio.CancelledError:
        # run_sse cancels in-flight reads when the run ends or is stopped. Keep
        # partial-stream measurements, but never swallow an unrelated shutdown.
        if not getattr(state, "sse_stopping", False) and not state.cancel:
            raise
        interrupted = True
    except Exception as exc:  # noqa: BLE001
        error = f"SSE: {type(exc).__name__}: {exc}"
    finally:
        async with state.lock:
            state.active = max(0, state.active - 1)
    ok = error is None and 200 <= status < 400 and bool(event_times)
    if not ok and error is None:
        if not 200 <= status < 400:
            error = f"SSE HTTP {status}" if status else "SSE 未收到 HTTP 响应"
        else:
            error = "SSE 停止前未收到 data 事件" if interrupted else "SSE 未收到 data 事件"
    e2e = int((time.perf_counter() - request_started) * 1000)
    ttft = int((event_times[0] - request_started) * 1000) if event_times else None
    tpot = None
    if len(event_times) > 1:
        tpot = (event_times[-1] - event_times[0]) * 1000 / (len(event_times) - 1)
    await _record(
        state,
        e2e=e2e,
        ttft=ttft,
        tpot=tpot,
        ok=ok,
        status=status,
        error=error,
        elapsed=request_started - started,
    )


async def _watch(state, started: float) -> None:
    from app.routers.perftest import _publish_run_metrics, redis_is_cancelled

    while not state.cancel and time.perf_counter() - started < state.total_seconds:
        await asyncio.sleep(1)
        try:
            if redis_is_cancelled(state.id):
                state.cancel = True
                if state.status == "running":
                    state.status = "stopped"
            _publish_run_metrics(state)
        except Exception:  # noqa: BLE001
            pass


async def run_sse(state) -> None:  # noqa: ANN001
    """按 state.max_workers 维持并发。阶梯模式下超出当前档位的工人空等。"""
    if not state.started_at:
        state.started_at = time.perf_counter()
    started = state.started_at
    req = state.req
    limits = httpx.Limits(
        max_connections=max(1, state.max_workers) + 4,
        max_keepalive_connections=max(1, state.max_workers),
    )
    timeout = httpx.Timeout(req.timeout)
    watch = asyncio.create_task(_watch(state, started))
    state.sse_stopping = False

    async def worker(index: int) -> None:
        async with httpx.AsyncClient(verify=req.verify_ssl, timeout=timeout, limits=limits) as client:
            while not state.cancel and time.perf_counter() - started < state.total_seconds:
                elapsed = time.perf_counter() - started
                if index >= _target(req, elapsed):
                    await asyncio.sleep(0.2)
                    continue
                await _one(state, client, started)

    workers = [asyncio.create_task(worker(i)) for i in range(max(1, state.max_workers))]
    try:
        # Readers can block waiting for the next event. Supervise the whole run
        # separately so both total duration and stop apply even to silent streams.
        while not state.cancel:
            remaining = state.total_seconds - (time.perf_counter() - started)
            if remaining <= 0:
                break
            if all(task.done() for task in workers):
                await asyncio.gather(*workers)
                break
            await asyncio.sleep(min(0.05, remaining))
    finally:
        state.sse_stopping = True
        for task in workers:
            if not task.done():
                task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        watch.cancel()
        try:
            await watch
        except asyncio.CancelledError:
            pass
