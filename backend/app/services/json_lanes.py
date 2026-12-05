from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
from contextvars import ContextVar

from app.config import settings
from app.services.redis_locks import LOCK_NS, redis_client

QUEUE_PREPARE = "client_json_prepare"
QUEUE_SMALL = "client_json_small"
QUEUE_MEDIUM = "client_json_medium"
QUEUE_LARGE = "client_json_large"

_LANE_CEILING: ContextVar[int | None] = ContextVar("json_lane_ceiling", default=None)


class RerouteLane(Exception):
    def __init__(self, nbytes: int):
        self.nbytes = int(nbytes)
        super().__init__(f"reroute lane bytes={nbytes}")


class OversizedJson(Exception):
    def __init__(self, nbytes: int):
        self.nbytes = int(nbytes)
        super().__init__(f"JSON 超过上限 {nbytes} 字节，已拒绝解析")


def lane_for_bytes(size: int) -> str:
    if size > int(settings.json_lane_reject_bytes):
        return "reject"
    if size > int(settings.json_lane_large_bytes):
        return "large"
    if size > int(settings.json_lane_small_bytes):
        return "medium"
    return "small"


def queue_for_lane(lane: str) -> str:
    if lane == "medium":
        return QUEUE_MEDIUM
    if lane == "large":
        return QUEUE_LARGE
    if lane == "small":
        return QUEUE_SMALL
    return QUEUE_PREPARE


def lane_ceiling(lane: str) -> int:
    if lane == "medium":
        return int(settings.json_lane_large_bytes)
    if lane == "large":
        return int(settings.json_lane_reject_bytes)
    return int(settings.json_lane_small_bytes)


def decide_route(current_queue: str | None, nbytes: int) -> str | None:
    lane = lane_for_bytes(nbytes)
    if lane == "reject":
        return "reject"
    target = queue_for_lane(lane)
    if current_queue == target:
        return None
    return target


def _pair_bytes_key(online_id: str, offline_id: str) -> str:
    return f"{LOCK_NS}:pair_bytes:{online_id}:{offline_id}"


def load_pair_bytes(online_id: str, offline_id: str) -> int | None:
    raw = redis_client().get(_pair_bytes_key(online_id, offline_id))
    if raw is None or not str(raw).isdigit():
        return None
    return int(raw)


def save_pair_bytes(online_id: str, offline_id: str, nbytes: int) -> None:
    redis_client().set(_pair_bytes_key(online_id, offline_id), str(int(nbytes)))


def queue_for_stored_size(online_id: str, offline_id: str) -> str:
    stored = load_pair_bytes(online_id, offline_id)
    if stored is None:
        return QUEUE_PREPARE
    lane = lane_for_bytes(stored)
    if lane == "reject":
        return QUEUE_PREPARE
    return queue_for_lane(lane)


def enforce_parse_limit(size: int) -> None:
    if size > int(settings.json_lane_reject_bytes):
        raise OversizedJson(size)
    ceiling = _LANE_CEILING.get()
    if ceiling is not None and size > int(ceiling):
        raise RerouteLane(size)


@contextmanager
def lane_ceiling_scope(ceiling: int | None) -> Iterator[None]:
    token = _LANE_CEILING.set(ceiling)
    try:
        yield
    finally:
        _LANE_CEILING.reset(token)


def oss_url(kind: str, relative: str) -> str:
    base = settings.online_oss_base if kind == "online" else settings.offline_oss_base
    return base.rstrip("/") + "/" + relative.lstrip("/")
