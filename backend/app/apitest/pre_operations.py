"""Shared request prerequisites for manual, scheduled and scenario execution."""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field


class PreOperation(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    type: Literal["database", "wait"]
    enabled: bool = True
    operation_name: str = Field(default="", max_length=128)
    connection_id: int | None = Field(default=None, ge=1)
    sql: str = Field(default="", max_length=100000)
    wait_seconds: float = Field(default=1, gt=0, le=600, allow_inf_nan=False)


def pre_operation_budget(operations: list[PreOperation]) -> float:
    return sum((item.wait_seconds if item.type == "wait" else 20) for item in operations if item.enabled)


def execute_pre_operations(
    operations: list[dict | PreOperation], variables: dict | None = None, *,
    database_executor: Callable[[int, str, dict], dict] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict:
    results, failed, stopped = [], False, False
    for raw in operations:
        operation = raw if isinstance(raw, PreOperation) else PreOperation.model_validate(raw)
        result = {"id": operation.id, "type": operation.type, "passed": None, "detail": "已禁用"}
        if not operation.enabled:
            results.append(result)
            continue
        if failed or stopped:
            result.update(skipped=True, detail="前序前置操作失败，已跳过" if failed else "运行已停止，已跳过")
            results.append(result)
            continue
        started = time.monotonic()
        try:
            if cancelled and cancelled():
                stopped = True
            elif operation.type == "wait":
                deadline = time.monotonic() + operation.wait_seconds
                result["wait_seconds"] = operation.wait_seconds
                while (remaining := deadline - time.monotonic()) > 0:
                    if cancelled and cancelled():
                        stopped = True
                        break
                    time.sleep(min(remaining, .25) if cancelled else remaining)
                result.update(passed=True, detail=f"已等待 {operation.wait_seconds:g} 秒")
            else:
                if not operation.operation_name.strip():
                    raise ValueError("请填写数据库操作名称")
                if not operation.connection_id:
                    raise ValueError("请选择数据库连接")
                if not operation.sql.strip():
                    raise ValueError("请填写 SQL 命令")
                if database_executor is None:
                    from app.services.database_operations import execute_database_operation
                    database_executor = execute_database_operation
                result["database_result"] = database_executor(operation.connection_id, operation.sql, variables or {})
                result.update(passed=True, name=operation.operation_name, detail="数据库操作执行成功")
            if stopped:
                result.update(passed=None, skipped=True, detail="运行已停止，未发送请求")
        except (ValueError, TypeError, OverflowError) as exc:
            failed = True
            result.update(passed=False, detail=str(exc))
        result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        results.append(result)
    active = [item for item in results if item["passed"] is not None]
    return {"pre_operation_results": results, "pre_operations_passed": all(item["passed"] for item in active) if active else None,
            "cancelled": stopped}
