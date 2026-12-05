"""Shared response post-processors for interactive and background API tests."""
from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from app.apitest.paths import get_by_path
from app.apitest.variables import render_text


class PostOperation(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    type: Literal["assertion", "extract", "database"]
    enabled: bool = True
    source: Literal["status", "json", "header", "body", "database"] = "json"
    path: str = Field(default="", max_length=1024)
    op: Literal["eq", "ne", "contains", "gt", "lt", "exists"] = "eq"
    value: str = ""
    name: str = Field(default="", max_length=128)
    operation_name: str = Field(default="", max_length=128)
    connection_id: int | None = Field(default=None, ge=1)
    sql: str = Field(default="", max_length=100000)


def legacy_post_operations(assertions: dict) -> list[dict]:
    operations = []
    expected = str(assertions.get("expected_status") or "")
    if expected:
        operations.append({"id": "legacy-status", "type": "assertion", "source": "status", "value": expected})
    for index, check in enumerate(assertions.get("checks") or []):
        operations.append({
            "id": str(check.get("id") or f"legacy-check-{index}"),
            "type": "assertion", "source": "json",
            "path": str(check.get("path") or ""),
            "op": check.get("op") or "eq", "value": str(check.get("value", "")),
        })
    return operations


def case_post_operations(config: dict, assertions: dict) -> list[dict]:
    # An explicit empty list disables all operations; never resurrect legacy assertions.
    if "post_operations" in config:
        return config["post_operations"]
    return legacy_post_operations(assertions)



def _compare(operation: PostOperation, found: bool, actual: Any) -> bool:
    if operation.op == "exists":
        return found
    if not found:
        return False
    if not operation.value.strip():
        raise ValueError("请填写期望值")
    if operation.source == "status" and operation.value in {"success", "fail"}:
        if operation.op not in {"eq", "ne"}:
            raise ValueError("success / fail 仅支持等于或不等于比较")
        success = 200 <= int(actual) < 300
        expected = success if operation.value == "success" else not success
        return not expected if operation.op == "ne" else expected
    text = json.dumps(actual, ensure_ascii=False) if isinstance(actual, (bool, dict, list)) or actual is None else str(actual)
    if operation.op == "eq":
        return operation.value in {text, str(actual)}
    if operation.op == "ne":
        return operation.value not in {text, str(actual)}
    if operation.op == "contains":
        return operation.value in str(actual)
    left, right = float(actual), float(operation.value)
    if not math.isfinite(left) or not math.isfinite(right):
        raise ValueError("比较值必须是有限数字")
    return left > right if operation.op == "gt" else left < right


def evaluate_post_operations(
    operations: list[dict | PostOperation], status_code: int | None,
    body: str | None, headers: dict[str, str] | None = None, *, truncated: bool = False,
    database_executor: Callable[[int, str, dict], dict] | None = None,
    initial_variables: dict | None = None,
) -> dict:
    results = []
    variables: dict[str, Any] = {}
    context = dict(initial_variables or {})
    parsed: Any = None
    json_valid = False
    try:
        parsed = json.loads(body) if body is not None else None
        json_valid = body is not None
    except (ValueError, TypeError):
        pass
    for raw in operations:
        operation = raw.model_copy() if isinstance(raw, PostOperation) else PostOperation.model_validate(raw)
        record: dict = {"id": operation.id, "type": operation.type, "passed": None, "detail": "已禁用"}
        if not operation.enabled:
            results.append(record)
            continue
        try:
            operation.path = render_text(operation.path, context)
            operation.value = render_text(operation.value, context)
            if status_code is None:
                raise ValueError("未收到有效响应")
            if operation.type == "database" or operation.source == "database":
                if not operation.operation_name.strip():
                    raise ValueError("请填写数据库操作名称")
                if operation.connection_id is None:
                    raise ValueError("请选择数据库连接")
                if not operation.sql.strip():
                    raise ValueError("请填写 SQL 命令")
                if database_executor is None:
                    from app.services.database_operations import execute_database_operation
                    database_executor = execute_database_operation
                database_result = database_executor(operation.connection_id, operation.sql, context)
                record["database_result"] = database_result
                if operation.type == "database":
                    record.update(passed=True, name=operation.operation_name, detail="数据库操作执行成功")
                    results.append(record)
                    continue
                found, actual = get_by_path(database_result, operation.path)
            elif operation.source not in ({"json", "status"} if operation.type == "assertion" else {"json"}):
                raise ValueError("此操作不支持该数据来源，请重新选择")
            elif truncated and operation.source == "json":
                raise ValueError("响应体已截断，无法可靠执行后置操作")
            elif operation.source == "json":
                if not json_valid:
                    raise ValueError("响应体不是有效 JSON")
                found, actual = get_by_path(parsed, operation.path)
            elif operation.source == "status":
                found, actual = True, status_code
            if operation.type == "extract":
                name = operation.name.strip()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                    raise ValueError("变量名须以字母或下划线开头，且仅包含字母、数字、下划线")
                if name in variables:
                    raise ValueError(f"变量名重复：{name}")
                if not found:
                    raise ValueError("提取字段不存在")
                if name in {"steps", "inputs", "variables"}:
                    raise ValueError("变量名为系统保留名称")
                variables[name] = actual
                context[name] = actual
                record.update(passed=True, name=name, value=actual, detail="提取成功")
            else:
                passed = _compare(operation, found, actual)
                record.update(passed=passed, detail=("实际 " + json.dumps(actual, ensure_ascii=False)) if found else "字段不存在")
        except (ValueError, TypeError, OverflowError, SyntaxError) as exc:
            record.update(passed=False, detail=str(exc))
        results.append(record)
    active = [record for record in results if record["passed"] is not None]
    return {
        "post_operation_results": results,
        "variables": variables,
        "post_operations_passed": all(record["passed"] for record in active) if active else None,
    }
