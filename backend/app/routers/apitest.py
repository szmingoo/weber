from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
import json
import re
import time
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.apitest.post_operations import PostOperation, evaluate_post_operations
from app.apitest.pre_operations import PreOperation, execute_pre_operations, pre_operation_budget
from app.apitest.target import normalize_local_target
from app.apitest.variables import request_variables, render_json, render_text
from app.apitest.request_view import request_view
from app.database import get_db
from app.routers.url_lock import acquire, release
from app.services.api_test_concurrency import BUSY_DETAIL
from app.services.case_gen_lock import CasesBusy, cases_lock
from app.services.api_test_file_storage import (
    MAX_API_TEST_FILE_BYTES,
    resolve_api_test_file,
    save_to_staging,
)

router = APIRouter(prefix="/api/apitest", tags=["apitest"])

# 响应体回传上限，超过则截断（二进制走 base64）。
MAX_BODY_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 30.0


class ApiHeader(BaseModel):
    key: str = ""
    value: str = ""
    enabled: bool = True

    @field_validator("key", "value", mode="before")
    @classmethod
    def _to_text(cls, v: object) -> object:
        """params/headers/form 的值在 HTTP 上都按文本处理。

        生成器产出的负向用例会把值写成数字/对象（如「类型错误」写成 12345），
        用例里存的就是这种非字符串；定时巡检直接构造本模型时会校验失败，
        这里统一文本化，避免同一份用例「前端能发、定时巡检必失败」。
        """
        if v is None:
            return ""
        if isinstance(v, str):
            return v
        if isinstance(v, (dict, list)):
            return json.dumps(v, ensure_ascii=False)
        return str(v)


class MultipartFile(BaseModel):
    """multipart/form-data 中的文件字段；支持历史 base64 和已保存文件路径。"""

    name: str
    filename: str
    content_type: str = "application/octet-stream"
    content_b64: str | None = None
    stored_path: str | None = None


class ApiTestFileUpload(BaseModel):
    filename: str
    content_type: str = "application/octet-stream"
    content_b64: str


class ApiTestFileUploadOut(BaseModel):
    filename: str
    content_type: str
    stored_path: str
    size: int


class ApiTestRequest(BaseModel):
    method: str = Field(default="GET")
    url: str
    headers: list[ApiHeader] = Field(default_factory=list)
    params: list[ApiHeader] = Field(default_factory=list)
    body: str | None = None
    body_mode: Literal["none", "json", "text", "xml", "form", "multipart"] | None = None
    timeout: float = Field(default=DEFAULT_TIMEOUT, gt=0, le=600)
    verify_ssl: bool = False
    # 仅当携带文件时使用：multipart 的文本字段与文件字段，由后端按 multipart 字节编码转发
    multipart_fields: list[ApiHeader] = Field(default_factory=list)
    files: list[MultipartFile] = Field(default_factory=list)
    # 执行某条用例时带上所属接口 id，用于「生成/执行」互斥；纯调试时为空
    interface_id: int | None = None
    post_operations: list[PostOperation] = Field(default_factory=list, max_length=200)
    pre_operations: list[PreOperation] = Field(default_factory=list, max_length=200)


class ApiTestResponse(BaseModel):
    ok: bool
    status_code: int | None = None
    reason: str | None = None
    elapsed_ms: int | None = None
    size: int = 0
    truncated: bool = False
    content_type: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    body: str | None = None
    body_base64: str | None = None
    is_binary: bool = False
    error: str | None = None
    post_operation_results: list[dict] = Field(default_factory=list)
    variables: dict = Field(default_factory=dict)
    post_operations_passed: bool | None = None
    pre_operation_results: list[dict] = Field(default_factory=list)
    pre_operations_passed: bool | None = None
    request: dict | None = None


async def require_database_operations_access(payload: ApiTestRequest, request: Request, db: AsyncSession = Depends(get_db)) -> None:
    if any(item.enabled and item.type == "database" for item in payload.pre_operations) or any(item.enabled and (item.type == "database" or item.source == "database") for item in payload.post_operations):
        from app.routers.project_config import require_project_config
        await require_project_config(request, db)
        await db.rollback()


