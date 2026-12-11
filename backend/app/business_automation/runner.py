"""Replay a recorded step script in headless Chromium and publish each step."""
from __future__ import annotations

from contextlib import nullcontext
import os
import socket
from urllib.parse import urlsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from app.business_automation.weak_network import shape_network
from app.business_automation.steps import SHOT_DIR
from app.business_automation.scroll import scroll_page
from app.config import settings
from app.database import SyncSessionLocal
from app.models import BusinessAutomationRun
from app.services.schedule_timing import shanghai_now


def execute_run(run_id: int, cookies: list | None = None) -> None:
    with SyncSessionLocal() as db:
        row = db.get(BusinessAutomationRun, run_id, with_for_update=True)
        if row is None or row.status not in {"queued", "running"}:
            return
        profile = row.network_profile
        if profile and row.status != "queued":
            return
        steps = [dict(item) for item in row.steps]
        now = shanghai_now()
        row.status = "running"
        row.started_at = row.started_at or now
        row.heartbeat_at = now
        row.steps = steps
        db.commit()

    failed = False
    error = ""
    try:
        with (shape_network(profile) if profile else nullcontext()), sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=_browser_args())
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            _apply_cookies(context, cookies or [])
            page = context.new_page()
            try:
                for offset, step in enumerate(steps):
                    if failed:
                        step["status"] = "failed"
                        step["detail"] = "未执行"
                        continue
                    step["status"] = "running"
                    step["detail"] = "执行中"
                    _save(run_id, steps)
                    try:
                        nxt = steps[offset + 1]["action"] if offset + 1 < len(steps) else {}
                        page, detail = _perform(page, step["action"], expect_popup=nxt.get("kind") == "switch_tab")
                    except Exception as exc:
                        failed = True
                        error = _message(exc)
                        step["status"] = "failed"
                        step["detail"] = error
                    else:
                        step["status"] = "passed"
                        step["detail"] = detail
                    if failed or offset == len(steps) - 1:
                        _capture(page, run_id)
                        _save(run_id, steps, screenshot=True)
                    else:
                        _save(run_id, steps)
            finally:
                context.close()
                browser.close()
    except Exception as exc:
        failed = True
        error = error or _message(exc)
        for step in steps:
            previous = step["status"]
            if previous in {"pending", "running"}:
                step["status"] = "failed"
                step["detail"] = error if previous == "running" else "未执行"
    _finish(run_id, steps, failed, error)


def _perform(page, action: dict, *, expect_popup: bool = False):
    kind = action["kind"]
    timeout = int(action.get("timeout") or 15) * 1000
    if kind == "goto":
        url = _reachable(action["url"])
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        return page, f"url={url}"
    if kind == "fill":
        _fill(page, action["field"], action["value"])
        return page, f"{action['field']}={action['value']}"
    if kind == "press":
        page.keyboard.press(action["key"])
        return page, f"key={action['key']}"
    if kind == "scroll":
        scroll_page(page, action)
        return page, f"scroll=({action.get('delta_x', 0)}, {action.get('delta_y', 0)})"
    if kind == "wait":
        page.get_by_text(action["text"], exact=False).first.wait_for(state="visible", timeout=timeout)
        return page, f"text={action['text']}"
    if kind == "switch_tab":
        return _switch_tab(page)
    before = list(page.context.pages)
    if expect_popup:
        with page.expect_popup(timeout=timeout) as popup:
            _click(page, action.get("text") or "", double=kind == "dblclick", within=action.get("within") or "", timeout=timeout)
        popup.value.wait_for_load_state("domcontentloaded", timeout=15000)
    else:
        _click(page, action.get("text") or "", double=kind == "dblclick", within=action.get("within") or "", timeout=timeout)
    page = _follow_new_page(page, before)
    detail = f"text={action.get('text') or ''}"
    if action.get("within"):
        detail = f"{action['within']} · {detail}"
    return page, detail


def _ready(page) -> None:
    page.wait_for_load_state("domcontentloaded", timeout=15000)
    try:
        page.locator(".ant-table, table, .ant-table-row").first.wait_for(state="visible", timeout=8000)
    except Exception:
        page.wait_for_timeout(500)


def _follow_new_page(page, before):
    for _ in range(30):
        extra = [item for item in page.context.pages if item not in before]
        if extra:
            target = extra[-1]
            _ready(target)
            return target
        page.wait_for_timeout(100)
    return page


