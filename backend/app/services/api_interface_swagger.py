"""Read request definitions from a Swagger/OpenAPI JSON document."""
import json
from urllib.parse import quote, unquote

_MISSING = object()


def _text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class _Document:
    def __init__(self, source):
        self.source = source
        self.remaining_nodes = 100_000

    def resolve(self, node, seen=frozenset()):
        while isinstance(node, dict) and "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/"):
                raise ValueError("请将外部引用合并到同一份 JSON 文档后导入")
            if ref in seen:
                return {}, seen
            seen = seen | {ref}
            node = self.source
            for key in unquote(ref[2:]).split("/"):
                key = key.replace("~1", "/").replace("~0", "~")
                if not isinstance(node, dict) or key not in node:
                    raise ValueError(f"找不到文档内引用 {ref}")
                node = node[key]
        if not isinstance(node, dict):
            raise ValueError("接口定义必须为 JSON 对象")
        return node, seen

    def schema(self, raw, seen=frozenset()):
        self.remaining_nodes -= 1
        if self.remaining_nodes < 0:
            raise ValueError("请求参数结构过大，请拆分文档后导入")
        node, seen = self.resolve(raw, seen)
        result = dict(node)
        if "properties" in node:
            properties = {k: self.schema(v, seen) for k, v in node["properties"].items()}
            result["properties"] = {k: v for k, v in properties.items() if not v.get("readOnly")}
            if "required" in node:
                result["required"] = [k for k in node["required"] if k in result["properties"]]
        for key in ("items", "additionalProperties"):
            if isinstance(node.get(key), dict):
                result[key] = self.schema(node[key], seen)
        for key in ("allOf", "oneOf", "anyOf"):
            if key in node:
                result[key] = [self.schema(branch, seen) for branch in node[key]]
        return result

    def example(self, definition, schema):
        if "example" in definition:
            return definition["example"]
        for raw in (definition.get("examples") or {}).values():
            example, _ = self.resolve(raw)
            if "value" in example:
                return example["value"]
        return _declared_value(schema)


def _declared_value(schema):
    for key in ("example", "default", "const"):
        if key in schema:
            return schema[key]
    for key in ("examples", "enum"):
        if isinstance(schema.get(key), list) and schema[key]:
            return schema[key][0]
    return _MISSING


def _sample(schema):
    declared = _declared_value(schema)
    if declared is not _MISSING:
        return declared
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((value for value in kind if value != "null"), "null")
    alternatives = schema.get("oneOf") or schema.get("anyOf")
    branches = [*schema.get("allOf", []), *(alternatives or [])[:1]]
    if branches or kind == "object" or "properties" in schema:
        value = {}
        for branch in branches:
            part = _sample(branch)
            if isinstance(part, dict):
                value.update(part)
            elif kind != "object" and "properties" not in schema:
                return part
        value.update({key: _sample(child) for key, child in schema.get("properties", {}).items()})
        return value
    if kind == "array":
        return [_sample(schema["items"])] if schema.get("items") else []
    if kind in ("integer", "number"):
        return schema.get("minimum", 0)
    if kind == "boolean":
        return False
    return None if kind == "null" else ""


def _form_field(name, schema, value, required):
    kind = schema.get("type")
    if kind == "file" or schema.get("format") == "binary":
        kind = "file"
    elif kind in ("integer", "number"):
        kind = "number"
    elif kind not in ("array", "boolean"):
        kind = "string"
    row = {"key": name, "type": kind, "enabled": required or value not in ("", None)}
    if kind == "array":
        row.update(value="", values=[_text(v) for v in value] if isinstance(value, list) else [])
    else:
        row["value"] = _text(value)
    return row


def _body_config(doc, content, headers):
    if not content:
        return {"body_mode": "none"}, None
    media_types = {key: key.partition(";")[0].strip().lower() for key in content}
    mime = next((key for key, kind in media_types.items() if kind == "application/json" or kind.endswith("+json")), next(iter(content)))
    kind = media_types[mime]
    media = content[mime]
    schema = doc.schema(media.get("schema", {}))
    value = doc.example(media, schema)
    if value is _MISSING:
        value = _sample(schema)
    if kind in ("multipart/form-data", "application/x-www-form-urlencoded"):
        if not isinstance(value, dict):
            raise ValueError("表单请求体必须定义字段或提供对象示例")
        properties = schema.get("properties", {})
        fields = [
            _form_field(k, properties.get(k, {}), value.get(k), k in schema.get("required", []))
            for k in dict.fromkeys([*properties, *value])
        ]
        mode = "multipart" if kind == "multipart/form-data" else "form"
        return {"body_mode": mode, "form": fields}, None
    headers.append({"key": "Content-Type", "value": mime, "enabled": True})
    if kind == "application/json" or kind.endswith("+json"):
        return {"body_mode": "json", "body_text": json.dumps(value, ensure_ascii=False, indent=2)}, schema
    mode = "xml" if kind.endswith(("/xml", "+xml")) else "text"
    return {"body_mode": mode, "body_text": _text(value)}, None


