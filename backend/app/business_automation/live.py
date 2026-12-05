"""Headless Playwright session the user drives from the record window."""
from __future__ import annotations

import base64
import json
import time
import uuid

from app.business_automation.steps import _script, _action_name
from app.business_automation.scroll import scroll_page
from app.database import SyncSessionLocal
from app.models import BusinessAutomationCase
from app.services.redis_locks import redis_client
from app.services.schedule_timing import shanghai_now

VIEW_W, VIEW_H = 1440, 900
INSPECT = """([x, y]) => {
  const el = document.elementFromPoint(x, y);
  if (!el) return {};
  const clickable = el.closest('a,button,[role="button"],.ant-btn,.el-button,label') || el;
  const text = ((clickable.innerText || clickable.getAttribute('aria-label') || '') + '').replace(/\\s+/g, ' ').trim().slice(0, 40);
  const input = el.closest('input,textarea,[contenteditable="true"]');
  const row = clickable.closest('tr, [role="row"], .ant-table-row, .el-table__row');
  const cell = row && row.querySelector('td, [role="cell"], .ant-table-cell, .el-table__cell');
  const within = cell ? (cell.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 40) : '';
  const field = input ? (input.getAttribute('placeholder') || input.getAttribute('aria-label') || input.getAttribute('name') || '输入框') : '';
  return { text, field, within, isInput: Boolean(input) };
}"""


def _keys(case_id: int) -> dict[str, str]:
    root = f"autotest:ba:live:{case_id}"
    return {"cmd": f"{root}:cmd", "state": f"{root}:state", "shot": f"{root}:shot", "sid": f"{root}:sid"}


def _command_key(keys: dict[str, str], session: str) -> str:
    return f"{keys['cmd']}:{session}" if session else keys["cmd"]


def _alive(case_id: int, session: str) -> bool:
    if not session:
        return True
    return redis_client().get(_keys(case_id)["sid"]) == session


def begin_live(case_id: int) -> str:
    keys = _keys(case_id)
    sid = uuid.uuid4().hex
    redis = redis_client()
    redis.pipeline().delete(keys["cmd"], keys["state"], keys["shot"]).set(keys["sid"], sid, ex=1800).execute()
    return sid


def abort_live(case_id: int) -> None:
    keys = _keys(case_id)
    redis = redis_client()
    command_key = _command_key(keys, redis.get(keys["sid"]) or "")
    with redis.pipeline() as batch:
        batch.delete(keys["sid"], keys["state"], keys["shot"])
        batch.rpush(command_key, json.dumps({"op": "cancel"}))
        batch.expire(command_key, 60)
        batch.execute()


def _clear_session(case_id: int, session: str) -> None:
    keys = _keys(case_id)
    redis_client().eval(
        """local active = redis.call('GET', KEYS[1]) or ''
           if active == ARGV[1] then return redis.call('DEL', unpack(KEYS)) end
           return redis.call('DEL', KEYS[2])""",
        4, keys["sid"], _command_key(keys, session), keys["state"], keys["shot"], session,
    )


def push_command(case_id: int, command: dict) -> None:
    keys = _keys(case_id)
    redis = redis_client()
    command_key = _command_key(keys, redis.get(keys["sid"]) or "")
    redis.pipeline().rpush(command_key, json.dumps(command, ensure_ascii=False)).expire(command_key, 1800).execute()


def live_state(case_id: int) -> dict:
    raw = redis_client().get(_keys(case_id)["state"])
    return json.loads(raw) if raw else {}


def live_shot(case_id: int) -> bytes:
    raw = redis_client().get(_keys(case_id)["shot"])
    return base64.b64decode(raw) if raw else b""


def stop_live(case_id: int, cancel: bool = False) -> None:
    push_command(case_id, {"op": "cancel" if cancel else "stop"})