def _switch_tab(page):
    target = page.context.pages[-1]
    _ready(target)
    return target, f"url={target.url}"


def _scope(page, within: str):
    if not within:
        return page
    return page.locator("tr.ant-table-row, tr, [role='row']").filter(has_text=within).last


def _within_candidates(within: str) -> list[str]:
    if not within:
        return [""]
    values = [within]
    token = within.split(" ")[0]
    if token and token not in values:
        values.append(token)
    values.append("")
    return values


def _click(page, text: str, *, double: bool, within: str = "", timeout: int = 15000) -> None:
    labels = [text, "登 录"] if text.replace(" ", "") == "登录" else [text]
    last: Exception | None = None
    attempt = min(5000, timeout)
    for scope_text in _within_candidates(within):
        scope = _scope(page, scope_text)
        for label in labels:
            locators = (
                scope.get_by_role("button", name=label, exact=True),
                scope.get_by_text(label, exact=True),
                scope.get_by_role("button", name=label),
                scope.get_by_text(label, exact=False),
            )
            for locator in locators:
                try:
                    target = locator.filter(visible=True).first
                    if double:
                        target.dblclick(timeout=attempt)
                    else:
                        target.click(timeout=attempt)
                    return
                except Exception as exc:
                    last = exc
    if last is not None:
        raise last


def _fill(page, field: str, value: str) -> None:
    names = {
        "账号": ["账号", "手机号 / 账号", "手机号", "用户名", "请输入手机号或账号"],
        "密码": ["密码", "请输入密码"],
    }.get(field, [field])
    last: Exception | None = None
    for name in names:
        for locator in (page.get_by_label(name), page.get_by_placeholder(name), page.get_by_role("textbox", name=name)):
            try:
                locator.first.fill(value, timeout=8000)
                return
            except Exception as exc:
                last = exc
    if last is not None:
        raise last


def _browser_args() -> list[str]:
    if not os.path.exists("/.dockerenv"):
        return []
    target = _host_gateway_ip()
    if not target:
        return []
    return [f"--host-resolver-rules=MAP 127.0.0.1 {target},MAP localhost {target}"]


def _host_gateway_ip() -> str:
    # Loopback always means the user's host, irrespective of the target port.
    # Mapping it to the frontend container breaks every other local platform.
    try:
        return socket.getaddrinfo(settings.browser_localhost_host, None, socket.AF_INET)[0][4][0]
    except OSError:
        return ""


def _apply_cookies(context, cookies: list) -> None:
    if not cookies:
        return
    origins = []
    for raw in (settings.public_base_url, "http://127.0.0.1:5173", "http://localhost:5173"):
        parts = urlsplit(raw)
        if parts.scheme and parts.netloc:
            origins.append(f"{parts.scheme}://{parts.netloc}")
    payload = []
    seen: set[tuple[str, str]] = set()
    for origin in origins:
        for item in cookies:
            name, value = item.get("name"), item.get("value")
            if not name or value is None:
                continue
            key = (origin, name)
            if key in seen:
                continue
            seen.add(key)
            payload.append({"name": str(name), "value": str(value), "url": origin})
    if payload:
        context.add_cookies(payload)


def _reachable(url: str) -> str:
    return url


def _capture(page, run_id: int) -> None:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOT_DIR / f"{run_id}.png"), full_page=True)


def _save(run_id: int, steps: list[dict], screenshot: bool = False) -> None:
    with SyncSessionLocal() as db:
        row = db.get(BusinessAutomationRun, run_id)
        if row is None:
            return
        row.steps = [dict(item) for item in steps]
        row.heartbeat_at = shanghai_now()
        if screenshot:
            row.screenshot_version += 1
        db.commit()


def _finish(run_id: int, steps: list[dict], failed: bool, error: str) -> None:
    with SyncSessionLocal() as db:
        row = db.get(BusinessAutomationRun, run_id)
        if row is None:
            return
        row.steps = [dict(item) for item in steps]
        row.status = "failed" if failed else "completed"
        row.error = error or None
        row.finished_at = shanghai_now()
        row.heartbeat_at = row.finished_at
        db.commit()


def _message(exc: Exception) -> str:
    if isinstance(exc, PlaywrightTimeoutError):
        return "操作超时"
    text = " ".join(str(exc).split())
    return text[:180] or "步骤执行失败"
