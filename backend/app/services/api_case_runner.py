"""接口自动化定时巡检执行器：跑全部未删用例，复刻前端的请求组装与断言语义，结果落库。"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.database import SyncSessionLocal
from app.models import ApiCaseRun, ApiInterface, ApiTestCase
from app.apitest.post_operations import case_post_operations, evaluate_post_operations
from app.apitest.pre_operations import execute_pre_operations
from app.apitest.target import normalize_local_target
from app.apitest.variables import request_variables, render_request_config
from app.apitest.request_view import request_view
from types import SimpleNamespace
from app.routers.apitest import ApiTestRequest, MultipartFile, _request_kwargs
from app.routers.url_lock import busy_holder
from app.services.case_gen_lock import cases_holder, release_cases, try_acquire_cases
from app.services.redis_locks import redis_client
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)

# 全局单例执行锁：防止「手动触发」与「定时触发」并发跑，把对方接口标成「正忙跳过」产生垃圾结果
_GLOBAL_RUN_KEY = "autotest:lock:apitest_cases_run"
_GLOBAL_RUN_TTL = 1800
# 每接口「执行用例」锁 TTL；心跳间隔取其 1/3，避免长任务中途锁过期
_IFACE_LOCK_TTL = 600
_HEARTBEAT_INTERVAL = 120
# 巡检等待「同一 URL 正在压测」释放的轮询间隔（秒）
_PERFTEST_WAIT_INTERVAL = 5.0
# 等待接口「用例锁」释放（生成/单条执行/增删等短暂占用）的轮询间隔（秒）
_CASES_WAIT_INTERVAL = 2.0


class CasesRunBusy(Exception):
    pass


def cases_run_active() -> bool:
    """整轮接口用例巡检（定时或手动触发）当前是否正在执行。"""
    return redis_client().get(_GLOBAL_RUN_KEY) is not None


def _wait_url_free(url: str) -> float:
    """同一 URL 正在压测时轮询等它释放，返回等待秒数（0=未等待）。

    压测锁 TTL=压测时长+120 且带心跳续期；即使压测进程崩溃，锁也会在 TTL 后
    自动过期，因此不会永久等待。等待期间整轮心跳线程仍会续期全局锁与接口锁。
    """
    waited = 0.0
    logged = False
    while busy_holder(url) == "perftest":
        if not logged:
            logger.info("url occupied by perftest, waiting: %s", url)
            logged = True
        time.sleep(_PERFTEST_WAIT_INTERVAL)
        waited += _PERFTEST_WAIT_INTERVAL
    if logged:
        logger.info("perftest released, waited %.0fs: %s", waited, url)
    return waited


def _acquire_cases_lock(iface_id: int, iface_name: str) -> tuple[str, float]:
    """等待并获取接口「执行用例」锁，返回 (token, 等待秒数)。

    锁可能被「生成用例 / 单条执行 / 增删用例 / 删接口」短暂占用：不再跳过该接口，
    而是轮询等待释放后照常执行，保证本轮巡检数据完整。锁带 TTL（持有方崩溃后
    自动过期），因此不会永久等待。
    """
    waited = 0.0
    logged = False
    while True:
        holder = cases_holder(iface_id)
        if holder is None:
            token = try_acquire_cases(iface_id, "执行用例", _IFACE_LOCK_TTL)
            if token:
                if logged:
                    logger.info("cases lock acquired after %.0fs: iface=%s", waited, iface_id)
                return token, waited
            holder = cases_holder(iface_id) or "操作"
        if not logged:
            logger.info("iface %s(%s) busy by %s, waiting", iface_id, iface_name, holder)
            logged = True
        time.sleep(_CASES_WAIT_INTERVAL)
        waited += _CASES_WAIT_INTERVAL


class _RunHeartbeat:
    """整轮执行期间，后台续期「全局单例锁」与「当前接口的用例锁」，防止 TTL 中途过期。"""

    def __init__(self, global_token: str) -> None:
        self._stop = threading.Event()
        self._global_token = global_token
        self._cur: list[tuple[int | None, str | None]] = [(None, None)]
        self._thread: threading.Thread | None = None

    def set_iface(self, iface_id: int | None, token: str | None = None) -> None:
        self._cur[0] = (iface_id, token)

    def start(self) -> None:
        from app.services.case_gen_lock import touch_cases
        from app.services.redis_locks import safe_touch

        rc = redis_client()

        def _run() -> None:
            while not self._stop.wait(_HEARTBEAT_INTERVAL):
                try:
                    safe_touch(rc, _GLOBAL_RUN_KEY, self._global_token, _GLOBAL_RUN_TTL)
                    iid, token = self._cur[0]
                    if iid is not None:
                        touch_cases(iid, _IFACE_LOCK_TTL, token)
                except Exception:  # noqa: BLE001
                    pass

        self._thread = threading.Thread(target=_run, name="apitest-run-heartbeat", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)


def _norm_pairs(p: Any) -> list[dict]:
    """config 里 params/headers/form 兼容 dict 或 [{key,value,enabled}]，统一成列表。"""
    if isinstance(p, dict):
        return [{"key": str(k), "value": v, "enabled": True} for k, v in p.items() if str(k).strip()]
    if isinstance(p, list):
        out: list[dict] = []
        for it in p:
            if isinstance(it, dict):
                out.append(
                    {
                        "key": str(it.get("key", "")),
                        "value": it.get("value", ""),
                        "enabled": bool(it.get("enabled", True)),
                    }
                )
        return out
    return []


def _enabled_pairs(pairs: list[dict]) -> list[tuple[str, str]]:
    return [(it["key"], it["value"]) for it in pairs if it.get("enabled", True) and str(it["key"]).strip()]


def _has_content_type(headers: list[dict]) -> bool:
    return any(it.get("enabled", True) and str(it.get("key", "")).strip().lower() == "content-type" for it in headers)


def _encode_form(pairs: list[dict]) -> str:
    return urlencode(_enabled_pairs(pairs), doseq=True)


def _encode_multipart(pairs: list[dict]) -> tuple[str, str]:
    boundary = f"----APITestSched{int(time.time() * 1000)}"
    parts: list[str] = []
    for k, v in _enabled_pairs(pairs):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n')
    body = "".join(parts) + f"--{boundary}--\r\n"
    return body, boundary


def _norm_form_fields(raw: Any) -> tuple[list[dict], list[MultipartFile]]:
    pairs: list[dict] = []
    files: list[MultipartFile] = []
    if not isinstance(raw, list):
        return pairs, files
    for field in raw:
        if not isinstance(field, dict) or not field.get("enabled", True):
            continue
        key = str(field.get("key", "")).strip()
        if not key:
            continue
        if field.get("type") == "file":
            stored_path = str(field.get("file_path") or "").strip()
            if not stored_path:
                raise ValueError(f"文件参数 {key} 尚未上传到系统")
            files.append(
                MultipartFile(
                    name=key,
                    filename=str(field.get("file_name") or "uploaded-file"),
                    content_type=str(field.get("file_content_type") or "application/octet-stream"),
                    stored_path=stored_path,
                )
            )
            continue
        values = field.get("values") if field.get("type") == "array" else None
        if isinstance(values, list):
            pairs.extend({"key": key, "value": str(value), "enabled": True} for value in values)
        else:
            pairs.append({"key": key, "value": str(field.get("value") or ""), "enabled": True})
    return pairs, files


def _build_payload(case: ApiTestCase) -> ApiTestRequest:
    """把用例 config 还原成与前端 /send 一致的 ApiTestRequest。"""
    cfg = case.config or {}
    method = str(cfg.get("method") or "GET").upper()
    url = normalize_local_target(str(cfg.get("url") or ""))
    headers = _norm_pairs(cfg.get("headers"))
    params = _norm_pairs(cfg.get("params"))
    form, files = _norm_form_fields(cfg.get("form"))
    body_mode = str(cfg.get("body_mode") or "none")
    body_text = cfg.get("body_text")

    body: str | None = None
    if body_mode == "form":
        body = _encode_form(form)
        if not _has_content_type(headers):
            headers.append({"key": "Content-Type", "value": "application/x-www-form-urlencoded", "enabled": True})
    elif body_mode == "multipart":
        if files:
            body = None
        else:
            body, boundary = _encode_multipart(form)
            # 去掉用户手填的 content-type，统一用带 boundary 的
            headers = [h for h in headers if str(h.get("key", "")).strip().lower() != "content-type"]
            headers.append({"key": "Content-Type", "value": f"multipart/form-data; boundary={boundary}", "enabled": True})
    elif body_mode != "none":
        body = body_text
        if body_mode == "json" and not _has_content_type(headers):
            headers.append({"key": "Content-Type", "value": "application/json", "enabled": True})

    return ApiTestRequest(
        method=method,
        url=url,
        headers=headers,
        params=params,
        body=body,
        body_mode=body_mode,
        timeout=float(cfg.get("timeout") or 30),
        verify_ssl=bool(cfg.get("verify_ssl", False)),
        multipart_fields=form if files else [],
        files=files,
    )


def _get_by_path(root: Any, path: str) -> tuple[bool, Any]:
    import re

    segs = [s for s in re.sub(r"\[(\w+)\]", r".\1", path).split(".") if s]
    cur: Any = root
    for seg in segs:
        if cur is None:
            return False, None
        if isinstance(cur, list):
            try:
                idx = int(seg)
            except ValueError:
                return False, None
            if idx < 0 or idx >= len(cur):
                return False, None
            cur = cur[idx]
        elif isinstance(cur, dict):
            if seg not in cur:
                return False, None
            cur = cur[seg]
        else:
            return False, None
    return True, cur


def _eval_check(check: dict, parsed: Any) -> tuple[bool, str]:
    found, value = _get_by_path(parsed, str(check.get("path", "")))
    expected = str(check.get("value", ""))
    op = check.get("op")
    if op == "exists":
        return (found, f"存在：{json.dumps(value, ensure_ascii=False)}" if found else "字段不存在")
    if not found:
        return False, "字段不存在"
    if op == "eq":
        return str(value) == expected, f"实际 {json.dumps(value, ensure_ascii=False)}"
    if op == "ne":
        return str(value) != expected, f"实际 {json.dumps(value, ensure_ascii=False)}"
    if op == "contains":
        return expected in str(value), f"实际 {json.dumps(value, ensure_ascii=False)}"
    if op in ("gt", "lt"):
        try:
            num = float(value)
            exp = float(expected)
        except (TypeError, ValueError):
            return False, f"无法比较 {json.dumps(value, ensure_ascii=False)}"
        return (num > exp if op == "gt" else num < exp), f"实际 {num}"
    return False, "未知操作符"


def _evaluate(assertions: dict, status_code: int | None, body_text: str) -> tuple[bool, list[dict]]:
    expected = str(assertions.get("expected_status") or "")
    is2xx = status_code is not None and 200 <= status_code < 300
    if expected == "success":
        status_pass = is2xx
    elif expected == "fail":
        status_pass = not is2xx
    elif expected.isdigit():
        status_pass = status_code == int(expected)
    else:
        status_pass = True

    parsed: Any = None
    try:
        parsed = json.loads(body_text) if body_text else None
    except Exception:  # noqa: BLE001
        parsed = None

    check_results: list[dict] = []
    all_pass = status_pass
    for check in assertions.get("checks") or []:
        ok, detail = _eval_check(check, parsed)
        all_pass = all_pass and ok
        check_results.append({"path": check.get("path", ""), "op": check.get("op", ""), "pass": ok, "detail": detail})
    return all_pass, check_results


def run_all_api_cases(
    schedule_id: int | None = None, interface_id: int | None = None
) -> dict:
    """执行未删用例，落库一条 ApiCaseRun，返回汇总统计。

    interface_id 有值时只跑该接口下的用例（接口用例页的一键运行）。
    """
    from app.services.redis_locks import safe_release

    rc = redis_client()
    token = f"run-{int(time.time() * 1000)}"
    if not rc.set(_GLOBAL_RUN_KEY, token, nx=True, ex=_GLOBAL_RUN_TTL):
        raise CasesRunBusy("已有接口用例巡检正在运行，请稍后再试")
    try:
        return _run_all_api_cases_inner(schedule_id, token, interface_id)
    finally:
        safe_release(rc, _GLOBAL_RUN_KEY, token)


def _run_all_api_cases_inner(
    schedule_id: int | None = None,
    global_token: str | None = None,
    interface_id: int | None = None,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    hb = _RunHeartbeat(global_token or "")
    hb.start()
    try:
        return _run_with_hb(schedule_id, hb, interface_id, progress)
    finally:
        hb.stop()


def _run_with_hb(
    schedule_id: int | None,
    hb: _RunHeartbeat,
    interface_id: int | None = None,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    def report(**values: Any) -> None:
        if progress is not None:
            try:
                progress(values)
            except Exception:
                logger.exception("failed to publish API case progress")

    # 阶段1：短会话加载用例 + 按接口分组（不贯穿长任务，避免连接 idle 被服务端断开）
    with SyncSessionLocal() as db:
        query = (
            select(ApiTestCase)
            .join(ApiInterface, ApiInterface.id == ApiTestCase.interface_id)
            .where(ApiTestCase.delete.is_(False), ApiInterface.delete.is_(False))
            .options(joinedload(ApiTestCase.interface))
        )
        if interface_id is not None:
            query = query.where(ApiTestCase.interface_id == interface_id)
        cases = list(
            db.execute(
                query.order_by(ApiTestCase.interface_id.asc(), ApiTestCase.id.asc())
            ).scalars()
        )
        # 按接口分组，逐接口加「执行用例」锁（与生成/增删互斥）；被占用时等待释放，不跳过
        groups: dict[int, list[ApiTestCase]] = {}
        names: dict[int, str] = {}
        for c in cases:
            groups.setdefault(c.interface_id, []).append(c)
            names[c.interface_id] = c.interface.name if c.interface else ""

    report(total=len(cases), completed=0, passed=0, failed=0, interface_name="")

    # 阶段2：跑 HTTP（全程无 DB 会话，结果只留内存）。
    # 关键：1581 条用例跑 ~115s，若本函数会话贯穿全程，事务长时间 idle-in-transaction
    # 会被 Postgres 断开，最后 db.commit()（含 ~540KB detail）抛
    # “server closed the connection unexpectedly”，异常上抛导致 run_scheduled_task 的
    # 钉钉通知永远轮不到。
    detail: list[dict] = []
    total = passed = failed = 0
    case_status: dict[int, str] = {}
    for iface_id, group in groups.items():
        report(interface_name=names.get(iface_id, ""))
        case_token, _waited = _acquire_cases_lock(iface_id, names.get(iface_id, ""))
        hb.set_iface(iface_id, case_token)
        try:
            with httpx.Client(verify=False, timeout=60.0, follow_redirects=False) as client:
                for c in group:
                    total += 1
                    rec = {
                        "case_id": c.id,
                        "name": c.name,
                        "interface_id": iface_id,
                        "interface_name": names.get(iface_id, ""),
                        "url": None,
                        "status_code": None,
                        "elapsed": None,
                        "error": None,
                        "checks": [],
                    }
                    try:
                        payload = _build_payload(c)
                        rec["url"] = payload.url
                        # 等待压测结束：该 URL 正在压测时暂停本条，等压测释放后再发送，避免污染压测指标
                        _wait_url_free(payload.url)
                        method, kwargs = _request_kwargs(payload)
                        prerequisites = execute_pre_operations((c.config or {}).get("pre_operations", []))
                        rec.update(prerequisites)
                        rec["checks"] = [{"path": "前置 · " + (item.get("name") or ("等待时间" if item["type"] == "wait" else "数据库操作")),
                                          "pass": item["passed"], "detail": item["detail"]}
                                         for item in prerequisites["pre_operation_results"] if item["passed"] is not None]
                        if prerequisites["pre_operations_passed"] is False:
                            raise ValueError("前置操作失败，未发送请求")
                        context = request_variables()
                        payload = _build_payload(SimpleNamespace(config=render_request_config(c.config or {}, context, dynamic_only=True)))
                        method, kwargs = _request_kwargs(payload)
                        rec["url"] = payload.url
                        rec["request"] = request_view(payload)
                        t0 = time.perf_counter()
                        resp = client.request(method, payload.url, **kwargs)
                        rec["elapsed"] = round((time.perf_counter() - t0) * 1000, 1)
                        rec["status_code"] = resp.status_code
                        evaluated = evaluate_post_operations(
                            case_post_operations(c.config or {}, c.assertions or {}),
                            resp.status_code, resp.text, dict(getattr(resp, "headers", {})), initial_variables=context,
                        )
                        rec.update(evaluated)
                        ok = evaluated["post_operations_passed"] is not False
                        definitions = {item["id"]: item for item in case_post_operations(c.config or {}, c.assertions or {})}
                        for item in evaluated["post_operation_results"]:
                            if item["passed"] is None:
                                continue
                            definition = definitions[item["id"]]
                            rec["checks"].append({
                                "path": definition.get("name") if item["type"] == "extract" else definition.get("operation_name") if item["type"] == "database" else definition.get("path") or "HTTP 状态码",
                                "pass": item["passed"], "detail": item["detail"],
                            })
                        rec["passed"] = ok
                    except Exception as exc:  # noqa: BLE001
                        rec["error"] = str(exc)[:300]
                        rec["passed"] = False
                    if rec["passed"]:
                        passed += 1
                    else:
                        failed += 1
                    case_status[c.id] = "passed" if rec["passed"] else "failed"
                    detail.append(rec)
                    report(completed=total, passed=passed, failed=failed)
        finally:
            release_cases(iface_id, case_token)

    # 阶段3：短会话落库（写 verification_status + 插入 ApiCaseRun），与长任务隔离
    with SyncSessionLocal() as db:
        from sqlalchemy import update as _sa_update

        for cid, st in case_status.items():
            db.execute(
                _sa_update(ApiTestCase)
                .where(ApiTestCase.id == cid)
                .values(verification_status=st)
            )
        run = ApiCaseRun(
            schedule_id=schedule_id,
            ran_at=shanghai_now(),
            total=total,
            passed=passed,
            failed=failed,
            detail=detail,
        )
        db.add(run)
        db.commit()
        db.refresh(run)
        return {"id": run.id, "total": total, "passed": passed, "failed": failed}