def _base_url(source, path_item, operation):
    if source.get("swagger") == "2.0":
        host = source.get("host")
        schemes = operation.get("schemes") or source.get("schemes") or []
        origin = ""
        if host:
            origin = (f"{schemes[0]}://" if schemes else "//") + host
        return origin + source.get("basePath", "")
    servers = operation.get("servers") or path_item.get("servers") or source.get("servers")
    if not servers:
        return ""
    server = servers[0]
    url = server["url"]
    for key, variable in server.get("variables", {}).items():
        url = url.replace("{" + key + "}", str(variable["default"]))
    return url


def _operation(doc, path, method, path_item, op):
    name = (op.get("summary") or "").strip() or (op.get("operationId") or "").strip() or f"{method} {path}"
    params, headers, cookies, fields, path_params = [], [], [], [], []
    content = {}
    consumes = op.get("consumes") or doc.source.get("consumes") or []
    definitions = {}
    for raw in [*path_item.get("parameters", []), *op.get("parameters", [])]:
        param, _ = doc.resolve(raw)
        definitions[param["in"], param["name"]] = param
    for (location, key), param in definitions.items():
        if location == "body":
            content = {mime: {"schema": param["schema"]} for mime in consumes or ["application/json"]}
            continue
        media = next(iter(param.get("content", {}).values()), param)
        schema = doc.schema(media.get("schema", media))
        declared = doc.example(media, schema)
        enabled = bool(param.get("required")) or declared is not _MISSING
        value = declared if declared is not _MISSING else (_sample(schema) if enabled else "")
        if location == "path":
            path_params.append({"key": key, "value": _text(declared) if declared is not _MISSING else ""})
            if declared is not _MISSING and value not in ("", None):
                path = path.replace("{" + key + "}", quote(_text(value), safe=""))
        elif location == "formData":
            fields.append(_form_field(key, schema, value, bool(param.get("required"))))
        elif location == "cookie":
            cookies.append((f"{key}={quote(_text(value), safe='')}", enabled))
        elif location in ("query", "header"):
            rows = params if location == "query" else headers
            values = [value]
            if isinstance(value, list):
                if doc.source.get("swagger"):
                    repeated_query = param.get("collectionFormat") == "multi"
                else:
                    repeated_query = param.get("style", "form") == "form" and param.get("explode", True)
                separator = {"ssv": " ", "tsv": "\t", "pipes": "|", "spaceDelimited": " ", "pipeDelimited": "|"}.get(
                    param.get("collectionFormat") or param.get("style"), ","
                )
                values = (value or [""]) if location == "query" and repeated_query else [separator.join(map(_text, value))]
            rows.extend({"key": key, "value": _text(v), "enabled": enabled} for v in values)
        else:
            raise ValueError(f"不支持的参数位置 {location}")
    if cookies:
        for enabled in (True, False):
            entries = [entry for entry, active in cookies if active == enabled]
            if entries:
                headers.append({"key": "Cookie", "value": "; ".join(entries), "enabled": enabled})
    if "requestBody" in op:
        body, _ = doc.resolve(op["requestBody"])
        content = body["content"]
    if fields:
        multipart = "multipart/form-data" in consumes or any(row["type"] == "file" for row in fields)
        body_config, schema = {"body_mode": "multipart" if multipart else "form", "form": fields}, None
    else:
        body_config, schema = _body_config(doc, content, headers)
    base_url = _base_url(doc.source, path_item, op)
    return {
        "name": name, "method": method, "path": path, "url": base_url.rstrip("/") + path,
        "path_params": path_params, "config": {"params": params, "headers": headers, **body_config}, "schema": schema,
    }


def parse_swagger(source, allowed_methods):
    if source.get("swagger") != "2.0" and not str(source.get("openapi", "")).startswith("3."):
        raise ValueError("请选择 Swagger 2.0 或 OpenAPI 3.x 的 JSON 文档")
    paths = source.get("paths")
    if not isinstance(paths, dict):
        raise ValueError("文档缺少有效的 paths 接口列表")
    doc = _Document(source)
    items = []
    for path, raw in paths.items():
        if path.startswith("x-"):
            continue
        if not path.startswith("/"):
            raise ValueError(f"接口路径必须以 / 开头：{path}")
        path_item, _ = doc.resolve(raw)
        for key, operation in path_item.items():
            method = key.upper()
            if method == "TRACE":
                raise ValueError(f"{method} {path}：单接口测试不支持该方法")
            if method not in allowed_methods:
                continue
            try:
                items.append(_operation(doc, path, method, path_item, operation))
            except ValueError as exc:
                raise ValueError(f"{method} {path}：{exc}") from exc
            except (AttributeError, IndexError, KeyError, RecursionError, TypeError) as exc:
                raise ValueError(f"{method} {path}：请求定义格式错误") from exc
    if not items:
        raise ValueError("文档中没有可导入的接口")
    return items
