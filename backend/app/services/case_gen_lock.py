"""接口「用例操作」的跨进程互斥锁（基于 Redis）。

所有会读/写某接口用例的操作（生成 / 执行 / 新建用例 / 删除用例 / 删除接口）
都需先拿到该接口的用例锁，值为当前操作名（holder），用于被拒时给出可读提示。
TTL + 心跳防止进程崩溃后死锁。

键：autotest:lock:cases:{interface_id}  -> 操作名
"""
from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
import logging

from app.services.redis_locks import (
    _pack,
    new_token,
    payload_of,
    redis_client,
    safe_release,
    safe_touch,
)

NS = "autotest:lock:cases"
SCHEDULE_NS = "autotest:lock:schedule"

logger = logging.getLogger(__name__)


class CasesBusy(Exception):
    """接口用例正被其它操作占用，holder 为占用方操作名。"""

    def __init__(self, holder: str):
        self.holder = holder
        super().__init__(holder)


def _key(interface_id: int) -> str:
    return f"{NS}:{int(interface_id)}"


def cases_holder(interface_id: int) -> str | None:
    """当前占用方的可读操作名（payload 段），用于被拒提示。"""
    return payload_of(redis_client().get(_key(interface_id)))


def try_acquire_cases(interface_id: int, op: str, ttl: int) -> str | None:
    """成功返回持有者 token；已被占用返回 None。"""
    token = new_token()
    if redis_client().set(_key(interface_id), _pack(token, op), nx=True, ex=ttl):
        return token
    return None


def release_cases(interface_id: int, token: str | None = None) -> None:
    """释放用例锁。传 token 走 owner 校验；不传则强制删除（清理兜底）。"""
    try:
        client = redis_client()
        key = _key(interface_id)
        if token:
            safe_release(client, key, token)
        else:
            client.delete(key)
    except Exception:
        logger.exception("release cases lock failed interface=%s", interface_id)


def touch_cases(interface_id: int, ttl: int, token: str | None = None) -> None:
    """续期用例锁。传 token 走 owner 校验；不传则存在即续（兼容未持 token 的心跳）。"""
    client = redis_client()
    key = _key(interface_id)
    if token:
        safe_touch(client, key, token, ttl)
    elif client.get(key) is not None:
        client.expire(key, ttl)


def _scan_any(prefix: str) -> bool:
    client = redis_client()
    for key in client.scan_iter(match=f"{prefix}:*", count=200):
        if client.get(key) is not None:
            return True
    return False


def any_cases_busy() -> bool:
    """是否有任意接口的用例正被占用（供定时任务判断是否需要滞后）。"""
    return _scan_any(NS)


def any_schedule_running() -> bool:
    """[DEPRECATED] 是否有定时任务正在执行。

    不再用于接口操作的并发闸门——客户端上传巡检与接口测试业务无关，
    不应阻塞接口用例操作。接口操作的互斥统一由按 interface_id 的 cases_lock
    精确承担。此函数保留仅为兼容潜在引用，新代码请勿使用。
    """
    return _scan_any(SCHEDULE_NS)


@contextmanager
def cases_lock(interface_id: int, op: str, ttl: int = 60) -> Iterator[str]:
    """短操作（新建/删除用例、删除接口、执行）的用例锁。yield 持有者 token。"""
    holder = cases_holder(interface_id)
    if holder is not None:
        raise CasesBusy(holder)
    token = try_acquire_cases(interface_id, op, ttl)
    if not token:
        raise CasesBusy(cases_holder(interface_id) or "操作")
    try:
        yield token
    finally:
        release_cases(interface_id, token)


@contextmanager
def generate_lock(interface_id: int, ttl: int = 90) -> Iterator[str]:
    """生成用例（耗时较长）的用例锁：带心跳续期。yield 持有者 token。"""
    holder = cases_holder(interface_id)
    if holder is not None:
        raise CasesBusy(holder)
    token = try_acquire_cases(interface_id, "生成用例", ttl)
    if not token:
        raise CasesBusy(cases_holder(interface_id) or "操作")
    stop = threading.Event()

    def _heartbeat() -> None:
        while not stop.wait(ttl // 3):
            try:
                touch_cases(interface_id, ttl, token)
            except Exception:
                logger.exception("cases lock heartbeat failed interface=%s", interface_id)

    thread = threading.Thread(target=_heartbeat, name=f"cases-hb-{interface_id}", daemon=True)
    thread.start()
    try:
        yield token
    finally:
        stop.set()
        thread.join(timeout=1)
        release_cases(interface_id, token)
