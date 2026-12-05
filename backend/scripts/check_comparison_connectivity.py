"""Read-only API/DTF connectivity probes; safe to run inside Docker or a Pod."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.comparison_environment import sources
from app.services.private_http import connect_host, host_scope, https_request


def probe(spec):
    source, kind = spec
    url = source["data_url"] if kind == "catalog" else source["dtf_url"]
    if kind == "catalog":
        url += "?pageNumber=1&pageSize=1&currentApp=shanshe2"
        body = {"conditions": [{"includeAllChildren": False, "pid": source["pid"], "types": ["file"]}]}
    else:
        body = {"filter": {"taskCategory": "PROCESS", "engineeringId": "0"}, "page": {"pageNumber": 1, "pageSize": 1}}
    headers = {"Content-Type": "application/json", "Accept-Encoding": "identity", "Connection": "close"}
    if kind == "catalog":
        headers["X-Access-Token"] = source["token"]
    result = {"environment": source["label"], "service": kind, "url": url}
    try:
        from urllib.parse import urlsplit
        with host_scope(source["hosts"]):
            result["connect_host"] = connect_host(urlsplit(url).hostname)
            status, _, raw, _ = https_request(url, method="POST", data=json.dumps(body).encode(), headers=headers, timeout=5)
        result["http_status"] = status
        payload = json.loads(raw)
        result["business_code"] = payload.get("code")
        result["reachable"] = status == 200 and (payload.get("success") is True if kind == "catalog" else isinstance(payload.get("data", {}).get("records"), list))
    except Exception as exc:
        result["reachable"] = False
        result["error"] = type(exc).__name__ + ": " + str(exc)[:250]
    return result


if __name__ == "__main__":
    targets = [sources("production")[0]] + [sources(environment)[1] for environment in ("pre89", "pre223", "production")]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for result in pool.map(probe, [(source, kind) for source in targets for kind in ("catalog", "dtf")]):
            print(json.dumps(result, ensure_ascii=False), flush=True)
