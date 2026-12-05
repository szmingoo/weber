"""Loopback-only SSE performance regression checks.

Run inside the backend container: python scripts/verify_sse_performance.py
The fixture never contacts external services.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import uuid
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.perftest.sse_runner import _one, run_sse
from app.routers.perftest import PerfRunRequest, RunState, StepBucket, _metrics_snapshot


class Fixture(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    active = defaultdict(int)
    peak = defaultdict(int)
    lock = threading.Lock()
    stop = threading.Event()

    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        with self.lock:
            self.active[path] += 1
            self.peak[path] = max(self.peak[path], self.active[path])
        try:
            self.send_response(503 if path == "/error" else 200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            if path == "/empty":
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                return
            if path == "/error":
                self.wfile.write(b'data: {"error":"fixture failure"}\n\n')
                self.wfile.flush()
                return
            if path == "/multiline":
                self.wfile.write(b"data: first line\ndata: second line\n\n")
                self.wfile.flush()
                time.sleep(0.06)
                self.wfile.write(b"data: third line\n\n")
                self.wfile.flush()
                return
            if path in {"/idle", "/timeout"}:
                self.wfile.write(b"data: first\n\n")
                self.wfile.flush()
                self.stop.wait(3)
                return
            if path == "/heartbeat":
                self.wfile.write(b"data: first\n\n")
                self.wfile.flush()
                for _ in range(100):
                    if self.stop.wait(0.02):
                        return
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                return
            for value, delay in (("one", 0.03), ("two", 0.06), ("three", 0.06)):
                time.sleep(delay)
                self.wfile.write(f"data: {value}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.close_connection = True
            with self.lock:
                self.active[path] -= 1


def make_state(base, path, **kwargs):
    mode = kwargs.pop("mode", "fixed")
    req = PerfRunRequest(url=base + path, mode=mode, headers=[{"key": "Accept", "value": "text/event-stream"}], **kwargs)
    total = req.step_seconds * req.total_steps if mode == "staircase" else req.duration_seconds
    workers = req.start_concurrency + (req.total_steps - 1) * req.step_increment if mode == "staircase" else req.concurrency
    count = req.total_steps if mode == "staircase" else 1
    return RunState(id="sseqa-" + uuid.uuid4().hex[:10], req=req, interface_id=None,
                    total_seconds=total, max_workers=workers, step_count=count,
                    buckets=[StepBucket() for _ in range(count)], is_sse=True)


async def run_checks(base):
    results = []

    async def check(name, fn):
        try:
            detail = await fn()
            results.append((name, True, detail))
            print("PASS", name, detail, flush=True)
        except Exception as exc:
            results.append((name, False, f"{type(exc).__name__}: {exc}"))
            print("FAIL", name, type(exc).__name__, str(exc), flush=True)

    async def metrics():
        state = make_state(base, "/timed", concurrency=1, duration_seconds=1, timeout=1)
        state.started_at = time.perf_counter()
        async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
            await _one(state, client, state.started_at)
        state.finished_at = time.perf_counter()
        snap = _metrics_snapshot(state)
        assert state.error_count == 0 and state.total_count == 1, snap
        assert 15 <= snap["sse"]["ttft"]["avg"] <= 200, snap
        assert 40 <= snap["sse"]["tpot"]["avg"] <= 150, snap
        assert snap["sse"]["e2e"]["avg"] >= 130, snap
        return snap["sse"]

    async def deadline():
        state = make_state(base, "/idle", concurrency=1, duration_seconds=0.3, timeout=3)
        started = time.perf_counter()
        await asyncio.wait_for(run_sse(state), timeout=1.5)
        elapsed = time.perf_counter() - started
        assert elapsed < 1 and state.active == 0 and state.total_count > 0, (elapsed, state.active, state.total_count)
        return {"elapsed": round(elapsed, 3), "active": state.active}

    async def stop():
        state = make_state(base, "/idle", concurrency=1, duration_seconds=10, timeout=3)
        task = asyncio.create_task(run_sse(state))
        await asyncio.sleep(0.15)
        started = time.perf_counter()
        state.cancel = True
        await asyncio.wait_for(task, timeout=1.5)
        elapsed = time.perf_counter() - started
        assert elapsed < 1 and state.active == 0 and state.total_count > 0, (elapsed, state.active, state.total_count)
        return {"stop_elapsed": round(elapsed, 3), "active": state.active}

    async def timeout():
        state = make_state(base, "/timeout", concurrency=1, duration_seconds=2, timeout=0.12)
        state.started_at = time.perf_counter()
        async with httpx.AsyncClient(timeout=0.12, trust_env=False) as client:
            await _one(state, client, state.started_at)
        assert state.total_count == 1 and state.error_count == 1, (state.total_count, state.error_count, state.errors)
        return {"total": state.total_count, "errors": state.error_count}

    async def heartbeat_timeout():
        state = make_state(base, "/heartbeat", concurrency=1, duration_seconds=2, timeout=0.12)
        state.started_at = time.perf_counter()
        async with httpx.AsyncClient(timeout=0.12, trust_env=False) as client:
            await _one(state, client, state.started_at)
        elapsed = time.perf_counter() - state.started_at
        assert state.error_count == 1 and elapsed < 0.5, (elapsed, state.error_count, state.errors)
        return {"elapsed": round(elapsed, 3), "errors": state.error_count}

    async def empty_and_error():
        counts = []
        for path in ("/empty", "/error"):
            state = make_state(base, path, concurrency=1, duration_seconds=1, timeout=1)
            state.started_at = time.perf_counter()
            async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
                await _one(state, client, state.started_at)
            assert state.total_count == state.error_count == 1, (path, state.total_count, state.error_count)
            counts.append({"path": path, "errors": state.error_count, "message": state.errors})
        return counts

    async def concurrency():
        results = []
        for path, kw, limit in (("/fixed", {"concurrency": 2, "duration_seconds": 0.5}, 2),
                                ("/staircase", {"mode": "staircase", "start_concurrency": 1, "step_increment": 1, "total_steps": 2, "step_seconds": 0.35}, 2)):
            state = make_state(base, path, timeout=1, **kw)
            await asyncio.wait_for(run_sse(state), timeout=2)
            assert 1 <= Fixture.peak[path] <= limit and state.active == 0, (Fixture.peak[path], state.active)
            if state.step_count == 2:
                assert all(bucket.total_count > 0 for bucket in state.buckets), [bucket.total_count for bucket in state.buckets]
            results.append({"mode": state.req.mode, "peak": Fixture.peak[path], "requests": state.total_count,
                            "steps": [bucket.total_count for bucket in state.buckets]})
        return results

    for name, fn in (("TTFT/TPOT/E2E", metrics), ("total-duration cutoff", deadline), ("stop idle connection", stop),
                     ("idle request timeout counts as error", timeout), ("heartbeat request timeout counts as error", heartbeat_timeout),
                     ("empty/HTTP error rates", empty_and_error), ("fixed/staircase concurrency", concurrency)):
        await check(name, fn)
    if any(not passed for _, passed, _ in results):
        raise AssertionError(json.dumps(results, ensure_ascii=False))


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        asyncio.run(run_checks(f"http://127.0.0.1:{server.server_port}"))
    finally:
        Fixture.stop.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


if __name__ == "__main__":
    main()
