"""k6 子进程执行器：启动 k6、实时解析 --out json 指标流，回灌 RunState。"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import time
from datetime import datetime

from app.config import settings

K6_BIN = settings.k6_bin
K6_IMAGE = settings.k6_docker_image
K6_USE_DOCKER = settings.k6_use_docker
# 单机内最多保留的原始耗时样本数（用于分位数估算），超出后只累计计数，避免内存爆掉。
MAX_STORE_SAMPLES = 1_000_000


_docker_ready: bool | None = None


def _docker_k6_ready() -> bool:
    """容器模式是否可用：docker CLI 通 + 目标镜像已拉取（结果缓存，避免每次探测）。"""
    global _docker_ready
    if _docker_ready is not None:
        return _docker_ready
    ready = False
    try:
        import subprocess

        up = subprocess.run(
            ["docker", "version"], capture_output=True, timeout=20
        ).returncode == 0
        if up:
            ready = subprocess.run(
                ["docker", "image", "inspect", K6_IMAGE],
                capture_output=True,
                timeout=30,
            ).returncode == 0
    except Exception:  # noqa: BLE001
        ready = False
    _docker_ready = ready
    return ready


def k6_mode() -> str | None:
    """本次压测使用哪种 k6：docker / binary，都不可用返回 None。

    容器优先（k6_use_docker），docker 没开或镜像没拉好时自动回退本机二进制。
    """
    binary_ok = shutil.which(K6_BIN) is not None
    docker_ok = _docker_k6_ready()
    if K6_USE_DOCKER and docker_ok:
        return "docker"
    if binary_ok:
        return "binary"
    if docker_ok:
        return "docker"
    return None


def k6_available() -> bool:
    return k6_mode() is not None


def _parse_ts(s: str | None, fallback: float) -> float:
    if not s:
        return fallback
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except Exception:  # noqa: BLE001
        return fallback


def _terminate(proc, container: str | None = None) -> None:  # noqa: ANN001
    """终止 k6 及其整个进程树。

    Windows 下 chocolatey 安装的 k6.exe 是 shim，会再拉起真正的 k6 子进程。
    只 terminate 直接子进程会让真正的 k6 变成孤儿继续跑，并持续写 metrics.json，
    导致 _tail_metrics 等不到 EOF、run_k6 卡死、锁迟迟不释放。故必须杀整棵进程树。
    注意：必须先 taskkill /T（此时父进程还在，能遍历到子进程），再 terminate 兜底；
    顺序反了会先杀掉 shim 使真 k6 变孤儿，taskkill /T 就找不到树了。

    容器模式下更要紧：杀掉 docker CLI 不会停止容器里的 k6，必须显式 docker stop，
    否则容器照旧写 metrics.json，同样会让 _tail_metrics 等不到 EOF。
    """
    try:
        import subprocess

        if container:
            subprocess.run(
                ["docker", "stop", "-t", "3", container],
                capture_output=True,
                timeout=30,
            )
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


async def _record(state, elapsed: float, latency: int, status: int, ok: bool) -> None:  # noqa: ANN001
    from app.routers.perftest import _step_index

    step_idx = _step_index(state.req, elapsed, state.step_count)
    async with state.lock:
        state.total_count = getattr(state, "total_count", 0) + 1
        if not ok:
            state.error_count = getattr(state, "error_count", 0) + 1
        if len(state.latencies) < MAX_STORE_SAMPLES:
            state.latencies.append(latency)
            state.statuses.append(status)
            state.oks.append(ok)
        if state.buckets:
            b = state.buckets[step_idx]
            b.total_count = getattr(b, "total_count", 0) + 1
            if not ok:
                b.error_count += 1
            if len(b.latencies) < MAX_STORE_SAMPLES:
                b.latencies.append(latency)
                b.oks.append(ok)


async def _tail_metrics(json_path: str, state, started_wall: float, proc) -> None:  # noqa: ANN001
    # 等 k6 创建出 metrics.json
    for _ in range(100):
        if os.path.exists(json_path):
            break
        if proc.poll() is not None:
            return
        await asyncio.sleep(0.1)
    if not os.path.exists(json_path):
        return
    with open(json_path, "r", encoding="utf-8", errors="replace") as f:
        processed = 0
        while True:
            line = f.readline()
            if not line:
                if proc.poll() is not None:
                    break
                await asyncio.sleep(0.1)
                continue
            processed += 1
            # k6 高速产出 metrics 时 readline 持续有数据，本循环会变成不 await 的同步忙等，
            # 独占事件循环，把主循环的 cancel 检查饿死 → 停止杀不掉 k6、锁迟迟不释放。
            # 每处理一批就主动让出，保证停止/状态轮询能被调度。
            if processed % 64 == 0:
                await asyncio.sleep(0)
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if obj.get("type") != "Point":
                continue
            metric = obj.get("metric")
            if metric != "http_req_duration":
                continue
            data = obj.get("data") or {}
            ts = _parse_ts(data.get("time"), started_wall)
            elapsed = max(0.0, ts - started_wall)
            try:
                latency = max(0, int(round(float(data.get("value", 0)))))
            except (TypeError, ValueError):
                continue
            tags = data.get("tags") or {}
            st = tags.get("status")
            try:
                sc = int(st)
            except (TypeError, ValueError):
                sc = 0
            ok = 100 <= sc < 400
            await _record(state, elapsed, latency, sc, ok)


async def run_k6(state, script_text: str) -> None:  # noqa: ANN001
    tmpdir = tempfile.mkdtemp(prefix="k6run_")
    script_path = os.path.join(tmpdir, "script.js")
    json_path = os.path.join(tmpdir, "metrics.json")
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(script_text)
    state.started_wall = getattr(state, "started_wall", None) or time.time()
    started_wall = state.started_wall

    stderr_path = os.path.join(tmpdir, "stderr.log")
    proc = None
    stderr_file = None

    mode = k6_mode()
    if mode is None:
        raise RuntimeError(
            f"k6 不可用：未找到 k6 二进制，容器模式也未就绪（docker 未运行或缺少 {K6_IMAGE} 镜像）"
        )
    container: str | None = None
    if mode == "docker":
        # 脚本与 metrics 都用挂载目录，容器写 /k6run/*，宿主机从 tmpdir 读到同一份文件
        container = f"k6run-{state.id}"
        cmd = [
            "docker", "run", "--rm", "--name", container,
            "-v", f"{os.path.abspath(tmpdir)}:/k6run",
            "--add-host", "host.docker.internal:host-gateway",
            K6_IMAGE, "run", "--quiet", "--summary-mode=disabled",
            "--no-usage-report", "--out", "json=/k6run/metrics.json", "/k6run/script.js",
        ]
    else:
        # k6 v2 起移除了 --no-summary，改用 --summary-mode=disabled。
        cmd = [K6_BIN, "run", "--quiet", "--summary-mode=disabled", "--no-usage-report",
               "--out", f"json={json_path}", script_path]
    try:
        # Windows 下 uvicorn --reload 使用 SelectorEventLoop，asyncio.create_subprocess_exec
        # 会直接抛 NotImplementedError（无消息）；改用 Popen + 轮询，
        # stderr 落临时文件，进程结束后读取，不依赖事件循环的子进程能力。
        import subprocess

        stderr_file = open(stderr_path, "wb")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
            cwd=tmpdir,
        )
        state.proc = proc

        tail = asyncio.create_task(_tail_metrics(json_path, state, started_wall, proc))
        # 延迟导入避免与 perftest 模块循环依赖；停止信号可能来自其它副本，故同时查 Redis
        from app.routers.perftest import redis_is_cancelled, _publish_run_metrics

        cancel_checks = 0
        publish_tick = 0
        while proc.poll() is None:
            if state.cancel:
                redis_cancel = True
            else:
                # 每 ~1s 查一次 Redis 停止信号，避免高频压测时打满 Redis
                cancel_checks += 1
                redis_cancel = cancel_checks % 5 == 0 and redis_is_cancelled(state.id)
            # 每 ~1s 把实时指标快照同步到 Redis（best-effort，不影响压测），
            # 让查询请求落到其它副本时也能看到一致数据，避免多副本下画面闪烁。
            publish_tick += 1
            if publish_tick % 5 == 0:
                _publish_run_metrics(state)
            if state.cancel or redis_cancel:
                # 主动终止并 wait 回收：terminate 后要 poll/wait 才会更新 returncode，
                # 不回收会导致循环退不出来、锁迟迟不释放。
                _terminate(proc, container)
                try:
                    await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=8)
                except Exception:  # noqa: BLE001
                    pass
                break
            await asyncio.sleep(0.2)
        await tail
        stderr_text = ""
        try:
            if os.path.exists(stderr_path):
                with open(stderr_path, "r", encoding="utf-8", errors="replace") as f:
                    stderr_text = f.read()
        except OSError:
            stderr_text = ""
        if proc.returncode not in (0, None):
            msg = stderr_text.strip() or f"k6 退出码 {proc.returncode}"
            async with state.lock:
                if len(state.errors) < 20:
                    state.errors.append(f"k6 执行失败（code={proc.returncode}）：{msg[:500]}")
    finally:
        if proc is not None and proc.returncode is None:
            _terminate(proc, container)
            try:
                await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=8)
            except Exception:  # noqa: BLE001
                pass
        if stderr_file is not None:
            try:
                stderr_file.close()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)
