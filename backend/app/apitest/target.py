"""把界面里填写的 loopback 地址映射到宿主机。

接口测试/用例执行/压测都由后端容器代替用户发请求。用户在浏览器里填写
`127.0.0.1` 或 `localhost` 时，指的是自己所在的宿主机；但在容器里这些地址
指向容器自身，会直接 Connection refused。这里统一改写成
`host.docker.internal`，保留原端口、路径和查询参数。
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit, urlunsplit

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def normalize_local_target(url: str) -> str:
    """Return *url* with loopback hosts rewritten to the Docker host."""
    raw = (url or "").strip()
    if not raw:
        return raw
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or parts.hostname not in _LOOPBACK_HOSTS:
        return raw

    host = os.getenv("API_TEST_LOOPBACK_HOST", "host.docker.internal").strip() or "host.docker.internal"
    netloc = parts.netloc
    userinfo = ""
    if "@" in netloc:
        userinfo = netloc.rsplit("@", 1)[0] + "@"
    port = f":{parts.port}" if parts.port else ""
    return urlunsplit((parts.scheme, f"{userinfo}{host}{port}", parts.path, parts.query, parts.fragment))