def _publish(case_id: int, page, actions: list[dict], extra: dict | None = None) -> None:
    keys = _keys(case_id)
    shot = page.screenshot(type="jpeg", quality=55, full_page=False)
    redis = redis_client()
    redis.set(keys["shot"], base64.b64encode(shot).decode("ascii"), ex=1800)
    state = {"url": page.url, "actions": actions, "ready": True, **(extra or {})}
    redis.set(keys["state"], json.dumps(state, ensure_ascii=False), ex=1800)


def _append(actions: list[dict], item: dict) -> None:
    previous = actions[-1]["action"] if actions else None
    nxt = item["action"]
    if previous and previous.get("kind") == nxt.get("kind") == "scroll":
        if all(previous.get(axis) == nxt.get(axis) for axis in ("x", "y")) and all(
            previous.get(axis, 0) * nxt.get(axis, 0) >= 0 and abs(previous.get(axis, 0) + nxt.get(axis, 0)) <= 10000
            for axis in ("delta_x", "delta_y")
        ):
            for axis in ("delta_x", "delta_y"):
                previous[axis] = previous.get(axis, 0) + nxt.get(axis, 0)
            actions[-1]["name"] = _action_name(previous)
            return
    if previous == nxt:
        return
    if previous and previous.get("kind") == "fill" and nxt.get("kind") == "fill" and previous.get("field") == nxt.get("field"):
        actions[-1] = item
        return
    actions.append(item)


def _click_action(info: dict) -> dict:
    text = (info.get("text") or "").strip()
    within = (info.get("within") or "").strip()
    action = {"kind": "click", "text": text or "页面"}
    if within and within != text:
        action["within"] = within.split(" ")[0]
    name = f"点击 {action.get('within') + ' · ' if action.get('within') else ''}{action['text']}"
    return {"name": name[:80], "detail": "-", "action": action}


def _heartbeat(case_id: int) -> None:
    with SyncSessionLocal() as db:
        row = db.get(BusinessAutomationCase, case_id)
        if row is None or row.record_status != "recording":
            return
        row.heartbeat_at = shanghai_now()
        db.commit()


def _fail(case_id: int, error: str, session: str) -> None:
    with SyncSessionLocal() as db:
        row = db.get(BusinessAutomationCase, case_id, with_for_update=True)
        if row is None or row.record_status != "recording" or not _alive(case_id, session):
            return
        now = shanghai_now()
        row.record_status = "failed"
        row.record_error = error[:500]
        row.updated_at = now
        row.heartbeat_at = now
        db.commit()


def _goto(page, href: str) -> str | None:
    try:
        page.goto(href, wait_until="domcontentloaded", timeout=30000)
        return None
    except Exception as exc:
        return str(exc)


def run_live(case_id: int, url: str, cookies: list | None = None, session: str = "") -> None:
    try:
        _run_live(case_id, url, cookies, session)
    except Exception as exc:
        _fail(case_id, str(exc), session)
    finally:
        _clear_session(case_id, session)


