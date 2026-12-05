"""按接口 URL 互斥锁（基于 Redis）：防止同一 URL 同时被压测 / 调试。

以归一化后的 URL（scheme+host+port+path，去掉 query/fragment/默认端口/末尾斜杠）为键。
压测与调试共用同一把锁，互相排斥。

- TTL 自动过期：进程崩溃 / 异常未 release 时，锁会在 TTL 后自动释放，避免永久死锁。
- 跨进程：基于 Redis，多 worker 下「压测中删接口 / 同 URL 并发」同样生效。
- 长任务（压测）需配合 heartbeat 续期。
"""
from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit

from app.services.redis_locks import _pack, new_token, payload_of, redis_client, safe_release, safe_touch

NS = "autotest:lock:url"

# holder 取值：perftest / debug


def normalize_url(url: str) -> str:
    try:
        p = urlsplit(url.strip())
        scheme = (p.scheme or "http").lower()
        host = (p.hostname or "").lower()
        port = p.port
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            port = None
        netloc = host + (f":{port}" if port else "")
        path = p.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        return urlunsplit((scheme, netloc, path, "", ""))
    except Exception:  # noqa: BLE001
        return url.strip().lower()


def _key(url: str) -> str:
    return f"{NS}:{normalize_url(url)}"


def busy_holder(url: str) -> str | None:
    """当前占用方 holder（payload 段），用于被拒提示；未占用返回 None。"""
    return payload_of(redis_client().get(_key(url)))


async def acquire(
    url: str, holder: str, owner_id: str | None = None, ttl: int = 120
) -> tuple[str | None, str | None]:
    """尝试占用 URL。成功返回 (token, None)；已被占用返回 (None, 占用者 holder)。"""
    client = redis_client()
    key = _key(url)
    token = new_token()
    if client.set(key, _pack(token, holder), nx=True, ex=max(1, int(ttl))):
        return token, None
    return None, payload_of(client.get(key)) or holder


async def release(url: str, token: str | None = None) -> None:
    """释放 URL 锁。传 token 走 owner 校验；不传则强制删除（兜底）。"""
    client = redis_client()
    key = _key(url)
    if token:
        safe_release(client, key, token)
    else:
        client.delete(key)


def touch(url: str, ttl: int, token: str | None = None) -> None:
    """续期（仅当锁仍属于 token 时；不传 token 则存在即续）。"""
    client = redis_client()
    key = _key(url)
    if token:
        safe_touch(client, key, token, max(1, int(ttl)))
    elif client.get(key) is not None:
        client.expire(key, max(1, int(ttl)))


@contextmanager
def heartbeat(url: str, ttl: int, token: str | None = None, interval: float | None = None) -> Iterator[None]:
    """长任务（压测）持有期间后台续期，防止 TTL 中途过期。"""
    interval = interval or max(5.0, ttl / 3.0)
    stop = threading.Event()

    def _run() -> None:
        while not stop.wait(interval):
            try:
                touch(url, ttl, token)
            except Exception:  # noqa: BLE001
                pass

    thread = threading.Thread(target=_run, name=f"url-lock-hb-{normalize_url(url)[:24]}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1)


def holder_label(holder: str) -> str:
    return {"perftest": "压测", "debug": "调试"}.get(holder, "使用")
