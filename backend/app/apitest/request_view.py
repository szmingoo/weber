"""Compact request reports shared by manual, background and scenario runs."""
import json
import re

_SECRET = re.compile(r"authorization|cookie|token|password|secret|api[-_]?key", re.I)


def public_value(value):
    if isinstance(value, dict):
        return {key: "***" if _SECRET.search(str(key)) else public_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [public_value(item) for item in value]
    return value


def preview_body(body: str):
    try:
        return json.dumps(public_value(json.loads(body)), ensure_ascii=False)[:32768]
    except ValueError:
        return body[:32768]


def request_view(payload):
    result = {"method": payload.method, "url": payload.url,
              "params": public_value({item.key: item.value for item in payload.params if item.enabled}),
              "headers": public_value({item.key: item.value for item in payload.headers if item.enabled}),
              "body": preview_body(payload.body or "")}
    if payload.files:
        result["form"] = public_value({item.key: item.value for item in payload.multipart_fields if item.enabled})
        result["files"] = [{"name": item.name, "filename": item.filename} for item in payload.files]
    return result