def _clean_pairs(pairs: list[ApiHeader]) -> list[tuple[str, str]]:
    return [(item.key, item.value) for item in pairs if item.enabled and item.key.strip()]


def _resolve_dynamic_payload(payload: ApiTestRequest) -> tuple[ApiTestRequest, dict]:
    context = request_variables()
    result = payload.model_copy(deep=True)
    result.url = render_text(result.url, context, dynamic_only=True)
    for pairs in (result.params, result.headers, result.multipart_fields):
        for item in pairs:
            if item.enabled:
                item.key = render_text(item.key, context, dynamic_only=True)
                item.value = render_text(item.value, context, dynamic_only=True)
    if result.body is not None:
        content_type = next((item.value.lower() for item in result.headers if item.enabled and item.key.lower() == "content-type"), "")
        mode = result.body_mode
        if mode == "form" or (mode is None and "application/x-www-form-urlencoded" in content_type):
            result.body = urlencode([(render_text(key, context, dynamic_only=True), render_text(value, context, dynamic_only=True))
                                     for key, value in parse_qsl(result.body, keep_blank_values=True)])
        elif mode == "json" or (mode is None and ("application/json" in content_type or "+json" in content_type)):
            result.body = render_json(result.body, context, dynamic_only=True)
        else:
            result.body = render_text(result.body, context, dynamic_only=True)
    return result, context


def _safe_multipart_header(value: str) -> str:
    return value.replace("\r", "").replace("\n", "").replace('"', "_")


def _parse_filename(content_disposition: str | None) -> str | None:
    """从 Content-Disposition 解析下载文件名（兼容 filename 与 RFC5987 filename*）。"""
    if not content_disposition:
        return None
    m = re.search(r"filename\*\s*=\s*([^;]+)", content_disposition, re.I)
    if m:
        raw = m.group(1).strip().strip('"')
        # RFC5987: charset'lang'percent-encoded
        if "''" in raw:
            raw = raw.split("''", 1)[1]
        try:
            from urllib.parse import unquote

            return unquote(raw)
        except Exception:  # noqa: BLE001
            return raw
    m = re.search(r'filename\s*=\s*"([^"]*)"', content_disposition, re.I)
    if m:
        return m.group(1)
    m = re.search(r"filename\s*=\s*([^;]+)", content_disposition, re.I)
    if m:
        return m.group(1).strip().strip('"')
    return None


@router.post("/files", response_model=ApiTestFileUploadOut)
async def upload_api_test_file(payload: ApiTestFileUpload) -> ApiTestFileUploadOut:
    """上传文件到暂存区。

    文件先落在 staging/，只有在写进某个用例的 config 之后才会由后端转正到该用例
    专属目录（见 interfaces.py 的 _settle_case_files），未被引用者由每日回收任务清掉。
    """
    content_type = payload.content_type
    if not re.fullmatch(r"[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+", content_type or ""):
        content_type = "application/octet-stream"
    try:
        stored_path, size = save_to_staging(payload.filename, payload.content_b64)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ApiTestFileUploadOut(
        filename=payload.filename.replace("\\", "/").rsplit("/", 1)[-1] or "uploaded-file",
        content_type=content_type,
        stored_path=stored_path,
        size=size,
    )


def _client(payload: ApiTestRequest) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        verify=payload.verify_ssl,
        timeout=httpx.Timeout(payload.timeout),
        follow_redirects=False,
    )


_SELF_HOSTS = {"host.docker.internal", "frontend", "backend"}
_SELF_PORTS = {5173, 8000}


