"""One-use login payloads for background browser exploration."""
import json

from cryptography.fernet import Fernet, InvalidToken
from redis.exceptions import RedisError

from app.services.redis_locks import redis_client

_TTL_SECONDS = 30 * 60


class LoginPayloadError(ValueError):
    pass


def _cache_key(run_id: int) -> str:
    return f"autotest:exploration:{run_id}:login"


def store_login(run_id: int, login: dict[str, str]) -> str:
    # The worker receives only the key. Redis holds only the encrypted payload.
    key = Fernet.generate_key()
    encrypted = Fernet(key).encrypt(json.dumps(login, ensure_ascii=False).encode())
    with redis_client() as client:
        client.set(_cache_key(run_id), encrypted, ex=_TTL_SECONDS)
    return key.decode()


def take_login(run_id: int, key: str) -> dict[str, str]:
    with redis_client() as client:
        encrypted = client.getdel(_cache_key(run_id))
    if not encrypted:
        raise LoginPayloadError("登录信息已过期，请重新填写后发起探索")
    try:
        return json.loads(Fernet(key.encode()).decrypt(encrypted.encode()))
    except (InvalidToken, ValueError):
        raise LoginPayloadError("无法读取登录信息，请重新发起探索") from None


def discard_login(run_id: int) -> None:
    try:
        with redis_client() as client:
            client.delete(_cache_key(run_id))
    except RedisError:
        # The one-use entry also expires independently of task cleanup.
        pass
