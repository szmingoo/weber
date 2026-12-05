"""把一次压测请求渲染成 k6 可执行的 JS 脚本。"""
from __future__ import annotations

import json
from urllib.parse import urlencode

from app.apitest.target import normalize_local_target


def _build_url(req, params) -> str:  # noqa: ANN001
    url = normalize_local_target(req.url.strip())
    if not params:
        return url
    qs = urlencode(params)
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}{qs}"


def _build_scenario(req) -> dict:  # noqa: ANN001
    if req.mode == "staircase":
        stages: list[dict] = []
        vus = max(1, req.start_concurrency)
        for _ in range(max(1, req.total_steps)):
            stages.append({"duration": "1s", "target": vus})
            stages.append({"duration": f"{int(req.step_seconds)}s", "target": vus})
            vus += max(1, req.step_increment)
        return {"executor": "ramping-vus", "startVUs": 0, "stages": stages, "gracefulRampDown": "0s"}
    return {
        "executor": "constant-vus",
        "vus": max(1, req.concurrency),
        "duration": f"{int(req.duration_seconds)}s",
    }


def generate_k6_script(req) -> str:  # noqa: ANN001
    from app.routers.perftest import _clean_pairs  # 延迟导入，避免循环

    method = (req.method or "GET").upper().strip() or "GET"
    url = _build_url(req, _clean_pairs(req.params))
    headers = {k: v for k, v in _clean_pairs(req.headers)}
    has_body = req.body is not None and method not in ("GET", "HEAD")
    body = req.body if has_body else None

    options = {
        "discardResponseBodies": True,
        "insecureSkipTLSVerify": not req.verify_ssl,
        "noConnectionReuse": False,
        "scenarios": {"load": _build_scenario(req)},
    }

    return f"""import http from 'k6/http';

export const options = {json.dumps(options, ensure_ascii=False)};

const URL = {json.dumps(url, ensure_ascii=False)};
const METHOD = {json.dumps(method)};
const HEADERS = {json.dumps(headers, ensure_ascii=False)};
const BODY = {json.dumps(body) if body is not None else "null"};

export default function () {{
  const params = {{ headers: HEADERS, timeout: '{int(req.timeout)}s' }};
  http.request(METHOD, URL, BODY === null ? null : BODY, params);
}}
"""

