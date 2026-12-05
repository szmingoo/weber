"""Small, deterministic JSON field paths shared by assertions and variable references."""
from __future__ import annotations

import ast
import re
from typing import Any


def get_by_path(root: Any, path: str) -> tuple[bool, Any]:
    path = path.strip()
    if not path:
        raise ValueError("请填写字段路径")
    if path == "$":
        return True, root
    if path.startswith("$"):
        path = path[1:]
        if not path.startswith((".", "[")):
            raise ValueError("字段路径格式错误")
    tokens: list[str | int] = []
    position = 0
    pattern = re.compile(r'''(?:\.?([^.[\]]+)|\[(\d+|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\])''')
    for match in pattern.finditer(path):
        if match.start() != position:
            raise ValueError("字段路径仅支持点号、数组下标和引号字段名")
        if match.group(1) is not None:
            tokens.append(match.group(1))
        else:
            token = match.group(2)
            tokens.append(int(token) if token.isdigit() else ast.literal_eval(token))
        position = match.end()
    if position != len(path) or not tokens:
        raise ValueError("字段路径格式错误")
    value = root
    for token in tokens:
        if isinstance(value, dict) and str(token) in value:
            value = value[str(token)]
        elif isinstance(value, list) and str(token).isdigit() and int(token) < len(value):
            value = value[int(token)]
        else:
            return False, None
    return True, value
