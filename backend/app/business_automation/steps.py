"""Turn recorded actions into a Playwright script, and parse an edited script."""
from __future__ import annotations

import ast
import math
from pathlib import Path

SHOT_DIR = Path(__file__).resolve().parents[2] / "data" / "business-automation"

VERBS = {
    "打开": "goto",
    "点击": "click",
    "双击": "dblclick",
    "填写": "fill",
    "输入": "fill",
    "按下": "press",
    "等待": "wait",
    "选择": "select",
}
KEYS = {"回车": "Enter", "制表": "Tab", "退出": "Escape", "空格": "Space"}
MAX_STEPS = 40


class StepError(ValueError):
    """The step text cannot be recorded."""


def compile_steps(text: str) -> tuple[list[dict], str]:
    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    if not lines:
        raise StepError("请输入操作步骤")
    if len(lines) > MAX_STEPS:
        raise StepError(f"操作步骤不能超过 {MAX_STEPS} 步")
    steps = []
    for index, line in enumerate(lines, start=1):
        steps.append({
            "index": index,
            "name": line,
            "status": "pending",
            "detail": "-",
            "action": _action(line),
        })
    return steps, _script(steps)


def _action(line: str) -> dict:
    verb, _, rest = line.partition(" ")
    rest = rest.strip()
    kind = VERBS.get(verb)
    if kind is None:
        raise StepError(f"无法识别的步骤：{line}")
    if not rest:
        raise StepError(f"步骤缺少内容：{line}")
    if kind == "goto":
        if not rest.startswith(("http://", "https://")):
            raise StepError(f"打开的地址需要以 http:// 或 https:// 开头：{line}")
        return {"kind": kind, "url": rest}
    if kind == "fill":
        field, separator, value = rest.partition("=")
        if not separator or not field.strip() or not value:
            raise StepError(f"填写需要写成「字段=内容」：{line}")
        return {"kind": kind, "field": field.strip(), "value": value}
    if kind == "press":
        return {"kind": kind, "key": KEYS.get(rest, rest)}
    if kind == "wait":
        text, timeout = rest, 20
        if "超时=" in rest:
            text, _, raw = rest.rpartition("超时=")
            text = text.strip()
            try:
                timeout = int(raw.strip())
            except ValueError as exc:
                raise StepError(f"超时需要是秒数：{line}") from exc
            if timeout < 1 or timeout > 180:
                raise StepError(f"超时需要在 1 到 180 秒之间：{line}")
        if not text:
            raise StepError(f"等待需要写明页面上的文字：{line}")
        return {"kind": kind, "text": text, "timeout": timeout}
    return {"kind": kind, "text": rest}


def _script(steps: list[dict]) -> str:
    lines = ["from playwright.sync_api import sync_playwright", "", "", "def replay(page):"]
    if not steps:
        lines.append("    pass")
    for step in steps:
        action = step["action"]
        kind = action["kind"]
        if kind == "goto":
            lines.append(f"    page.goto({action['url']!r}, wait_until='domcontentloaded')")
        elif kind == "fill":
            lines.append(f"    page.get_by_label({action['field']!r}).fill({action['value']!r})")
        elif kind == "press":
            lines.append(f"    page.keyboard.press({action['key']!r})")
        elif kind == "scroll":
            if "x" in action and "y" in action:
                lines.append(f"    page.mouse.move({action['x']!r}, {action['y']!r})")
            lines.append(f"    page.mouse.wheel({action.get('delta_x', 0)!r}, {action.get('delta_y', 0)!r})")
            lines.append("    page.wait_for_timeout(100)")
        elif kind == "wait":
            lines.append(
                f"    page.get_by_text({action['text']!r}).first.wait_for(timeout={action['timeout'] * 1000})"
            )
        elif kind == "switch_tab":
            lines.append("    page = page.context.pages[-1]")
        elif kind == "dblclick":
            lines.append(f"    page.get_by_text({action['text']!r}).first.dblclick()")
        elif action.get("within"):
            lines.append(
                f"    page.locator('tr', has_text={action['within']!r}).get_by_text({action['text']!r}).first.click()"
            )
        else:
            lines.append(f"    page.get_by_text({action['text']!r}).first.click()")
    lines.extend([
        "",
        "",
        "def main():",
        "    with sync_playwright() as playwright:",
        "        browser = playwright.chromium.launch(headless=True)",
        "        page = browser.new_page(viewport={'width': 1440, 'height': 900})",
        "        replay(page)",
        "        page.screenshot(path='result.png', full_page=True)",
        "        browser.close()",
        "",
        "",
        "if __name__ == '__main__':",
        "    main()",
        "",
    ])
    return "\n".join(lines)


