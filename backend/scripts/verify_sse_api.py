"""Exercise API debug streaming against an isolated loopback HTTP fixture.

Run in the backend container: python scripts/verify_sse_api.py
No application records are created and no external service is contacted.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import secrets
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import httpx
from sqlalchemy import delete, func

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.database import SyncSessionLocal
from app.models import PlatformUser
from app.routers import apitest
from app.routers.url_lock import busy_holder
from app.services.case_gen_lock import cases_holder


SPLIT_BODY = "data: first\n\ndata: 中文🙂\n\ndata: [DONE]\n\n"


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            if self.path == "/plain":
                body = json.dumps({"message": "普通请求正常"}, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/http-error":
                body = b'{"error":"fixture-unavailable"}'
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            if self.path == "/broken":
                self.send_header("Content-Length", "10000")
            self.end_headers()
            self.wfile.write(b"data: first\n\n")
            self.wfile.flush()
            if self.path == "/split":
                encoded = "data: 中文🙂\n\n".encode()
                # Split inside a multibyte UTF-8 character, then delay the last event.
                self.wfile.write(encoded[:7])
                self.wfile.flush()
                time.sleep(0.05)
                self.wfile.write(encoded[7:])
                self.wfile.flush()
                time.sleep(0.65)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            elif self.path == "/timeout":
                time.sleep(1.0)
            elif self.path == "/disconnect":
                for _ in range(100):
                    time.sleep(0.04)
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass


def payload(url: str, **extra) -> dict:
    return {
        "method": "GET", "url": url,
        "headers": [{"key": "Accept", "value": "text/event-stream", "enabled": True}],
        "timeout": 2, **extra,
    }


def wait_unlocked(url: str, interface_id: int | None = None) -> None:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if busy_holder(url) is None and (interface_id is None or cases_holder(interface_id) is None):
            return
        time.sleep(0.02)
    raise AssertionError(f"stream locks were not released: url={busy_holder(url)}, cases={cases_holder(interface_id) if interface_id else None}")


def events_from(api: httpx.Client, url: str, **extra) -> list[dict]:
    response = api.post("/api/apitest/send", json=payload(url, **extra))
    response.raise_for_status()
    assert response.headers["content-type"].startswith("application/x-ndjson"), response.text
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


def login_if_needed(api: httpx.Client) -> str:
    if not settings.auth_enabled:
        return ""
    username = "Verify" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(6))
    response = api.post("/api/auth/register", json={
        "phone": "139" + f"{secrets.randbelow(100_000_000):08d}",
        "username": username,
        "password": "verify-pass",
    })
    response.raise_for_status()
    return username


async def verify_byte_limit() -> None:
    # Exercise the real stream conversion with small limits so acceptance output
    # does not fill the server log with multiple megabytes of fixture data.
    class Body(httpx.AsyncByteStream):
        def __init__(self, data: bytes):
            self.data = data

        async def __aiter__(self):
            yield self.data

    async def no_release(*_args):
        pass

    for source, expected_truncated in ((b"abcdefgh", False), (b"abcdefghijkl", True)):
        transport = httpx.MockTransport(lambda request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Body(source),
        ))
        request = apitest.ApiTestRequest(**payload("http://127.0.0.1/limit"))
        with patch.object(apitest, "MAX_BODY_BYTES", 8), patch.object(apitest, "release", no_release), \
                patch.object(apitest, "_client", lambda _: httpx.AsyncClient(transport=transport)), \
                patch.object(apitest, "_print_sse_body", lambda _: None), contextlib.redirect_stdout(io.StringIO()):
            events = [json.loads(item) async for item in apitest._iter_sse(
                request, "GET", {}, request.url, None, None,
            )]
        body = "".join(event.get("text", "") for event in events)
        assert body == "abcdefgh", (source, body, events)
        assert events[-1]["size"] == 8, events[-1]
        assert events[-1]["truncated"] is expected_truncated, events[-1]
    print("PASS SSE byte limit: exact boundary and oversized upstream chunk", flush=True)


def main() -> None:
    fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    fixture.daemon_threads = True
    threading.Thread(target=fixture.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{fixture.server_port}"
    # Synthetic IDs only address Redis locks; the debug endpoint creates no row.
    interface_id = 2_000_000_000 + (uuid.uuid4().int % 100_000_000)
    auth_username = ""
    try:
        with httpx.Client(base_url="http://127.0.0.1:8000", timeout=10, trust_env=False) as api:
            auth_username = login_if_needed(api)
            response = api.post("/api/apitest/send", json={"method": "GET", "url": base + "/plain"})
            response.raise_for_status()
            result = response.json()
            assert result["ok"] and result["status_code"] == 200, result
            assert json.loads(result["body"])["message"] == "普通请求正常", result
            wait_unlocked(base + "/plain")
            print("PASS regular API: JSON response, Chinese text, lock cleanup", flush=True)

            started = time.monotonic()
            seen = []
            first_chunk_at = None
            with api.stream("POST", "/api/apitest/send", json=payload(base + "/split")) as stream:
                stream.raise_for_status()
                for line in stream.iter_lines():
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    seen.append(event)
                    if event["event"] == "chunk" and first_chunk_at is None:
                        first_chunk_at = time.monotonic() - started
            elapsed = time.monotonic() - started
            assert seen[0]["event"] == "meta" and seen[-1]["event"] == "done", seen
            assert first_chunk_at is not None and first_chunk_at < elapsed - 0.4, (first_chunk_at, elapsed)
            assert "".join(event.get("text", "") for event in seen) == SPLIT_BODY, seen
            assert seen[-1]["size"] == len(SPLIT_BODY.encode()) and not seen[-1]["truncated"], seen[-1]
            wait_unlocked(base + "/split")
            print(f"PASS SSE incrementality and split UTF-8: first chunk {first_chunk_at:.3f}s, total {elapsed:.3f}s", flush=True)

            seen = events_from(api, base + "/http-error")
            assert seen[0]["status_code"] == 503 and seen[-1]["event"] == "done", seen
            assert "fixture-unavailable" in "".join(event.get("text", "") for event in seen), seen
            wait_unlocked(base + "/http-error")
            print("PASS SSE upstream HTTP error: 503 and response body preserved", flush=True)

            started = time.monotonic()
            seen = events_from(api, base + "/timeout", timeout=0.2, interface_id=interface_id)
            assert seen[-1]["event"] == "done" and "超时" in seen[-1]["error"], seen
            assert "first" in "".join(event.get("text", "") for event in seen), seen
            assert time.monotonic() - started < 0.9, seen
            wait_unlocked(base + "/timeout", interface_id)
            print("PASS SSE read timeout: partial body retained, both locks released", flush=True)

            disconnect_url = base + "/disconnect"
            with api.stream("POST", "/api/apitest/send", json=payload(disconnect_url, interface_id=interface_id)) as stream:
                lines = stream.iter_lines()
                first = json.loads(next(lines))
                assert first["event"] == "meta", first
                assert busy_holder(disconnect_url) == "debug"
                assert cases_holder(interface_id) is not None
                blocked = api.post("/api/apitest/send", json=payload(disconnect_url)).json()
                assert not blocked["ok"] and blocked["error"], blocked
                for line in lines:
                    if json.loads(line).get("event") == "chunk":
                        break
            wait_unlocked(disconnect_url, interface_id)
            print("PASS SSE client disconnect: concurrent debug blocked, URL and case locks released", flush=True)

            seen = events_from(api, base + "/broken", interface_id=interface_id)
            assert seen[-1]["event"] == "error" and "RemoteProtocolError" in seen[-1]["error"], seen
            wait_unlocked(base + "/broken", interface_id)
            print("PASS SSE broken upstream: error event returned and both locks released", flush=True)

        asyncio.run(verify_byte_limit())
        print("PASS all isolated SSE API acceptance checks", flush=True)
    finally:
        fixture.shutdown()
        fixture.server_close()
        if auth_username:
            with SyncSessionLocal() as db:
                db.execute(delete(PlatformUser).where(func.lower(PlatformUser.username) == auth_username.lower()))
                db.commit()


if __name__ == "__main__":
    main()
