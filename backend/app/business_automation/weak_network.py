"""Traffic control for the dedicated weak-network worker namespace."""
import os
import subprocess
from contextlib import ExitStack, contextmanager

PROFILES = {
    "slow-4g": {"label": "慢速 4G", "delay_ms": 100, "upload_kbit": 750, "download_kbit": 1600, "loss_pct": 0},
    "3g": {"label": "3G", "delay_ms": 300, "upload_kbit": 256, "download_kbit": 750, "loss_pct": 0},
    "lossy": {"label": "高延迟丢包", "delay_ms": 450, "upload_kbit": 256, "download_kbit": 512, "loss_pct": 3},
}


def _tc(*args):
    result = subprocess.run(["tc", *args], capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise RuntimeError(f"弱网流量控制失败：{result.stderr.strip()}")


@contextmanager
def shape_network(profile_key):
    interface = os.environ.get("WEAK_NETWORK_INTERFACE")
    if not interface or interface == "lo":
        raise RuntimeError("弱网执行器未配置专用网络接口")
    profile = PROFILES[profile_key]
    root = ("dev", interface, "root", "handle", "91:")
    ingress = ("dev", interface, "handle", "ffff:", "ingress")
    with ExitStack() as cleanup:
        _tc(
            "qdisc", "add", *root, "netem",
            "delay", f"{profile['delay_ms']}ms",
            "rate", f"{profile['upload_kbit']}kbit",
            "loss", f"{profile['loss_pct']}%",
        )
        cleanup.callback(_tc, "qdisc", "del", *root)
        _tc("qdisc", "add", *ingress)
        cleanup.callback(_tc, "qdisc", "del", *ingress)
        _tc(
            "filter", "add", "dev", interface, "parent", "ffff:", "protocol", "all",
            "matchall", "action", "police", "rate", f"{profile['download_kbit']}kbit",
            "burst", "16k", "conform-exceed", "drop/ok",
        )
        yield