def parse_script(script: str) -> list[dict]:
    text = (script or "").strip()
    if not text:
        raise StepError("脚本不能为空")
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        raise StepError("Playwright 脚本语法不正确") from exc
    replay = next((node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "replay"), None)
    if replay is None:
        raise StepError("脚本里需要有 replay(page) 函数")
    actions = []
    pointer = {}
    for statement in replay.body:
        action = _call_action(statement)
        if action is None:
            continue
        if action["kind"] == "move":
            pointer = {key: action[key] for key in ("x", "y")}
            continue
        if action["kind"] == "goto":
            pointer = {}
        if action["kind"] == "scroll":
            action.update(pointer)
        actions.append({
            "name": _action_name(action),
            "detail": "-",
            "action": action,
        })
    if not actions:
        raise StepError("脚本里没有可回放的操作")
    if len(actions) > MAX_STEPS:
        raise StepError(f"脚本操作不能超过 {MAX_STEPS} 步")
    return actions


def _action_name(action: dict) -> str:
    kind = action["kind"]
    if kind == "goto":
        return f"打开 {action.get('url', '')}"
    if kind == "fill":
        return f"填写 {action.get('field', '')}"
    if kind == "press":
        return f"按下 {action.get('key', '')}"
    if kind == "scroll":
        return f"滚动 横向 {action.get('delta_x', 0):g}px，纵向 {action.get('delta_y', 0):g}px"
    if kind == "wait":
        return f"等待 {action.get('text', '')}"
    if kind == "switch_tab":
        return "切换到新标签页"
    if kind == "dblclick":
        return f"双击 {action.get('text', '')}"
    return f"点击 {action.get('text', '')}"


def _call_action(statement: ast.stmt) -> dict | None:
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target = statement.targets[0]
        if isinstance(target, ast.Name) and target.id == "page" and "pages" in ast.unparse(statement.value):
            return {"kind": "switch_tab"}
    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
        return None
    call = statement.value
    method = ast.unparse(call.func)
    args = [_literal(arg) for arg in call.args]
    keywords = {item.arg: _literal(item.value) for item in call.keywords if item.arg}
    source = ast.unparse(call)
    if method in {"page.mouse.wheel", "page.mouse.move"}:
        names = ("delta_x", "delta_y") if method.endswith("wheel") else ("x", "y")
        values = [args[index] if len(args) > index else keywords.get(name) for index, name in enumerate(names)]
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > 10000 for value in values):
            raise StepError("鼠标滚动/位置参数必须为 -10000 到 10000 之间的有限数值")
        return {"kind": "scroll" if method.endswith("wheel") else "move", **dict(zip(names, values))}
    if method.endswith(".goto") and args:
        return {"kind": "goto", "url": str(args[0])}
    if method.endswith(".fill") and args:
        return {"kind": "fill", "field": _quoted(source, skip_last=True) or "输入框", "value": str(args[-1])}
    if method.endswith(".press") and args:
        return {"kind": "press", "key": str(args[0])}
    if method.endswith(".wait_for"):
        timeout = keywords.get("timeout")
        seconds = 20
        if isinstance(timeout, (int, float)):
            seconds = max(1, min(180, int(timeout) // 1000 or 1))
        return {"kind": "wait", "text": _quoted(source) or "", "timeout": seconds}
    if method.endswith(".dblclick"):
        return {"kind": "dblclick", "text": _quoted(source) or str(args[0] if args else "")}
    if method.endswith(".click"):
        action = {"kind": "click", "text": _quoted(source, skip_has_text=True) or str(args[0] if args else "")}
        within = _quoted_keyword(source, "has_text")
        if within:
            action["within"] = within
        return action
    return None


def _literal(node: ast.AST):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)) and isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, (int, float)) and not isinstance(node.operand.value, bool):
        return ast.literal_eval(node)
    return ast.unparse(node)


def _quoted(source: str, *, skip_last: bool = False, skip_has_text: bool = False) -> str:
    found = []
    index = 0
    while index < len(source):
        if source[index] in {"'", '"'}:
            quote = source[index]
            end = index + 1
            while end < len(source) and (source[end] != quote or source[end - 1] == "\\"):
                end += 1
            found.append(ast.literal_eval(source[index:end + 1]))
            index = end + 1
            continue
        index += 1
    if skip_has_text:
        found = [item for item in found if f"has_text={item!r}" not in source]
    if skip_last and len(found) >= 2:
        return str(found[-2])
    return str(found[-1]) if found else ""


def _quoted_keyword(source: str, name: str) -> str:
    token = f"{name}="
    start = source.find(token)
    if start < 0:
        return ""
    rest = source[start + len(token):]
    if rest[:1] not in {"'", '"'}:
        return ""
    quote = rest[0]
    end = 1
    while end < len(rest) and (rest[end] != quote or rest[end - 1] == "\\"):
        end += 1
    return ast.literal_eval(rest[:end + 1])
