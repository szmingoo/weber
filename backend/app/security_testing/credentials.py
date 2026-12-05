"""One-use encrypted scan credentials; never put credentials in broker arguments or reports."""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from sqlalchemy import func, select
from redis.exceptions import RedisError

from app.config import settings
from app.database import SyncSessionLocal
from app.security_testing.rules import normalize_url, origin
from app.services.redis_locks import redis_client

HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
BLOCKED_HEADERS = {"host", "cookie", "content-length", "connection", "transfer-encoding", "proxy-authorization", "x-zap-api-key"}
TTL = 1800
logger = logging.getLogger(__name__)


def cookie_pairs(value):
    value = value.strip()
    if value.lower().startswith("cookie:"):
        value = value[7:].strip()
    if any(ord(char) < 32 or ord(char) > 255 for char in value):
        raise ValueError("Cookie 不能包含换行或无效字符")
    pairs = []
    names = set()
    for part in value.split(";"):
        if not part.strip():
            continue
        name, separator, content = part.strip().partition("=")
        if not separator or not HEADER.fullmatch(name) or name in names:
            raise ValueError("Cookie 格式应为 name=value; name2=value2，且名称不能重复")
        names.add(name)
        pairs.append((name, content))
    return pairs


class ScanCredentials(BaseModel):
    auth_header_key: str = ""
    auth_header_value: SecretStr = SecretStr("")
    cookie: SecretStr = SecretStr("")
    token: SecretStr = SecretStr("")
    token_header: str = "Authorization"
    local_storage: dict[str, str] = Field(default_factory=dict)
    session_storage: dict[str, str] = Field(default_factory=dict)
    verification_url: str = ""

    @field_validator("auth_header_key")
    @classmethod
    def valid_auth_header_key(cls, value):
        value = value.strip()
        if value and (len(value) > 80 or not HEADER.fullmatch(value) or value.lower() in BLOCKED_HEADERS - {"cookie"}):
            raise ValueError("请输入有效的鉴权 Header key")
        return value

    @field_validator("auth_header_value")
    @classmethod
    def valid_auth_header_value(cls, value):
        raw = value.get_secret_value()
        if len(raw) > 32000 or any(ord(char) < 32 or ord(char) > 255 for char in raw):
            raise ValueError("鉴权 Header value 不能包含换行或无效字符，且不能超过 32000 个字符")
        return value

    @model_validator(mode="after")
    def paired_header(self):
        raw = self.auth_header_value.get_secret_value().strip()
        if bool(self.auth_header_key) != bool(raw):
            raise ValueError("鉴权 Header 的 key 和 value 需同时填写，或全部留空")
        if self.auth_header_key.lower() == "cookie":
            cookie_pairs(raw)
        return self

    @field_validator("cookie")
    @classmethod
    def valid_cookie(cls, value):
        if len(value.get_secret_value()) > 32000:
            raise ValueError("Cookie 不能超过 32000 个字符")
        cookie_pairs(value.get_secret_value())
        return value

    @field_validator("token")
    @classmethod
    def valid_token(cls, value):
        raw = value.get_secret_value()
        if len(raw) > 16000 or any(ord(char) < 32 or ord(char) > 255 for char in raw):
            raise ValueError("Token 不能包含换行或无效字符，且不能超过 16000 个字符")
        return value

    @field_validator("token_header")
    @classmethod
    def valid_header(cls, value):
        value = value.strip()
        if len(value) > 80 or not HEADER.fullmatch(value) or value.lower() in BLOCKED_HEADERS:
            raise ValueError("请输入有效的认证请求头名称")
        return value

    @field_validator("local_storage", "session_storage")
    @classmethod
    def valid_storage(cls, value):
        if len(value) > 100 or len(json.dumps(value, ensure_ascii=False)) > 65536:
            raise ValueError("浏览器存储最多支持 100 项、65536 个字符")
        return value

    @field_validator("verification_url")
    @classmethod
    def valid_verification(cls, value):
        return normalize_url(value) if value.strip() else ""

    def payload(self):
        return {**self.model_dump(include=set(ScanCredentials.model_fields) - {"cookie", "token", "auth_header_value"}),
                "cookie": self.cookie.get_secret_value(), "token": self.token.get_secret_value(),
                "auth_header_value": self.auth_header_value.get_secret_value()}

    def headers(self):
        token = self.token.get_secret_value().strip()
        if token.lower().startswith(self.token_header.lower() + ":"):
            token = token[len(self.token_header) + 1:].strip()
        if token and self.token_header.lower() == "authorization" and not re.match(r"\w+\s+", token):
            token = "Bearer " + token
        headers = {self.token_header: token} if token else {}
        if self.auth_header_key:
            headers[self.auth_header_key] = self.auth_header_value.get_secret_value().strip()
        return headers

    def browser_cookies(self):
        pairs = dict(cookie_pairs(self.cookie.get_secret_value()))
        if self.auth_header_key.lower() == "cookie":
            pairs.update(cookie_pairs(self.auth_header_value.get_secret_value()))
        return list(pairs.items())

    def method(self):
        methods = []
        if self.auth_header_key: methods.append("鉴权 Header")
        if self.cookie.get_secret_value().strip(): methods.append("Cookie")
        if self.token.get_secret_value().strip(): methods.append("Token")
        if self.local_storage or self.session_storage: methods.append("浏览器存储")
        return " + ".join(methods) or "无需认证"


