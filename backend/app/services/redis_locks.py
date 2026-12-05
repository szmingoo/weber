from contextlib import contextmanager
from collections.abc import Iterator
import logging
import threading
import uuid

from redis import Redis

from app.config import settings

LOCK_NS = "autotest:lock"
CATALOG_LOCK_KEY = f"{LOCK_NS}:catalog"
RUN_DUE_LOCK_KEY = f"{LOCK_NS}:run_due"
_LEGACY_CATALOG_KEYS = ("autotest:catalog_sync_lock",)
_LEGACY_RUN_DUE_KEYS = ("autotest:run_due_schedules",)

# 锁 value 编码为「token::payload」：token 唯一标识持有者（防误删/误续他人锁），
# payload 承载可读信息（操作名 / perftest·debug / execution_id），不影响现有提示语义。
_SEP = "::"


def new_token() -> str:
    """生成持有者唯一 token（uuid4 hex）。"""
    return uuid.uuid4().hex


def _pack(token: str, payload: str = "") -> str:
    return f"{token}{_SEP}{payload}"


def _owner_of(value: str | None) -> str | None:
    """取 value 的 owner token 段；无分隔符时把整体当 owner（兼容旧值/裸值）。"""
    if not value:
        return None
    i = value.find(_SEP)
    return value[:i] if i >= 0 else value


def payload_of(value: str | None) -> str | None:
    """取 value 的 payload 段（可读 holder）；无分隔符时返回原值。"""
    if not value:
        return None
    i = value.find(_SEP)
    return value[i + len(_SEP):] if i >= 0 else value


# 仅当 key 当前 owner == token 时才删除 / 续期，避免「A 锁过期→B 抢→A 误删/续 B 的锁」。
_RELEASE_SCRIPT = """
local v = redis.call('GET', KEYS[1])
if not v then return 0 end
local i = string.find(v, '::', 1, true)
local owner = i and string.sub(v, 1, i - 1) or v
if owner == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""

_TOUCH_SCRIPT = """
local v = redis.call('GET', KEYS[1])
if not v then return 0 end
local i = string.find(v, '::', 1, true)
local owner = i and string.sub(v, 1, i - 1) or v
if owner == ARGV[1] then return redis.call('EXPIRE', KEYS[1], ARGV[2]) end
return 0
"""

# 仅当 pair 锁 payload（持有者 execution_id）仍匹配时才删除：
# 中止/收尾时若锁已被后继执行接管，不能误删后继持有者的锁。
_RELEASE_IF_PAYLOAD_SCRIPT = """
local v = redis.call('GET', KEYS[1])
if not v then return 0 end
local i = string.find(v, '::', 1, true)
local payload = i and string.sub(v, i + 2) or v
if payload == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""


def safe_release(client: Redis, key: str, token: str) -> bool:
    """owner 校验的安全释放：返回是否实际删除。"""
    return bool(client.eval(_RELEASE_SCRIPT, 1, key, token))


def safe_touch(client: Redis, key: str, token: str, ttl: int) -> bool:
    """owner 校验的安全续期：返回是否实际续期。"""
    return bool(client.eval(_TOUCH_SCRIPT, 1, key, token, int(ttl)))


def redis_client() -> Redis:
    return Redis.from_url(settings.redis_url, decode_responses=True)


def _delete_keys(*keys: str) -> None:
    existing = [key for key in keys if key]
    if existing:
        redis_client().delete(*existing)


def _pair_run_key(online_id: str, offline_id: str) -> str:
    return f"{LOCK_NS}:pair:{online_id}:{offline_id}"


def _legacy_pair_keys(online_id: str, offline_id: str) -> tuple[str, str]:
    return (
        f"autotest:pair_run:{online_id}:{offline_id}",
        f"autotest:manual_pair:{online_id}:{offline_id}",
    )


def _pair_holder_finished(holder: str | None) -> bool:
    if not holder or holder in {"1", "0"}:
        return False
    try:
        execution_id = int(holder)
    except ValueError:
        return False
    from app.database import SyncSessionLocal
    from app.models import TaskExecution
    from app.services.execution_phase import execution_compare_finished

    with SyncSessionLocal() as db:
        row = db.get(TaskExecution, execution_id)
        if row is None:
            return False
        return execution_compare_finished(row)


