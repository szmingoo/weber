from __future__ import annotations

import http.client
import socket
import ssl
import time
from contextlib import contextmanager
from contextvars import ContextVar
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse

from app.config import settings

_HOSTS = ContextVar("client_request_hosts", default=None)


@contextmanager
def host_scope(hosts: dict[str, str]):
    token = _HOSTS.set(dict(hosts))
    try:
        yield
    finally:
        _HOSTS.reset(token)


def ssl_context() -> ssl.SSLContext:
    if settings.client_task_ssl_verify:
        return ssl.create_default_context()
    return ssl._create_unverified_context()


def connect_host(hostname: str) -> str:
    hosts = _HOSTS.get()
    if hosts is not None:
        return hosts.get(hostname, hostname)
    pinned = (settings.private_api_connect_ip or "").strip()
    suffix = (settings.comparison_private_domain or "").strip().lower().rstrip(".")
    if pinned and suffix and hostname.endswith(f".{suffix}"):
        return pinned
    return hostname


class _HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, connect_host: str, server_hostname: str, port: int, timeout: int, context: ssl.SSLContext):
        super().__init__(connect_host, port=port, timeout=timeout, context=context)
        self._server_hostname = server_hostname
        # 钉内网 IP 连接时（connect_host != 域名）省略 SNI：内网网关按 SNI 分流的
        # 虚拟主机对私有域名返回空 200/404，实际服务在默认 server 上
        suffix = (settings.comparison_private_domain or "").strip().lower().rstrip(".")
        self._pinned = bool(suffix) and connect_host != server_hostname and server_hostname.endswith(f".{suffix}")

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), self.timeout)
        if self._pinned:
            self.sock = self._context.wrap_socket(sock)
        else:
            self.sock = self._context.wrap_socket(sock, server_hostname=self._server_hostname)


def https_request(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 60,
) -> tuple[int, str | None, bytes, str]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"unsupported url: {url}")
    hostname = parsed.hostname
    port = parsed.port or 443
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    target = connect_host(hostname)
    request_headers = dict(headers or {})
    request_headers["Host"] = hostname
    conn = _HTTPSConnection(target, hostname, port, timeout, ssl_context())
    try:
        conn.request(method, path, body=data, headers=request_headers)
        response = conn.getresponse()
        raw = response.read()
        peer = ""
        if conn.sock is not None:
            try:
                peer_host, peer_port = conn.sock.getpeername()[:2]
                peer = f"{peer_host}:{peer_port}"
            except OSError:
                peer = target
        return int(response.status), response.getheader("Content-Type"), raw, peer
    finally:
        conn.close()


def https_get_bytes(url: str, timeout: int = 60) -> bytes:
    status, _, raw, _ = https_request(url, method="GET", timeout=timeout)
    if status >= 400:
        reason = http.client.responses.get(status, "Error")
        raise HTTPError(url, status, reason, None, BytesIO(raw))
    return raw


class HttpStatusError(Exception):
    def __init__(self, url: str, status: int, content_type: str | None, preview: bytes, peer: str):
        self.url = url
        self.status = status
        self.content_type = content_type
        self.preview = preview
        self.peer = peer
        super().__init__(f"HTTP {status} {url}")


def _request_target(url: str) -> tuple[str, str, int, str]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"unsupported url: {url}")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return parsed.hostname, connect_host(parsed.hostname), parsed.port or 443, path


def _peer_of(conn: http.client.HTTPSConnection, target: str) -> str:
    if conn.sock is None:
        return target
    try:
        peer_host, peer_port = conn.sock.getpeername()[:2]
        return f"{peer_host}:{peer_port}"
    except OSError:
        return target


def _open_response(
    url: str,
    *,
    method: str,
    data: bytes | None,
    headers: dict[str, str] | None,
    connect_timeout: float,
    read_idle_timeout: float,
) -> tuple[http.client.HTTPSConnection, http.client.HTTPResponse, str]:
    hostname, target, port, path = _request_target(url)
    request_headers = dict(headers or {})
    request_headers["Host"] = hostname
    conn = _HTTPSConnection(target, hostname, port, int(connect_timeout), ssl_context())
    try:
        try:
            conn.request(method, path, body=data, headers=request_headers)
        except socket.timeout as exc:
            raise TimeoutError(f"连接超时 {int(connect_timeout)}s: {url}") from exc
        if conn.sock is not None:
            conn.sock.settimeout(read_idle_timeout)
        try:
            response = conn.getresponse()
        except socket.timeout as exc:
            raise TimeoutError(f"下载空闲超过 {int(read_idle_timeout)}s: {url}") from exc
        return conn, response, _peer_of(conn, target)
    except Exception:
        conn.close()
        raise


def read_response_to_file(response: http.client.HTTPResponse, dest: Path, total_timeout: float, url: str) -> int:
    deadline = time.monotonic() + total_timeout
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(dest.suffix + ".part")
    nbytes = 0
    try:
        with tmp_path.open("wb") as handle:
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"下载总时长超过 {int(total_timeout)}s: {url}")
                try:
                    chunk = response.read(1024 * 1024)
                except socket.timeout as exc:
                    raise TimeoutError(f"下载空闲超过 {int(settings.http_read_idle_timeout)}s: {url}") from exc
                if not chunk:
                    break
                handle.write(chunk)
                nbytes += len(chunk)
        if nbytes <= 0:
            raise ValueError(f"empty response: {url}")
        tmp_path.replace(dest)
        return nbytes
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def https_stream_to_path(
    url: str,
    dest: Path,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    connect_timeout: float | None = None,
    read_idle_timeout: float | None = None,
    total_timeout: float | None = None,
) -> tuple[int, str | None, int, str]:
    connect_timeout = settings.http_connect_timeout if connect_timeout is None else connect_timeout
    read_idle_timeout = settings.http_read_idle_timeout if read_idle_timeout is None else read_idle_timeout
    total_timeout = settings.http_total_timeout if total_timeout is None else total_timeout
    conn, response, peer = _open_response(
        url,
        method=method,
        data=data,
        headers=headers,
        connect_timeout=connect_timeout,
        read_idle_timeout=read_idle_timeout,
    )
    try:
        status = int(response.status)
        content_type = response.getheader("Content-Type")
        if status >= 400:
            try:
                preview = response.read(4096)
            except socket.timeout as exc:
                raise TimeoutError(f"下载空闲超过 {int(read_idle_timeout)}s: {url}") from exc
            raise HttpStatusError(url, status, content_type, preview, peer)
        nbytes = read_response_to_file(response, dest, total_timeout, url)
        return status, content_type, nbytes, peer
    finally:
        conn.close()


def _content_length_header(response: http.client.HTTPResponse) -> int | None:
    raw = response.getheader("Content-Length")
    if raw and str(raw).isdigit():
        return int(raw)
    return None


def https_content_length(url: str) -> int | None:
    connect_timeout = settings.http_connect_timeout
    read_idle_timeout = settings.http_read_idle_timeout
    for method in ("HEAD", "GET"):
        try:
            conn, response, _peer = _open_response(
                url,
                method=method,
                data=None,
                headers={"Accept-Encoding": "identity", "Connection": "close"},
                connect_timeout=connect_timeout,
                read_idle_timeout=read_idle_timeout,
            )
        except (OSError, TimeoutError, ValueError):
            continue
        try:
            status = int(response.status)
            length = _content_length_header(response)
            if status < 400 and length is not None:
                return length
        finally:
            conn.close()
    return None
