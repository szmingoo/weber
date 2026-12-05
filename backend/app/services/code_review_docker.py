"""Run local reviews in containers managed by the Docker Engine."""
import logging
import socket
import time
from collections.abc import Callable, Iterator
from typing import BinaryIO

import httpx

from app.config import settings
from app.models import CodeReview, CodeScan
from app.services.code_review import CodeReviewError, ReviewStopRequested
from app.services.code_review_jobs import log_events, runner_environment, runner_image

logger = logging.getLogger(__name__)
LABEL = "cn.weber.autotest.code-review"
DOCKER_SOCKET = "/var/run/docker.sock"
MAX_STREAM_BYTES = 2 * 1024 * 1024


def docker_client() -> httpx.Client:
    transport = httpx.HTTPTransport(uds=DOCKER_SOCKET, retries=1)
    return httpx.Client(base_url="http://docker", transport=transport, timeout=12, trust_env=False)


def request(client: httpx.Client, method: str, path: str, *, allowed=(), **kwargs) -> httpx.Response:
    try:
        response = client.request(method, path, **kwargs)
    except httpx.TransportError:
        raise CodeReviewError("无法连接本地 Docker 审查执行器") from None
    if response.is_success or response.status_code in allowed:
        return response
    raise CodeReviewError(f"Docker 未能执行审查容器操作（HTTP {response.status_code}）")


def create_container(client: httpx.Client, review: CodeReview | CodeScan, name: str, model: dict,
                     model_key: str, token: str) -> str | None:
    env = runner_environment(review, model) | {
        "REVIEW_MODEL_KEY": model_key, "REVIEW_GITLAB_TOKEN": token, "REVIEW_WATCH_WORKER": "1",
    }
    response = request(client, "POST", "/containers/create", allowed=(404, 409), params={"name": name}, json={
        "Image": runner_image(review),
        "Env": [f"{key}={value}" for key, value in env.items()],
        "Labels": {LABEL: name},
        "OpenStdin": True,
        "StdinOnce": True,
        "AttachStdin": True,
        "AttachStdout": True,
        "User": "10001:10001",
        "HostConfig": {
            "NetworkMode": "bridge",
            "AutoRemove": True,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "PidsLimit": 128,
            "Memory": 2 * 1024**3,
            "NanoCpus": 2 * 10**9,
            "Mounts": [{"Type": "volume", "Target": "/work"}],
            "LogConfig": {"Type": "none"},
        },
    })
    if response.status_code == 404:
        if isinstance(review, CodeScan):
            raise CodeReviewError("本地 Docker 中找不到代码扫描镜像，请先构建扫描镜像")
        raise CodeReviewError("本地 Docker 中找不到代码审查镜像，请先构建审查镜像")
    if response.status_code == 409:
        inspection = request(client, "GET", f"/containers/{name}/json", allowed=(404,))
        if inspection.status_code == 404:
            return None
        existing = inspection.json()
        if (existing["Config"].get("Labels") or {}).get(LABEL) != name:
            raise CodeReviewError("本地审查容器名称冲突")
        return existing["Id"] if existing["State"]["Status"] == "created" else None
    return response.json()["Id"]


def attach(conn: socket.socket, stream: BinaryIO, path: str) -> None:
    conn.settimeout(12)
    conn.connect(DOCKER_SOCKET)
    conn.sendall((
        f"POST {path}/attach?stream=1&stdin=1&stdout=1 HTTP/1.1\r\n"
        "Host: docker\r\nConnection: Upgrade\r\nUpgrade: tcp\r\nContent-Length: 0\r\n\r\n"
    ).encode("ascii"))
    response = stream.readline(8192).split()
    if response[1:2] != [b"101"]:
        raise CodeReviewError("无法连接本地审查容器的输出流")
    for _ in range(32):
        if stream.readline(8192) == b"\r\n":
            return
    raise CodeReviewError("本地审查容器的输出流格式无效")


def stdout_chunks(conn: socket.socket, should_stop: Callable[[], bool]) -> Iterator[bytes]:
    deadline = time.monotonic() + settings.code_review_timeout_seconds + 30
    next_stop_check = 0.0
    frames = bytearray()
    received = 0
    while True:
        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError
        if now >= next_stop_check:
            if should_stop():
                raise ReviewStopRequested
            next_stop_check = now + 1
        conn.settimeout(min(deadline, next_stop_check) - now)
        try:
            chunk = conn.recv(64 * 1024)
        except TimeoutError:
            continue
        if not chunk:
            break
        received += len(chunk)
        if received > MAX_STREAM_BYTES:
            raise CodeReviewError("本地审查容器的输出超出上限")
        frames.extend(chunk)
        # Without a TTY, each Docker stream frame has an eight-byte header.
        while len(frames) >= 8:
            end = 8 + int.from_bytes(frames[4:8], "big")
            if end > MAX_STREAM_BYTES:
                raise CodeReviewError("本地审查容器的输出流格式无效")
            if len(frames) < end:
                break
            if frames[0] == 1:
                yield bytes(frames[8:end])
            del frames[:end]
    if frames:
        raise CodeReviewError("本地审查容器的输出流意外中断")


def read_report(conn: socket.socket, on_reviewing: Callable[[], None], should_stop: Callable[[], bool]) -> dict:
    pending = bytearray()
    reviewing = False
    report = None
    for payload in stdout_chunks(conn, should_stop):
        pending.extend(payload)
        end = pending.rfind(b"\n")
        if end < 0:
            continue
        started, event = log_events(pending[:end + 1].decode("utf-8", errors="replace"))
        del pending[:end + 1]
        if started and not reviewing:
            reviewing = True
            on_reviewing()
        if event is not None:
            report = event
    if report is None:
        raise CodeReviewError("本地审查容器退出，未返回审查结果")
    return report


def delete_container(client: httpx.Client, container_id: str) -> None:
    request(client, "DELETE", f"/containers/{container_id}", allowed=(404, 409), params={"force": "true", "v": "true"})


def stop_container(name: str) -> None:
    with docker_client() as client:
        inspection = request(client, "GET", f"/containers/{name}/json", allowed=(404,))
        if inspection.status_code == 404:
            return
        spec = inspection.json()
        if (spec["Config"].get("Labels") or {}).get(LABEL) != name:
            raise CodeReviewError("本地审查容器名称冲突")
        path = f"/containers/{spec['Id']}/json"
        delete_container(client, spec["Id"])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if request(client, "GET", path, allowed=(404,)).status_code == 404:
                return
            time.sleep(0.1)
        raise CodeReviewError("等待本地审查容器清理超时")


def run_container(review: CodeReview | CodeScan, name: str, model: dict, model_key: str, token: str,
                  on_reviewing: Callable[[], None], should_stop: Callable[[], bool]) -> dict | None:
    with docker_client() as client:
        container_id = create_container(client, review, name, model, model_key, token)
        if container_id is None:
            return None
        try:
            path = f"/containers/{container_id}"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                # Attach before starting so even a short-lived container can deliver its report.
                with conn.makefile("rb") as stream:
                    attach(conn, stream, path)
                if should_stop():
                    raise ReviewStopRequested
                request(client, "POST", f"{path}/start", allowed=(304,))
                return read_report(conn, on_reviewing, should_stop)
        except TimeoutError:
            raise CodeReviewError("等待本地审查容器超时") from None
        except OSError:
            raise CodeReviewError("本地审查容器的连接中断") from None
        finally:
            try:
                delete_container(client, container_id)
            except CodeReviewError:
                logger.warning("Could not clean up Docker review container %s", name)
