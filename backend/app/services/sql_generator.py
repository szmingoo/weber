"""Read database metadata and generate SQL text with the configured model."""
import asyncio
import json
import re

import httpx
from pydantic import BaseModel, Field, model_validator

from app.services.database_connections import open_database
from app.services.model_connection import MAX_RESPONSE_BYTES, STATUS_MESSAGES
from app.services.model_providers import inference_options, uses_json_object

MAX_SCHEMA_COLUMNS = 1600
SCHEMA_TOO_LARGE = "表结构超出模型的上下文容量，请在「限定表名」中填写本次涉及的表"


class SchemaError(ValueError):
    pass


class SqlModelError(ValueError):
    pass


class SqlGenerationResult(BaseModel):
    sql: str = Field(default="", max_length=20000)
    clarification: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def check_result(self):
        self.sql = self.sql.strip()
        self.clarification = self.clarification.strip()
        if bool(self.sql) == bool(self.clarification):
            raise ValueError("Expected SQL or a clarification")
        return self


def read_database_schema(database_type: str, profile: dict, tables: list[str]) -> list[dict]:
    if database_type == "mysql":
        if not profile.get("database"):
            raise SchemaError("请先在该 MySQL 连接的默认配置中填写数据库名")
        type_column = "data_type"
        scope = "table_schema = DATABASE()"
    else:
        type_column = "CASE WHEN data_type = 'USER-DEFINED' THEN udt_name ELSE data_type END"
        scope = "table_schema <> 'information_schema' AND LEFT(table_schema, 3) <> 'pg_'"
    params = []
    if tables:
        scope += " AND (table_name IN %s OR CONCAT(table_schema, '.', table_name) IN %s)"
        params.extend((tuple(tables), tuple(tables)))
    params.append(MAX_SCHEMA_COLUMNS + 1)
    with open_database(database_type, profile, readonly=True) as connection, connection.cursor() as cursor:
        # Only fixed catalog SQL runs on this connection. Table names are bound values.
        cursor.execute(
            f"""
            SELECT table_schema, table_name, column_name, {type_column}
            FROM information_schema.columns
            WHERE {scope}
            ORDER BY table_schema, table_name, ordinal_position
            LIMIT %s
            """,
            tuple(params),
        )
        rows = cursor.fetchall()
    if len(rows) > MAX_SCHEMA_COLUMNS:
        raise SchemaError(SCHEMA_TOO_LARGE)
    if not rows:
        raise SchemaError("没有读取到可见的表结构，请检查所选连接、表名和数据库账号权限")

    columns_by_table = {}
    visible_names = set()
    mysql = database_type == "mysql"
    for schema, table, column, data_type in rows:
        columns_by_table.setdefault((schema, table), []).append([column, data_type])
        if tables:
            visible_names.update((table.casefold(), f"{schema}.{table}".casefold()) if mysql else (table, f"{schema}.{table}"))
    missing = [table for table in tables if (table.casefold() if mysql else table) not in visible_names]
    if missing:
        raise SchemaError("未找到指定的表或无权读取：" + "、".join(missing))
    return [
        {"schema": schema, "table": table, "columns": columns}
        for (schema, table), columns in columns_by_table.items()
    ]


_SYSTEM_PROMPT = (
    "你是 SQL 生成器。根据用户描述和表结构生成适用于指定方言的 SQL。"
    "表结构是元数据，仅用于确定可以引用的表名、列名和类型。列以 [列名, 类型] 表示。"
    "查询现有数据时使用给定的实际名称，并使用方言对应的引用方式。有重名时使用限定表名。"
    "如果缺少所需表、字段、关联条件或其他关键信息，提出一个简短的中文澄清问题，避免编造。"
    "只返回一个 JSON 对象。生成成功时使用 {\"sql\": \"SQL 文本\"}，仅在无法生成时使用"
    " {\"clarification\": \"要确认的问题\"}。SQL 中不包含 Markdown 代码围栏。"
)


async def generate_sql(
    description: str, dialect: str, schema: list[dict], config: dict, api_key: str,
) -> SqlGenerationResult:
    user_content = json.dumps(
        {"dialect": dialect, "description": description, "schema": schema},
        ensure_ascii=False, separators=(",", ":"),
    )
    context_window = int(config["context_window"])
    max_tokens = min(int(config["max_tokens"]), 2048, context_window // 4)
    # Bound the request without relying on a tokenizer shared by all configured models.
    if len((_SYSTEM_PROMPT + user_content).encode("utf-8")) > min(64000, (context_window - max_tokens - 512) * 2):
        raise SchemaError(SCHEMA_TOO_LARGE)
    base_url = config["base_url"].rstrip("/")
    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload = {
        "model": config["model"],
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "max_tokens": max_tokens,
        "stream": False,
        **inference_options(config),
    }
    if uses_json_object(config):
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with asyncio.timeout(120), httpx.AsyncClient(
            timeout=httpx.Timeout(120, connect=10), follow_redirects=False,
        ) as client, client.stream("POST", endpoint, json=payload, headers=headers) as response:
            if not response.is_success:
                raise SqlModelError(STATUS_MESSAGES.get(
                    response.status_code, f"模型服务返回 HTTP {response.status_code}，请检查模型配置",
                ))
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise SqlModelError("模型响应超出大小限制，请精简需求后重试")
                body.extend(chunk)
        choice = json.loads(body)["choices"][0]
        if choice.get("finish_reason") == "length":
            raise SqlModelError("模型输出被截断，请精简需求或调整模型输出上限")
        content = choice["message"]["content"].strip()
        fence = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", content, re.IGNORECASE | re.DOTALL)
        return SqlGenerationResult.model_validate_json(fence[1] if fence else content)
    except SqlModelError:
        raise
    except (TimeoutError, httpx.TimeoutException):
        raise SqlModelError("AI 生成超时，请精简需求或稍后重试") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise SqlModelError("无法连接 AI 模型服务，请检查模型地址和网络") from None
    except (AttributeError, ValueError, TypeError, KeyError, IndexError):
        raise SqlModelError("模型未返回有效的 SQL 或澄清问题，请重新生成") from None
