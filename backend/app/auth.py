"""Platform session authentication.

Login accounts live in platform_users with a salted password hash. The browser
receives only a short-lived, signed HttpOnly cookie.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any

from fastapi import HTTPException, Request

from app.config import settings


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _sign(value: str) -> str:
    return _b64(hmac.new(settings.auth_secret_key.encode("utf-8"), value.encode("ascii"), hashlib.sha256).digest())


_PBKDF2_ROUNDS = 120_000
USERNAME_PATTERN = re.compile(r"^[A-Za-z]{3,32}$")
PHONE_PATTERN = re.compile(r"^1[3-9]\d{9}$")


def auth_configured() -> bool:
    return settings.auth_enabled


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${_PBKDF2_ROUNDS}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, rounds_s, salt_s, digest_s = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        rounds = int(rounds_s)
        if rounds < 1 or rounds > 1_000_000:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), _unb64(salt_s), rounds)
        return hmac.compare_digest(actual, _unb64(digest_s))
    except (ValueError, TypeError, binascii.Error):
        return False


def issue_session(username: str, auth_version: int = 0) -> str:
    now = int(time.time())
    payload = _b64(json.dumps({"sub": username, "ver": auth_version, "iat": now, "exp": now + settings.auth_session_ttl_seconds}, separators=(",", ":")).encode("utf-8"))
    return f"{payload}.{_sign(payload)}"


def verify_session(token: str | None) -> dict[str, Any] | None:
    if not token or not settings.auth_enabled:
        return None
    try:
        payload, signature = token.split(".", 1)
        if not hmac.compare_digest(signature, _sign(payload)):
            return None
        data = json.loads(_unb64(payload))
        if not isinstance(data, dict) or int(data.get("exp", 0)) <= int(time.time()):
            return None
        subject = data.get("sub")
        if not isinstance(subject, str) or not subject.strip():
            return None
        version = data.get("ver", 0)
        if not isinstance(version, int) or isinstance(version, bool) or version < 0:
            return None
        data["ver"] = version
        return data
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeDecodeError, binascii.Error):
        return None


def current_user(request: Request) -> dict[str, Any] | None:
    return verify_session(request.cookies.get(settings.auth_cookie_name))


def require_user(request: Request) -> dict[str, Any]:
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    return user