def _run_live(case_id: int, url: str, cookies: list | None, session: str) -> None:
    keys = _keys(case_id)
    redis = redis_client()
    command_key = _command_key(keys, session)
    if not _alive(case_id, session):
        return
    actions: list[dict] = []
    focused = ""
    save = True
    redis.set(keys["state"], json.dumps({"url": url, "actions": [], "ready": False, "running": True}, ensure_ascii=False), ex=1800)
    from app.business_automation.runner import _apply_cookies, _browser_args
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=_browser_args())
        context = browser.new_context(viewport={"width": VIEW_W, "height": VIEW_H})
        _apply_cookies(context, cookies or [])
        page = context.new_page()
        try:
            target = url.strip() or "about:blank"
            error = _goto(page, target)
            if not error:
                _append(actions, {"name": f"打开 {page.url}", "detail": "-", "action": {"kind": "goto", "url": page.url}})
            _publish(case_id, page, actions, extra={"running": True, "error": error or ""})
            beat = time.monotonic()
            while True:
                if not _alive(case_id, session):
                    save = False
                    break
                if time.monotonic() - beat > 20:
                    _heartbeat(case_id)
                    beat = time.monotonic()
                item = redis.blpop(command_key, timeout=1)
                if item:
                    if not _alive(case_id, session):
                        save = False
                        break
                    command = json.loads(item[1])
                    op = command.get("op")
                    if op in {"stop", "cancel"}:
                        save = op == "stop"
                        break
                    pages_before = list(page.context.pages)
                    error = ""
                    if op == "goto":
                        href = str(command.get("url") or "").strip()
                        if href:
                            error = _goto(page, href) or ""
                            if not error:
                                _append(actions, {"name": f"打开 {page.url}", "detail": "-", "action": {"kind": "goto", "url": page.url}})
                    elif op == "click":
                        x = max(0, min(VIEW_W - 1, int(command.get("x") or 0)))
                        y = max(0, min(VIEW_H - 1, int(command.get("y") or 0)))
                        info = page.evaluate(INSPECT, [x, y]) or {}
                        old_url = page.url
                        page.mouse.click(x, y)
                        page.wait_for_timeout(250)
                        try:
                            if page.url != old_url:
                                page.wait_for_load_state("domcontentloaded", timeout=8000)
                        except Exception:
                            pass
                        extra = [p for p in page.context.pages if p not in pages_before]
                        if extra:
                            page = extra[-1]
                            page.wait_for_load_state("domcontentloaded", timeout=15000)
                            _append(actions, _click_action(info))
                            _append(actions, {"name": "切换到新标签页", "detail": "-", "action": {"kind": "switch_tab"}})
                            focused = ""
                        elif info.get("isInput") and info.get("field"):
                            focused = str(info["field"])
                        else:
                            focused = ""
                            _append(actions, _click_action(info))
                    elif op == "wheel":
                        action = {"kind": "scroll", "x": max(0, min(VIEW_W - 1, int(command.get("x") or 0))),
                                  "y": max(0, min(VIEW_H - 1, int(command.get("y") or 0))),
                                  "delta_x": float(command.get("delta_x") or 0), "delta_y": float(command.get("delta_y") or 0)}
                        if action["delta_x"] or action["delta_y"]:
                            scroll_page(page, action)
                            _append(actions, {"name": _action_name(action), "detail": "-", "action": action})
                    elif op == "press":
                        key = str(command.get("key") or "")
                        if key:
                            page.keyboard.press(key)
                            if key not in {"Shift", "Control", "Alt", "Meta", "Backspace"}:
                                _append(actions, {"name": f"按下 {key}", "detail": "-", "action": {"kind": "press", "key": key}})
                    elif op == "type":
                        text = str(command.get("text") or "")
                        if text:
                            page.keyboard.type(text, delay=10)
                            if focused:
                                previous = actions[-1]["action"] if actions else {}
                                value = str(previous.get("value") or "") + text if previous.get("kind") == "fill" and previous.get("field") == focused else text
                                _append(actions, {"name": f"填写 {focused}", "detail": "-", "action": {"kind": "fill", "field": focused, "value": value[:80]}})
                    if _alive(case_id, session):
                        _publish(case_id, page, actions, extra={"running": True, "error": error})
                    continue
                if _alive(case_id, session):
                    _publish(case_id, page, actions, extra={"running": True, "error": error or ""})
        finally:
            context.close()
            browser.close()
    _finish(case_id, actions, save, session)


def _finish(case_id: int, actions: list[dict], save: bool, session: str) -> None:
    with SyncSessionLocal() as db:
        row = db.get(BusinessAutomationCase, case_id, with_for_update=True)
        if row is None or row.record_status != "recording" or not _alive(case_id, session):
            return
        if row.is_draft and not save:
            db.delete(row)
            db.commit()
            return
        now = shanghai_now()
        if save and actions:
            row.actions = actions
            row.script = _script(actions)
            row.is_draft = False
            row.record_status = "recorded"
            row.record_error = None
        elif save:
            row.record_status = "failed"
            row.record_error = "没有录制到可回放的操作，请重新录制"
        else:
            row.record_status = "recorded" if row.script else "idle"
            row.record_error = None
        row.updated_at = now
        row.heartbeat_at = now
        db.commit()