def try_acquire_run_due_lock() -> str | None:
    """成功返回持有者 token；已被占用返回 None。"""
    _delete_keys(*_LEGACY_RUN_DUE_KEYS)
    ttl = max(60, int(settings.run_due_lock_seconds))
    token = new_token()
    if redis_client().set(RUN_DUE_LOCK_KEY, _pack(token), nx=True, ex=ttl):
        return token
    return None


def release_run_due_lock(token: str | None = None) -> None:
    client = redis_client()
    if token:
        safe_release(client, RUN_DUE_LOCK_KEY, token)
    else:
        _delete_keys(RUN_DUE_LOCK_KEY, *_LEGACY_RUN_DUE_KEYS)
    _delete_keys(*_LEGACY_RUN_DUE_KEYS)


def touch_run_due_lock(token: str | None = None) -> None:
    ttl = max(60, int(settings.run_due_lock_seconds))
    client = redis_client()
    if token:
        safe_touch(client, RUN_DUE_LOCK_KEY, token, ttl)
    elif client.get(RUN_DUE_LOCK_KEY):
        client.expire(RUN_DUE_LOCK_KEY, ttl)


def try_acquire_pair_run(online_id: str, offline_id: str, execution_id: int | None = None) -> str | None:
    """成功返回持有者 token；已被占用返回 None（truthy 语义兼容旧 bool 用法）。"""
    _delete_keys(*_legacy_pair_keys(online_id, offline_id))
    key = _pair_run_key(online_id, offline_id)
    ttl = max(60, int(settings.stale_execution_seconds))
    payload = str(execution_id) if execution_id is not None else "0"
    client = redis_client()
    token = new_token()
    if client.set(key, _pack(token, payload), nx=True, ex=ttl):
        return token
    holder = client.get(key)
    if not _pair_holder_finished(payload_of(holder)):
        return None
    # 占用方对应的执行已在 DB 标记完成（锁未正常释放），抢占
    client.delete(key)
    if client.set(key, _pack(token, payload), nx=True, ex=ttl):
        return token
    return None


def bind_pair_run(online_id: str, offline_id: str, execution_id: int, token: str | None = None) -> None:
    """把 pair 锁 payload 绑定为 execution_id；保留原 owner token（若未提供则用当前 owner）。"""
    key = _pair_run_key(online_id, offline_id)
    ttl = max(60, int(settings.stale_execution_seconds))
    client = redis_client()
    cur = client.get(key)
    if cur is None:
        return
    owner = token or _owner_of(cur)
    client.set(key, _pack(owner or new_token(), str(execution_id)), xx=True, ex=ttl)


def release_pair_run(online_id: str, offline_id: str, token: str | None = None) -> None:
    """释放 pair 锁。传 token 则 owner 校验；不传则强制删除（清理/兼容旧调用与测试）。"""
    _delete_keys(*_legacy_pair_keys(online_id, offline_id))
    client = redis_client()
    key = _pair_run_key(online_id, offline_id)
    if token:
        safe_release(client, key, token)
    else:
        _delete_keys(key)


def release_pair_run_if_holder(online_id: str, offline_id: str, execution_id: int) -> bool:
    """仅当 pair 锁仍由该 execution 持有时释放；返回是否实际删除（防误删后继持有者的锁）。"""
    key = _pair_run_key(online_id, offline_id)
    return bool(redis_client().eval(_RELEASE_IF_PAYLOAD_SCRIPT, 1, key, str(execution_id)))


def touch_pair_run(online_id: str, offline_id: str, token: str | None = None) -> None:
    """续期 pair 锁。传 token 则 owner 校验；不传则存在即续（兼容心跳未持 token 的场景）。"""
    ttl = max(60, int(settings.stale_execution_seconds))
    client = redis_client()
    key = _pair_run_key(online_id, offline_id)
    if token:
        safe_touch(client, key, token, ttl)
    elif client.get(key):
        client.expire(key, ttl)


logger = logging.getLogger(__name__)


@contextmanager
def pair_lock_heartbeat(pairs: list[tuple[str, str]]) -> Iterator[None]:
    cleaned = [(str(online), str(offline)) for online, offline in pairs if online and offline]
    if not cleaned:
        yield
        return
    interval = float(settings.pair_lock_heartbeat_seconds)
    if interval <= 0:
        interval = 60
    stop = threading.Event()

    def _run() -> None:
        while not stop.wait(interval):
            for online, offline in cleaned:
                try:
                    touch_pair_run(online, offline)
                except Exception:
                    logger.exception("pair lock heartbeat failed online=%s offline=%s", online, offline)

    thread = threading.Thread(target=_run, name="pair-lock-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1)
