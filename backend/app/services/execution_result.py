"""执行结果的 JSON 判定与格式化（共用）。

历史实现位于 app.compare.json_compare；数据对比功能下线后，
把「执行记录/运行总览/定时任务」仍需要的两个纯函数保留在此。
compare_json_result 仍是 task_executions 上的字段（历史执行记录只读展示用）。
"""
from __future__ import annotations

import json
from typing import Any


def format_compare_json_result(compare: dict[str, Any] | None) -> str:
    """把对比结果字典序列化为执行记录的 compare_json_result 文本。"""
    if not compare:
        return json.dumps({"result": "不通过", "failed": ["无对比结果"]}, ensure_ascii=False)
    if compare.get("error"):
        return json.dumps(
            {"result": "不通过", "failed": [str(compare.get("error"))]},
            ensure_ascii=False,
        )
    if compare.get("passed"):
        return json.dumps({"result": "通过"}, ensure_ascii=False)
    failed = []
    for item in compare.get("diffs") or []:
        path = item.get("path") or ""
        failed.append(path or str(item))
    return json.dumps(
        {"result": "不通过", "failed": failed or ["存在差异"]},
        ensure_ascii=False,
    )


def compare_result_passed(raw: str | None) -> bool:
    """判断一条执行记录的 compare_json_result 是否为「通过」。"""
    if not raw or not str(raw).strip():
        return False
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(data, dict) and data.get("result") == "通过"
