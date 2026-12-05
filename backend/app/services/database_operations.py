"""Bound SQL parameters and transactional execution against saved project connections."""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from datetime import date, datetime, time as datetime_time
from decimal import Decimal
from uuid import UUID

import sqlparse
from sqlparse import tokens as T
from sqlparse.lexer import tokenize
from sqlalchemy.exc import SQLAlchemyError

from app.apitest.variables import VARIABLE_PATTERN, resolve_variable
from app.database import SyncSessionLocal
from app.models import ProjectDatabaseConnection
from app.services.database_connections import decrypt_profiles_sync

_VARIABLE = VARIABLE_PATTERN
_LIMIT = threading.BoundedSemaphore(4)
MAX_ROWS = 200
MAX_RESULT_BYTES = 1024 * 1024


def compile_sql(sql: str, variables: dict) -> tuple[str, tuple]:
    """Compile {{name}} values to DB-API parameters, including quoted SQL strings."""
    statements = sqlparse.split(sql.strip())
    if len(statements) != 1 or not any(kind not in T.Comment and kind not in T.Whitespace for kind, _ in tokenize(statements[0])):
        raise ValueError("每个数据库操作请填写一条 SQL 命令")
    fragments: list[tuple[bool, object]] = []
    code: list[str] = []

    def parameter(name):
        value = resolve_variable(name, variables)
        return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value

    def flush_code():
        text = "".join(code)
        offset = 0
        for match in _VARIABLE.finditer(text):
            prefix = text[offset:match.start()]
            if "{{" in prefix or "}}" in prefix:
                raise ValueError("SQL 变量格式应为 {{变量名}}")
            fragments.append((False, prefix))
            fragments.append((True, parameter(match.group(1))))
            offset = match.end()
        tail = text[offset:]
        if "{{" in tail or "}}" in tail:
            raise ValueError("SQL 变量格式应为 {{变量名}}")
        fragments.append((False, tail))
        code.clear()

    for kind, text in tokenize(statements[0]):
        if kind in T.Comment:
            flush_code()
            fragments.append((False, text))
        elif kind in T.Literal.String.Single:
            if not _VARIABLE.search(text):
                flush_code()
                fragments.append((False, text))
                continue
            # E'…' is a PostgreSQL escaped string; the bound parameter replaces its prefix too.
            prefix = "".join(code)
            string_prefix = re.search(r"\b[EN]$", prefix, re.IGNORECASE)
            escaped = bool(string_prefix and string_prefix.group().upper() == "E")
            if string_prefix:
                code[:] = [prefix[:-1]]
            flush_code()
            inner = text[1:-1].replace("''", "'")
            if escaped:
                inner = re.sub(r"\\(['\\nrt])", lambda match: {"n": "\n", "r": "\r", "t": "\t"}.get(match.group(1), match.group(1)), inner)
            match = _VARIABLE.fullmatch(inner)
            if match:
                value = parameter(match.group(1))
            else:
                value = _VARIABLE.sub(lambda match: str(parameter(match.group(1))), inner)
            if "{{" in str(value) or "}}" in str(value):
                # Values may themselves contain braces; only validate the source template.
                remainder = _VARIABLE.sub("", inner)
                if "{{" in remainder or "}}" in remainder:
                    raise ValueError("SQL 变量格式应为 {{变量名}}")
            fragments.append((True, value))
        elif kind in T.Literal or text.startswith('`'):
            flush_code()
            if "{{" in text or "}}" in text:
                raise ValueError("动态值不能用于 SQL 表名、列名或此类引号中")
            fragments.append((False, text))
        else:
            code.append(text)
    flush_code()
    parameters = tuple(value for bound, value in fragments if bound)
    if not parameters:
        return statements[0], ()
    # Both drivers use percent-based placeholders; protect literal SQL '%' characters.
    return "".join("%s" if bound else str(value).replace("%", "%%") for bound, value in fragments), parameters


def _json_value(value):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        import math
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime, date, datetime_time)):
        return value.isoformat()
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return str(value)


def _connection_config(connection_id: int) -> tuple[str, str, dict]:
    try:
        with SyncSessionLocal() as db:
            row = db.get(ProjectDatabaseConnection, connection_id)
            if row is None:
                raise ValueError("所选数据库连接不存在，请重新选择")
            profiles = decrypt_profiles_sync(db, row.profiles_encrypted)
            return row.name, row.database_type, profiles["default"]
    except (SQLAlchemyError, KeyError):
        raise ValueError("无法读取数据库连接，请检查连接配置和服务端加密密钥") from None


def execute_database_operation(connection_id: int, sql: str, variables: dict) -> dict:
    statement, parameters = compile_sql(sql, variables)
    name, database_type, profile = _connection_config(connection_id)
    if not _LIMIT.acquire(timeout=5):
        raise ValueError("数据库操作繁忙，请稍后重试")
    connection = None
    started = time.perf_counter()
    try:
        # The project editor exposes the default/general configuration: direct connections only.
        if database_type == "mysql":
            import pymysql
            connection = pymysql.connect(
                host=profile["host"], port=profile.get("port") or 3306, user=profile.get("username", ""),
                password=profile.get("password", ""), database=profile.get("database") or None,
                connect_timeout=5, read_timeout=5, write_timeout=5, autocommit=False,
            )
        else:
            import psycopg2
            connection = psycopg2.connect(
                host=profile["host"], port=profile.get("port") or 5432, user=profile.get("username", ""),
                password=profile.get("password", ""), dbname=profile.get("database") or "postgres",
                connect_timeout=5, options="-c statement_timeout=5000 -c lock_timeout=5000", sslmode="disable",
            )
        with connection.cursor() as cursor:
            if database_type == "mysql":
                cursor.execute("SET SESSION MAX_EXECUTION_TIME=5000")
                cursor.execute("SET SESSION innodb_lock_wait_timeout=5")
            cursor.execute(statement, parameters) if parameters else cursor.execute(statement)
            affected_rows = max(0, cursor.rowcount)
            columns, rows, truncated = [], [], False
            if cursor.description:
                for column in cursor.description:
                    original = str(column[0])
                    candidate, suffix = original, 2
                    while candidate in columns:
                        candidate, suffix = f"{original}_{suffix}", suffix + 1
                    columns.append(candidate)
                fetched = cursor.fetchmany(MAX_ROWS + 1)
                truncated = len(fetched) > MAX_ROWS
                rows = [dict(zip(columns, (_json_value(value) for value in row))) for row in fetched[:MAX_ROWS]]
                if len(json.dumps(rows, ensure_ascii=False).encode("utf-8")) > MAX_RESULT_BYTES:
                    raise ValueError("SQL 返回结果超过 1 MB，请缩小查询范围")
            result = {"connection_id": connection_id, "connection_name": name, "columns": columns, "rows": rows,
                      "row_count": len(rows), "affected_rows": affected_rows, "truncated": truncated}
        connection.commit()
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        return result
    except ValueError:
        if connection is not None:
            try:
                connection.rollback()
            except Exception:
                pass
        raise
    except Exception as exc:
        if connection is not None:
            try:
                connection.rollback()
            except Exception:
                pass
        code = getattr(exc, "pgcode", None)
        if not code and exc.args and isinstance(exc.args[0], int):
            code = str(exc.args[0])
        suffix = f"（错误码 {code}）" if code and re.fullmatch(r"[A-Z0-9]{3,5}", str(code)) else ""
        raise ValueError(f"数据库操作失败{suffix}，请检查 SQL、连接配置和数据库权限") from None
    finally:
        try:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        finally:
            _LIMIT.release()
