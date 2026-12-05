"""Convert HAR request entries into saved API request configurations."""
from __future__ import annotations

import base64
import binascii
import json
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit


# These headers are generated for the new connection and body when replaying.
_TRANSPORT_HEADERS = frozenset({
    "host", "connection", "content-length", "transfer-encoding", "accept-encoding",
    "proxy-connection", "keep-alive", "te", "trailer", "upgrade",
})


def _pairs(values: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        raise ValueError(f"{label}必须为数组")
    pairs = []
    for value in values:
        if not isinstance(value, dict) or not isinstance(value.get("name"), str) or not isinstance(value.get("value", ""), str):
            raise ValueError(f"{label}的名称和值必须为字符串")
        pairs.append({"key": value["name"], "value": value.get("value", ""), "enabled": True})
    return pairs


def _query_pairs(query: str) -> list[dict[str, Any]]:
    return [{"key": key, "value": value, "enabled": True} for key, value in parse_qsl(query, keep_blank_values=True)]


def _body_config(request: dict, headers: list[dict[str, Any]]) -> dict[str, Any]:
    post_data = request.get("postData")
    if post_data is None:
        return {"body_mode": "none", "body_text": "", "form": []}
    if not isinstance(post_data, dict):
        raise ValueError("postData 必须为对象")
    header_type = next((h["value"] for h in headers if h["key"].lower() == "content-type"), "")
    mime_type = post_data.get("mimeType") or header_type
    if not isinstance(mime_type, str):
        raise ValueError("请求体 MIME 类型必须为字符串")
    if mime_type and not header_type:
        headers.append({"key": "Content-Type", "value": mime_type, "enabled": True})
    media_type = mime_type.split(";", 1)[0].strip().lower()
    text = post_data.get("text", "")
    if not isinstance(text, str):
        raise ValueError("请求体内容必须为字符串")
    if post_data.get("encoding") not in (None, ""):
        raise ValueError("暂不支持编码后的请求体，请在 Charles 中导出文本格式请求体")

    if media_type == "application/x-www-form-urlencoded":
        form = _query_pairs(text) if "text" in post_data else _pairs(post_data.get("params", []), "表单参数")
        return {"body_mode": "form", "body_text": "", "form": form}
    if media_type == "multipart/form-data" and "text" not in post_data:
        fields = post_data.get("params", [])
        form = _pairs(fields, "表单参数")
        for field, original in zip(form, fields):
            if "fileName" in original:
                raise ValueError("HAR 未包含上传文件的原始请求体，无法还原文件内容")
            field["type"] = "string"
        # RequestTester generates a fresh multipart boundary for these fields.
        headers[:] = [h for h in headers if h["key"].lower() != "content-type"]
        return {"body_mode": "multipart", "body_text": "", "form": form}
    if media_type == "application/json" or media_type.endswith("+json"):
        mode = "json"
    elif media_type in {"application/xml", "text/xml"} or media_type.endswith("+xml"):
        mode = "xml"
    else:
        # Keep a raw multipart body together with its captured boundary header.
        mode = "text"
    return {"body_mode": mode, "body_text": text, "form": []}


def _parse_request(request: Any, entry: int) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("缺少有效的 request 对象")
    raw_url, method = request.get("url"), request.get("method")
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError("请求地址不能为空")
    if not isinstance(method, str) or not method.strip():
        raise ValueError("请求方法不能为空")
    try:
        url = urlsplit(raw_url.strip())
        if url.scheme.lower() not in {"http", "https"} or not url.hostname:
            raise ValueError
        url.port  # Validate a captured port before any interfaces are saved.
    except ValueError as exc:
        raise ValueError("请求地址必须是有效的 http:// 或 https:// 地址") from exc

    headers = _pairs(request.get("headers", []), "请求头")
    connection_headers = {
        name.strip().lower()
        for header in headers if header["key"].lower() == "connection"
        for name in header["value"].split(",")
    }
    headers = [h for h in headers if not h["key"].startswith(":") and h["key"].lower() not in _TRANSPORT_HEADERS | connection_headers]
    if not any(h["key"].lower() == "cookie" for h in headers):
        cookies = _pairs(request.get("cookies", []), "Cookie")
        if cookies:
            headers.append({"key": "Cookie", "value": "; ".join(f"{c['key']}={c['value']}" for c in cookies), "enabled": True})

    path = url.path or "/"
    return {
        "entry": entry,
        "name": path,
        "method": method.strip().upper(),
        "url": urlunsplit((url.scheme, url.netloc, path, "", "")),
        "config": {
            "params": _query_pairs(url.query) if url.query else _pairs(request.get("queryString", []), "查询参数"),
            "headers": headers,
            **_body_config(request, headers),
            "timeout": 30,
            "verify_ssl": False,
        },
    }


def parse_api_interface_har(content_b64: str) -> list[dict[str, Any]]:
    try:
        content = base64.b64decode(content_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("HAR 文件内容编码无效") from exc
    if not content:
        raise ValueError("导入文件为空")
    try:
        archive = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("无法读取 HAR 文件，请上传 Charles 导出的有效 .har 文件") from exc
    log = archive.get("log") if isinstance(archive, dict) else None
    entries = log.get("entries") if isinstance(log, dict) else None
    if not isinstance(entries, list):
        raise ValueError("HAR 文件格式错误，缺少 log.entries 请求列表")
    if not entries:
        raise ValueError("HAR 文件中没有可导入的请求")

    items = []
    for index, entry in enumerate(entries, start=1):
        try:
            items.append(_parse_request(entry.get("request") if isinstance(entry, dict) else None, index))
        except ValueError as exc:
            raise ValueError(f"第 {index} 条请求解析失败：{exc}") from exc
    return items
