"""Shared target validation and report URL redaction for OWASP ZAP scans."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SENSITIVE = re.compile(r"token|password|passwd|secret|session|authorization|api[-_]?key|jwt", re.I)
LEVELS = ("high", "medium", "low", "info")


def normalize_url(value: str) -> str:
    value = value.strip()
    if any(ord(char) < 32 for char in value) or "\\" in value:
        raise ValueError("请输入有效的 HTTP / HTTPS 网址")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("请输入完整的 HTTP / HTTPS 网址，且不要在网址中携带账号密码")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("网址端口无效") from exc
    if len(value) > 2000:
        raise ValueError("网址不能超过 2000 个字符")
    return value


def origin(url: str) -> tuple:
    parsed = urlsplit(url)
    return parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.port or (443 if parsed.scheme == "https" else 80)


def public_url(url: str) -> str:
    """Redact every parameter value, including SPA route parameters."""
    parsed = urlsplit(url)
    query = urlencode([(key, "[已隐藏]") for key, _ in parse_qsl(parsed.query, keep_blank_values=True)])
    fragment = parsed.fragment.split("?", 1)[0]
    if "=" in fragment or SENSITIVE.search(fragment):
        fragment = "[已隐藏]"
    path = re.sub(r"[A-Za-z0-9_.=-]{40,}", "[已隐藏]", parsed.path)
    return urlunsplit((parsed.scheme, parsed.netloc, path, query, fragment))[:2000]
