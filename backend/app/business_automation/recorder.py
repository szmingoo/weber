"""Open a headed Chromium window and record Playwright actions as the user operates it."""
from __future__ import annotations

import json
import threading
import time

from playwright.sync_api import Page, sync_playwright

from app.business_automation.runner import _message, _reachable
from app.business_automation.steps import _script
from app.database import SyncSessionLocal
from app.models import BusinessAutomationCase
from app.services.schedule_timing import shanghai_now

_SESSIONS: dict[int, dict] = {}
_LOCK = threading.Lock()
HOOK = r"""
(() => {
  if (window.__autotestRecord) return;
  window.__autotestRecord = true;
  const send = (kind, payload) => {
    window.__recordAction && window.__recordAction(JSON.stringify(Object.assign({ kind }, payload)));
  };
  const labelOf = (el) => (el && el.getAttribute && (el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.getAttribute("name") || "").trim()) || "";
  const textOf = (el) => {
    if (!el) return "";
    return String(el.innerText || el.textContent || el.value || "").replace(/\s+/g, " ").trim().slice(0, 40);
  };
  const rowText = (el) => {
    const row = el && el.closest && el.closest("tr, [role='row'], .ant-table-row");
    return row ? textOf(row) : "";
  };
  document.addEventListener("click", (event) => {
    const el = event.target && event.target.closest ? event.target.closest("a,button,[role='button'],.ant-btn,label") : event.target;
    const text = textOf(el) || textOf(event.target);
    if (!text) return;
    send("click", { text, within: rowText(el || event.target) });
  }, true);
  document.addEventListener("dblclick", (event) => {
    const text = textOf(event.target);
    if (text) send("dblclick", { text });
  }, true);
  document.addEventListener("change", (event) => {
    const el = event.target;
    if (!el || !("value" in el)) return;
    send("fill", { field: labelOf(el) || textOf(el.labels && el.labels[0]) || "输入框", value: String(el.value || "") });
  }, true);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === "Tab" || event.key === "Escape") send("press", { key: event.key });
  }, true);
})();
"""


def start_session(case_id: int, steps_text: str) -> None:
    stop(case_id)
    ready = threading.Event()
    error: dict[str, str] = {}

    def run() -> None:
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=False, args=["--start-maximized"])
                context = browser.new_context(no_viewport=True)
                page = context.new_page()
                session = {"browser": browser, "page": page, "actions": [], "stop": False}
                with _LOCK:
                    _SESSIONS[case_id] = session
                _bind(page, case_id)
                start_url = _start_url(steps_text)
                if start_url:
                    page.goto(_reachable(start_url), wait_until="domcontentloaded")
                    _append(case_id, {"kind": "goto", "url": start_url})
                ready.set()
                while not session["stop"]:
                    try:
                        if page.is_closed():
                            break
                    except Exception:
                        break
                    page.wait_for_timeout(400)
                    _touch(case_id)
                actions = list(session["actions"])
                script = _script([{"action": item["action"]} for item in actions]) if actions else ""
                try:
                    browser.close()
                except Exception:
                    pass
                _finish_record(case_id, actions, script, "recorded" if actions else "idle", "" if actions else "没有录到操作")
        except Exception as exc:
            error["message"] = _message(exc)
            ready.set()
            _finish_record(case_id, [], "", "failed", error["message"])
        finally:
            with _LOCK:
                _SESSIONS.pop(case_id, None)

    threading.Thread(target=run, name=f"record-{case_id}", daemon=True).start()
    if not ready.wait(20):
        stop(case_id)
        raise RuntimeError("录制窗口没有打开")
    with _LOCK:
        if case_id not in _SESSIONS:
            raise RuntimeError(error.get("message") or "录制窗口没有打开")


def snapshot(case_id: int) -> dict:
    with _LOCK:
        session = _SESSIONS.get(case_id)
        if session is None:
            return {"live": False, "script": ""}
        actions = list(session["actions"])
        return {"live": True, "script": _script([{"action": item["action"]} for item in actions]) if actions else ""}


def stop(case_id: int) -> None:
    with _LOCK:
        session = _SESSIONS.get(case_id)
        if session is None:
            return
        session["stop"] = True
    deadline = time.time() + 8
    while time.time() < deadline:
        with _LOCK:
            if case_id not in _SESSIONS:
                return
        time.sleep(0.2)


def _bind(page: Page, case_id: int) -> None:
    def on_action(source, payload: str) -> None:
        try:
            _append(case_id, json.loads(payload))
        except json.JSONDecodeError:
            return

    page.expose_binding("__recordAction", on_action)
    page.add_init_script(HOOK)
    page.on("framenavigated", lambda frame: _navigated(case_id, frame.url) if frame == page.main_frame else None)
    try:
        page.evaluate(HOOK)
    except Exception:
        pass


def _navigated(case_id: int, url: str) -> None:
    if url.startswith(("http://", "https://")):
        _append(case_id, {"kind": "goto", "url": url})


def _append(case_id: int, action: dict) -> None:
    kind = action.get("kind")
    cleaned = {"kind": kind}
    for field in ("url", "text", "field", "value", "key", "within"):
        value = action.get(field)
        if isinstance(value, str) and value.strip():
            cleaned[field] = value.strip()[:80]
    if kind not in {"goto", "click", "dblclick", "fill", "press", "wait", "switch_tab"}:
        return
    if kind == "goto" and not str(cleaned.get("url", "")).startswith(("http://", "https://")):
        return
    item = {"name": _name(cleaned), "detail": "-", "action": cleaned}
    with _LOCK:
        session = _SESSIONS.get(case_id)
        if session is None:
            return
        previous = session["actions"][-1]["action"] if session["actions"] else None
        if previous == cleaned:
            return
        if kind == "fill" and previous and previous.get("kind") == "fill" and previous.get("field") == cleaned.get("field"):
            session["actions"][-1] = item
        else:
            session["actions"].append(item)
        actions = list(session["actions"])
    _touch(case_id, actions)


def _name(action: dict) -> str:
    kind = action["kind"]
    if kind == "goto":
        return f"打开 {action.get('url', '')}"
    if kind == "fill":
        return f"填写 {action.get('field', '')}"
    if kind == "press":
        return f"按下 {action.get('key', '')}"
    if kind == "switch_tab":
        return "切换到新标签页"
    if kind == "dblclick":
        return f"双击 {action.get('text', '')}"
    return f"点击 {action.get('text', '')}"


def _start_url(steps_text: str) -> str:
    for token in steps_text.replace("\n", " ").split(" "):
        token = token.strip("，。,;；")
        if token.startswith(("http://", "https://")):
            return token
    return ""


def _touch(case_id: int, actions: list[dict] | None = None) -> None:
    with SyncSessionLocal() as db:
        row = db.get(BusinessAutomationCase, case_id)
        if row is None:
            return
        if actions is not None:
            row.actions = actions
            row.script = _script([{"action": item["action"]} for item in actions]) if actions else ""
        row.heartbeat_at = shanghai_now()
        db.commit()


def _finish_record(case_id: int, actions: list[dict], script: str, status: str, error: str) -> None:
    with SyncSessionLocal() as db:
        row = db.get(BusinessAutomationCase, case_id)
        if row is None:
            return
        row.actions = actions
        row.script = script
        row.record_status = status
        row.record_error = error or None
        row.updated_at = shanghai_now()
        row.heartbeat_at = row.updated_at
        db.commit()