def _is_platform_target(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and parts.hostname in _SELF_HOSTS and parts.port in _SELF_PORTS


def _inject_platform_cookie(url: str, kwargs: dict, request: Request) -> dict:
    """测试平台自身接口时带上当前浏览器会话，避免误报未登录。"""
    if not _is_platform_target(url):
        return kwargs
    session = request.cookies.get("autotest_session")
    if not session:
        return kwargs
    headers = dict(kwargs.get("headers") or {})
    if any(key.lower() == "cookie" for key in headers):
        return kwargs
    headers["Cookie"] = f"autotest_session={session}"
    kwargs["headers"] = headers
    return kwargs


def _request_kwargs(payload: ApiTestRequest) -> tuple[str, dict]:
    """返回 (method, kwargs)；携带文件时由后端按 multipart 编码（含二进制字节）。"""
    method = payload.method.upper().strip() or "GET"
    headers = {key: value for key, value in _clean_pairs(payload.headers)}
    params = _clean_pairs(payload.params)
    kwargs: dict = {"params": params or None}

    if payload.files:
        # 手动构建 multipart（含二进制文件字节），规避 AsyncClient 不支持 files= 的问题
        import uuid

        boundary = f"----APITest{uuid.uuid4().hex}"
        crlf = b"\r\n"
        buf = bytearray()
        for k, v in _clean_pairs(payload.multipart_fields):
            buf += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n".encode("utf-8")
            buf += v.encode("utf-8")
            buf += crlf
        for f in payload.files:
            if f.stored_path:
                try:
                    path = resolve_api_test_file(f.stored_path)
                    data = path.read_bytes()
                except (OSError, ValueError) as exc:
                    raise HTTPException(status_code=400, detail=f"无法读取已保存文件 {f.filename}: {exc}") from exc
                if len(data) > MAX_API_TEST_FILE_BYTES:
                    raise HTTPException(
                        status_code=400,
                        detail=f"已保存文件不能超过 {MAX_API_TEST_FILE_BYTES // (1024 * 1024)} MB",
                    )
            elif f.content_b64:
                try:
                    data = base64.b64decode(f.content_b64, validate=True)
                except (ValueError, binascii.Error) as exc:
                    raise HTTPException(status_code=400, detail=f"文件内容编码无效: {f.filename}") from exc
            else:
                raise HTTPException(status_code=400, detail=f"文件没有可用内容: {f.filename}")
            buf += (
                f"--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"{_safe_multipart_header(f.name)}\"; "
                f"filename=\"{_safe_multipart_header(f.filename)}\"\r\n"
                f"Content-Type: {_safe_multipart_header(f.content_type or 'application/octet-stream')}\r\n\r\n"
            ).encode("utf-8")
            buf += data
            buf += crlf
        buf += f"--{boundary}--\r\n".encode("utf-8")
        headers = {key: value for key, value in headers.items() if key.lower() != "content-type"}
        headers["content-type"] = f"multipart/form-data; boundary={boundary}"
        kwargs.update(headers=headers or None, content=bytes(buf))
        return method, kwargs

    body_bytes: bytes | None = None
    if payload.body is not None and method not in ("GET", "HEAD"):
        body_bytes = payload.body.encode("utf-8")
    kwargs.update(headers=headers or None, content=body_bytes)
    return method, kwargs


def _is_sse_request(payload: ApiTestRequest) -> bool:
    """按请求头识别 SSE：Accept 或 Content-Type 含 text/event-stream。"""
    return any(
        item.enabled
        and item.key.strip().lower() in {"accept", "content-type"}
        and "text/event-stream" in item.value.lower()
        for item in payload.headers
    )


def _sse_line(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def _print_sse_body(text: str) -> None:
    """长连接边收边打到进程日志，不等到流结束才看得到响应体。"""
    if text:
        print(text, end="", flush=True)


async def _iter_sse(
    payload: ApiTestRequest,
    method: str,
    kwargs: dict,
    url: str,
    cm: object | None,
    url_token: str | None,
    request: Request,
) -> AsyncIterator[bytes]:
    """把上游 SSE 转成按行 JSON：meta / chunk / done。调用方负责已经拿到的锁。"""
    release_cm = cm
    prerequisites = {}
    actual_request = None
    try:
        prerequisites = await asyncio.to_thread(execute_pre_operations, payload.pre_operations)
        prerequisites.pop("cancelled", None)
        if prerequisites["pre_operations_passed"] is False:
            yield _sse_line({"event": "error", "ok": False, "error": "前置操作失败，未发送请求", **prerequisites})
            return
        yield _sse_line({"event": "pre_operations", **prerequisites})
        payload, context = _resolve_dynamic_payload(payload)
        payload.url = normalize_local_target(payload.url)
        method, kwargs = _request_kwargs(payload)
        kwargs = _inject_platform_cookie(payload.url, kwargs, request)
        actual_request = request_view(payload)
        request_url = payload.url.strip()
        started = time.perf_counter()
        size = 0
        truncated = False
        sse_read_timeout = False
        needs_newline = False
        body_parts: list[str] = []
        async with _client(payload) as client:
            async with client.stream(method, request_url, **kwargs) as response:
                content_type = response.headers.get("content-type")
                print(
                    f"[apitest sse] status={response.status_code} content-type={content_type}",
                    flush=True,
                )
                yield _sse_line(
                    {
                        "event": "meta",
                        "ok": True,
                        "status_code": response.status_code,
                        "reason": response.reason_phrase,
                        "content_type": content_type,
                        "headers": dict(response.headers),
                        "request": actual_request,
                    }
                )
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                try:
                    async for chunk in response.aiter_bytes():
                        remaining = MAX_BODY_BYTES - size
                        if len(chunk) > remaining:
                            chunk = chunk[:remaining]
                            truncated = True
                        size += len(chunk)
                        text = decoder.decode(chunk)
                        if text:
                            body_parts.append(text)
                            _print_sse_body(text)
                            needs_newline = not text.endswith("\n")
                            yield _sse_line({"event": "chunk", "text": text})
                        if truncated:
                            break
                except httpx.ReadTimeout:
                    sse_read_timeout = True
                tail = decoder.decode(b"", final=True)
                if tail:
                    body_parts.append(tail)
                    _print_sse_body(tail)
                    needs_newline = not tail.endswith("\n")
                    yield _sse_line({"event": "chunk", "text": tail})
                if needs_newline:
                    print(flush=True)
                yield _sse_line(
                    {
                        "event": "done",
                        "ok": True,
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                        "size": size,
                        "truncated": truncated,
                        "error": "SSE 读取超时，已返回已收到的事件" if sse_read_timeout else None,
                        **prerequisites,
                        "request": actual_request,
                        **(await asyncio.to_thread(
                            evaluate_post_operations, payload.post_operations, response.status_code, "".join(body_parts),
                            dict(response.headers), truncated=truncated or sse_read_timeout, initial_variables=context,
                        )),
                    }
                )
    except Exception as exc:  # noqa: BLE001 - 连通性错误也走同一条流，前端才能结束 loading
        yield _sse_line(
            {"event": "error", "ok": False, "error": f"{type(exc).__name__}: {exc}", "request": actual_request, **prerequisites}
        )
    finally:
        if release_cm is not None:
            release_cm.__exit__(None, None, None)  # type: ignore[attr-defined]
        await release(url, url_token)


@router.post("/send", response_model=None, dependencies=[Depends(require_database_operations_access)])
async def send_api_test(
    payload: ApiTestRequest,
    request: Request,
) -> ApiTestResponse | StreamingResponse:
    payload.url = normalize_local_target(payload.url)
    method, kwargs = _request_kwargs(payload)
    kwargs = _inject_platform_cookie(payload.url, kwargs, request)
    url = payload.url.strip()
    database_steps = sum(item.enabled and (item.type == "database" or item.source == "database") for item in payload.post_operations)
    lock_ttl = max(120, int(payload.timeout + pre_operation_budget(payload.pre_operations)) + database_steps * 20 + 30)

    # 执行用例时拿接口用例锁（与生成/增删用例/删接口互斥）；纯调试不加
    cm = None
    if payload.interface_id is not None:
        cm = cases_lock(payload.interface_id, "执行用例", ttl=lock_ttl)
        try:
            cm.__enter__()
        except CasesBusy:
            return ApiTestResponse(ok=False, error=BUSY_DETAIL)

    # 同一 URL 互斥：已被压测/调试占用则拒绝（Redis 锁带 TTL，崩溃可自动恢复）
    url_token, busy = await acquire(url, "debug", ttl=lock_ttl)
    if busy:
        if cm is not None:
            cm.__exit__(None, None, None)
        return ApiTestResponse(ok=False, error=BUSY_DETAIL)

    # SSE 是长连接。整段读完再返回的话，响应体要等上游关掉才出现。
    # 锁交给流式生成器，在读完或客户端断开时释放。
    if _is_sse_request(payload):
        return StreamingResponse(
            _iter_sse(payload, method, kwargs, url, cm, url_token, request),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    try:
        prerequisites = await asyncio.to_thread(execute_pre_operations, payload.pre_operations)
        prerequisites.pop("cancelled", None)
        if prerequisites["pre_operations_passed"] is False:
            return ApiTestResponse(ok=False, error="前置操作失败，未发送请求", **prerequisites)
        started = time.perf_counter()
        actual_request = None
        try:
            payload, context = _resolve_dynamic_payload(payload)
            payload.url = normalize_local_target(payload.url)
            method, kwargs = _request_kwargs(payload)
            kwargs = _inject_platform_cookie(payload.url, kwargs, request)
            actual_request = request_view(payload)
            async with _client(payload) as client:
                response = await client.request(method, payload.url.strip(), **kwargs)
                raw = response.content
                response_content_type = response.headers.get("content-type")
                response_headers = dict(response.headers)
                response_status = response.status_code
                response_reason = response.reason_phrase
        except Exception as exc:  # noqa: BLE001 - 统一把连通性错误返回给前端展示
            return ApiTestResponse(ok=False, error=f"{type(exc).__name__}: {exc}", request=actual_request, **prerequisites)

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        size = len(raw)
        truncated = size > MAX_BODY_BYTES
        payload_bytes = raw[:MAX_BODY_BYTES]

        text: str | None = None
        body_base64: str | None = None
        is_binary = False
        # 解码顺序：utf-8（绝大多数）→ gb18030（兼容 gbk，中文接口常见）→ 自动检测兜底，避免中文乱码
        for enc in ("utf-8", "gb18030"):
            try:
                text = payload_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                text = None
        if text is None:
            try:
                from charset_normalizer import from_bytes

                best = from_bytes(payload_bytes).best()
                enc = best.encoding if best is not None else None
                if enc:
                    text = payload_bytes.decode(enc)
            except Exception:  # noqa: BLE001
                text = None
        if text is None:
            is_binary = True
            body_base64 = base64.b64encode(payload_bytes).decode("ascii")

        return ApiTestResponse(
            ok=True,
            status_code=response_status,
            reason=response_reason,
            elapsed_ms=elapsed_ms,
            size=size,
            truncated=truncated,
            content_type=response_content_type,
            headers=response_headers,
            body=text,
            body_base64=body_base64,
            is_binary=is_binary,
            error=None,
            request=actual_request,
            **prerequisites,
            **(await asyncio.to_thread(
                evaluate_post_operations, payload.post_operations, response_status, text, response_headers, truncated=truncated, initial_variables=context,
            )),
        )
    finally:
        if cm is not None:
            cm.__exit__(None, None, None)
        await release(url, url_token)


@router.post("/download", dependencies=[Depends(require_database_operations_access)])
async def download_api_test(payload: ApiTestRequest, request: Request):
    """下载接口二进制响应：原样转发（不截断），浏览器直接落盘。"""
    payload.url = normalize_local_target(payload.url)
    method, kwargs = _request_kwargs(payload)
    kwargs = _inject_platform_cookie(payload.url, kwargs, request)
    url = payload.url.strip()
    url_ttl = max(120, int(payload.timeout + pre_operation_budget(payload.pre_operations)) + 30)
    cm = None
    if payload.interface_id is not None:
        cm = cases_lock(payload.interface_id, "执行用例", ttl=url_ttl)
        try:
            cm.__enter__()
        except CasesBusy:
            return JSONResponse({"ok": False, "error": BUSY_DETAIL}, status_code=409)
    url_token, busy = await acquire(url, "debug", ttl=url_ttl)
    if busy:
        if cm is not None:
            cm.__exit__(None, None, None)
        return JSONResponse({"ok": False, "error": BUSY_DETAIL}, status_code=503)
    try:
        prerequisites = await asyncio.to_thread(execute_pre_operations, payload.pre_operations)
        if prerequisites["pre_operations_passed"] is False:
            return JSONResponse({"ok": False, "error": "前置操作失败，未发送请求", **prerequisites}, status_code=422)
        try:
            payload, _context = _resolve_dynamic_payload(payload)
            payload.url = normalize_local_target(payload.url)
            method, kwargs = _request_kwargs(payload)
            kwargs = _inject_platform_cookie(payload.url, kwargs, request)
            async with _client(payload) as client:
                response = await client.request(method, payload.url.strip(), **kwargs)
                raw = response.content
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=502)

        filename = _parse_filename(response.headers.get("content-disposition"))
        headers_out: dict[str, str] = {}
        ct = response.headers.get("content-type")
        if ct:
            headers_out["content-type"] = ct
        if filename:
            # 非 ASCII 走百分号编码（HTTP 头仅允许 latin-1），前端再 decodeURIComponent
            from urllib.parse import quote

            quoted = quote(filename)
            headers_out["x-filename"] = quoted
            headers_out["content-disposition"] = (
                f"attachment; filename=\"{quoted}\"; filename*=UTF-8''{quoted}"
            )
        return StreamingResponse(iter([raw]), status_code=response.status_code, headers=headers_out)
    finally:
        if cm is not None:
            cm.__exit__(None, None, None)
        await release(url, url_token)


# ---------- 接口自动化定时巡检结果 ----------
from app.models import ApiCaseRun  # noqa: E402


class ApiCaseRunListItem(BaseModel):
    id: int
    ran_at: datetime | None = None
    total: int = 0
    passed: int = 0
    failed: int = 0


class ApiCaseRunListOut(BaseModel):
    items: list[ApiCaseRunListItem]
    total: int


class ApiCaseRunDetailOut(BaseModel):
    id: int
    ran_at: datetime | None = None
    total: int = 0
    passed: int = 0
    failed: int = 0
    detail: list = Field(default_factory=list)


@router.post("/case-runs/all", status_code=202)
async def start_all_case_run():
    from app.services.api_case_jobs import start_job
    from app.services.api_case_runner import CasesRunBusy

    try:
        return await asyncio.to_thread(start_job)
    except CasesRunBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="无法创建执行任务，请检查队列服务") from exc


@router.get("/case-runs/all/latest")
async def get_latest_all_case_run():
    from app.services.api_case_jobs import latest_job

    return await asyncio.to_thread(latest_job)


@router.get("/case-runs/all/{job_id}")
async def get_all_case_run(job_id: str):
    from app.services.api_case_jobs import get_job

    state = await asyncio.to_thread(get_job, job_id)
    if state is None:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return state


@router.get("/runs", response_model=ApiCaseRunListOut)
async def list_case_runs(
    page: int = 1,
    page_size: int = 20,
    schedule_id: int | None = None,
    db: AsyncSession = Depends(get_db),
):
    where = [ApiCaseRun.schedule_id == schedule_id] if schedule_id is not None else []
    total = await db.scalar(select(func.count()).select_from(ApiCaseRun).where(*where)) or 0
    rows = (
        await db.execute(
            select(ApiCaseRun)
            .where(*where)
            .order_by(ApiCaseRun.ran_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return ApiCaseRunListOut(
        items=[
            ApiCaseRunListItem(id=r.id, ran_at=r.ran_at, total=r.total, passed=r.passed, failed=r.failed)
            for r in rows
        ],
        total=int(total),
    )


@router.get("/runs/{run_id}", response_model=ApiCaseRunDetailOut)
async def get_case_run(run_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.get(ApiCaseRun, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="记录不存在")
    return ApiCaseRunDetailOut(
        id=row.id, ran_at=row.ran_at, total=row.total, passed=row.passed, failed=row.failed, detail=row.detail or []
    )


@router.post("/runs", response_model=ApiCaseRunDetailOut)
async def run_cases_now(
    interface_id: int | None = Query(default=None, ge=1),
    db: AsyncSession = Depends(get_db),
) -> ApiCaseRunDetailOut:
    """手动触发一次用例执行并落库。指定 interface_id 时只跑该接口的用例。"""
    from app.services.api_case_runner import CasesRunBusy, run_all_api_cases

    try:
        stats = await asyncio.to_thread(run_all_api_cases, None, interface_id)
    except CasesRunBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    row = await db.get(ApiCaseRun, int(stats["id"]))
    if row is None:
        raise HTTPException(status_code=404, detail="记录不存在")
    return ApiCaseRunDetailOut(
        id=row.id,
        ran_at=row.ran_at,
        total=row.total,
        passed=row.passed,
        failed=row.failed,
        detail=row.detail or [],
    )
