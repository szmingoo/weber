from __future__ import annotations

import copy
import json
import re
import time
from typing import Any

from app.apitest.paths import get_by_path

TIMESTAMP_DIVISORS = {"$timestamp": 1_000_000_000, "$timestamp_ms": 1_000_000, "$timestamp_us": 1_000}
DYNAMIC_PATTERN = re.compile(r"\{\{\s*(\$[A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
VARIABLE_PATTERN = re.compile(r"\{\{\s*(\$[A-Za-z_][A-Za-z0-9_]*|[A-Za-z_][A-Za-z0-9_.\[\]-]*)\s*\}\}")
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


def request_variables(variables: dict | None = None, *, now_ns: int | None = None) -> dict:
    """Freeze all timestamp units to one clock read, immediately before HTTP send."""
    instant = time.time_ns() if now_ns is None else now_ns
    return {**(variables or {}), **{name: instant // divisor for name, divisor in TIMESTAMP_DIVISORS.items()}}


def resolve_variable(name: str, variables: dict) -> Any:
    if name.startswith("$"):
        if name not in TIMESTAMP_DIVISORS:
            raise ValueError(f"不支持的动态值：{name}")
        if name not in variables:
            raise ValueError(f"动态值尚未初始化：{name}")
        return variables[name]
    if name.startswith("variables."):
        name = name[len("variables."):]
    found, value = get_by_path(variables, name)
    if not found:
        raise ValueError(f"变量不存在：{name}")
    return copy.deepcopy(value)


def variable_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def render_text(value: str, variables: dict, *, dynamic_only: bool = False) -> str:
    pattern = DYNAMIC_PATTERN if dynamic_only else VARIABLE_PATTERN
    return pattern.sub(lambda match: variable_text(resolve_variable(match.group(1), variables)), value)


def render_json(text: str, variables: dict, *, dynamic_only: bool = False) -> str:
    pattern = DYNAMIC_PATTERN if dynamic_only else VARIABLE_PATTERN
    if not pattern.search(text):
        return text
    pieces = []
    offset = 0
    for match in _JSON_STRING.finditer(text):
        code = text[offset:match.start()]
        pieces.append(pattern.sub(lambda value: json.dumps(resolve_variable(value.group(1), variables), ensure_ascii=False), code))
        literal = json.loads(match.group())
        reference = pattern.fullmatch(literal)
        resolved = resolve_variable(reference.group(1), variables) if reference else render_text(literal, variables, dynamic_only=dynamic_only)
        pieces.append(json.dumps(resolved, ensure_ascii=False))
        offset = match.end()
    pieces.append(pattern.sub(lambda value: json.dumps(resolve_variable(value.group(1), variables), ensure_ascii=False), text[offset:]))
    try:
        return json.dumps(json.loads("".join(pieces)), ensure_ascii=False)
    except ValueError:
        raise ValueError("请求体在替换变量后不是有效 JSON") from None


def render_request_config(config: dict, variables: dict, *, dynamic_only: bool = False) -> dict:
    result = copy.deepcopy(config)
    def text(value):
        return render_text(value, variables, dynamic_only=dynamic_only)
    for key in ("method", "url"):
        if isinstance(result.get(key), str):
            result[key] = text(result[key])
    for section in ("params", "headers", "form"):
        if isinstance(result.get(section), dict):
            result[section] = {text(key): text(value) if isinstance(value, str) else value
                               for key, value in result[section].items()}
            continue
        for item in result.get(section) or []:
            if not isinstance(item, dict) or not item.get("enabled", True):
                continue
            for key in ("key", "value"):
                if isinstance(item.get(key), str):
                    item[key] = text(item[key])
            if isinstance(item.get("values"), list):
                item["values"] = [text(value) if isinstance(value, str) else value for value in item["values"]]
    body = result.get("body_text")
    if isinstance(body, str) and result.get("body_mode") not in {None, "none", "form", "multipart"}:
        result["body_text"] = render_json(body, variables, dynamic_only=dynamic_only) if result.get("body_mode") == "json" and body.strip() else text(body)
    return result