def key(run_id):
    return f"autotest:security:{run_id}:credentials"


def _cipher_key():
    value = settings.auth_secret_key or settings.security_zap_api_key
    if not value:
        raise ValueError("扫描服务尚未配置认证信息加密密钥")
    return value


def encrypt(credentials) -> str:
    """Encrypt a credential payload once; the cipher can live in Redis and the DB."""
    with SyncSessionLocal() as db:
        return db.scalar(select(func.encode(func.pgp_sym_encrypt(json.dumps(credentials.payload()), _cipher_key()), "base64")))


def restore(cipher) -> ScanCredentials:
    try:
        with SyncSessionLocal() as db:
            raw = db.scalar(select(func.pgp_sym_decrypt(func.decode(cipher, "base64"), _cipher_key())))
        return ScanCredentials.model_validate_json(raw)
    except Exception as exc:
        raise ValueError("认证信息无法读取，请重新提交本次扫描") from exc


def store_cipher(run_id, cipher):
    redis_client().set(key(run_id), cipher, ex=TTL)


def store(run_id, credentials):
    store_cipher(run_id, encrypt(credentials))


def take(run_id):
    encrypted = redis_client().getdel(key(run_id))
    if not encrypted:
        raise ValueError("认证信息已过期或任务来自旧版本，请重新填写鉴权 Header 发起扫描")
    return restore(encrypted)


def discard(run_id):
    try:
        redis_client().delete(key(run_id))
    except RedisError:
        # The encrypted entry also has a fixed expiry; a cache outage must not
        # prevent the task's terminal state from being saved.
        logger.warning("scan credential cache cleanup unavailable for task %s", run_id)


def apply_to_browser(context, target, credentials):
    root = urlsplit(target)
    pairs = credentials.browser_cookies()
    if pairs:
        context.add_cookies([{"name": name, "value": value, "url": f"{root.scheme}://{root.netloc}/"} for name, value in pairs])
    storage = {"origin": f"{root.scheme}://{root.netloc}", "local": credentials.local_storage, "session": credentials.session_storage}
    if storage["local"] or storage["session"]:
        context.add_init_script("""(() => { const c = %s; if(location.origin !== c.origin) return;
          for(const [k,v] of Object.entries(c.local)) localStorage.setItem(k,v);
          for(const [k,v] of Object.entries(c.session)) sessionStorage.setItem(k,v);
        })();""" % json.dumps(storage))
