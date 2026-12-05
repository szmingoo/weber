from __future__ import annotations

import asyncio
import copy
import logging
from datetime import timedelta
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import settings
from app.database import get_db
from app.functional_testing.ai import METHODS
from app.functional_testing.files import CASE_EXTENSIONS, MAX_CASES, export_cases, import_cases, output_case_name
from app.models import FunctionalTestJob, PlatformRoleModuleVisibility, PlatformUser
from app.requirement_review.ai import ReviewError, model_configuration
from app.requirement_review.documents import (DocumentError, EXTENSIONS, MAX_FILE_BYTES, MAX_FILES,
    MAX_TEXT_CHARS, MAX_TOTAL_BYTES, extract_document)
from app.services.document_images import extract_images
from app.services.schedule_timing import shanghai_now
from app.services.platform_modules import has_module

router = APIRouter(prefix="/api/business-tests", tags=["business-tests"])
logger = logging.getLogger(__name__)
_UPLOAD_LIMIT = asyncio.Semaphore(3)
Kind = Literal["generate", "review"]


async def require_business_tests(request: Request, db: AsyncSession = Depends(get_db)):
    if not settings.auth_enabled:
        return "local"
    session = current_user(request)
    account = await db.scalar(select(PlatformUser).where(func.lower(PlatformUser.username) == str((session or {}).get("sub", "")).lower()))
    if account is None or account.auth_version != (session or {}).get("ver", 0):
        raise HTTPException(401, "未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or not has_module(visibility.modules, "/business-tests"):
            raise HTTPException(403, "没有业务测试模块的访问权限")
        requested_kind = request.query_params.get("kind")
        if request.method == "POST" and request.url.path.endswith("/jobs"):
            requested_kind = (await request.form()).get("kind")
        elif request.path_params.get("job_id") is not None:
            try:
                requested_id = int(request.path_params["job_id"])
            except (TypeError, ValueError):
                raise HTTPException(422, "任务编号格式错误") from None
            requested_kind = await db.scalar(select(FunctionalTestJob.kind).where(
                FunctionalTestJob.id == requested_id, FunctionalTestJob.owner_key == f"user:{account.id}"))
        elif request.url.path.endswith(("/template", "/imports/preview")):
            requested_kind = "review"
        path = {"generate": "/business-tests/generation", "review": "/business-tests/review"}.get(requested_kind)
        if path and not has_module(visibility.modules, path):
            raise HTTPException(403, "没有该业务测试子模块的访问权限")
    return f"user:{account.id}"


def summary(row):
    cases = (row.result or {}).get("cases", [])
    return {"id": row.id, "kind": row.kind, "title": row.title, "description": row.description, "files": row.files,
        "status": row.status, "progress": row.progress, "model_name": row.model_name, "error": row.error,
        "cancel_requested": row.cancel_requested, "created_at": row.created_at.isoformat(),
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "case_count": len(cases), "original_count": len(row.input_cases),
        "revised_count": sum(item.get("origin") == "revised" for item in cases),
        "supplement_count": sum(item.get("origin") == "supplement" for item in cases),
        "finding_count": len((row.result or {}).get("findings", []))}


def result_payload(row):
    # Historical rows use the current output contract without rewriting snapshots.
    result = {key: value for key, value in (row.result or {}).items() if key != "coverage_summary"}
    if "cases" in result:
        original_names = {case["id"]: case.get("name", "") for case in row.input_cases}
        revision_in_business = any("修订" in source.get("text", "") for source in row.sources)
        result["cases"] = [{**{key: value for key, value in case.items() if key not in {"rule_ids", "direction"}},
            "name":output_case_name(case, original_names.get(case["id"], ""), revision_in_business=revision_in_business)} for case in result["cases"]]
    if "rules" in result:
        result["rules"] = [{key: value for key, value in rule.items() if key not in {"positive_case_ids", "negative_case_ids", "coverage"}} for rule in result["rules"]]
    if "summary" in result:
        result["summary"] = result["summary"].split(" 正反向规则覆盖", 1)[0]
    return result


async def expire_stale(db, owner):
    now = shanghai_now()
    await db.execute(update(FunctionalTestJob).where(FunctionalTestJob.owner_key == owner, or_(
        (FunctionalTestJob.status == "running") & (FunctionalTestJob.heartbeat_at < now - timedelta(minutes=3)),
        (FunctionalTestJob.status == "queued") & (FunctionalTestJob.created_at < now - timedelta(minutes=30))))
        .values(status="failed", error="处理服务中断或排队超时，请重新处理", finished_at=now))


async def owned(db, owner, job_id, lock=False):
    query = select(FunctionalTestJob).where(FunctionalTestJob.id == job_id, FunctionalTestJob.owner_key == owner)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "任务不存在")
    return row


def xlsx_response(content, name):
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}", "Cache-Control": "no-store"})


@router.get("/capabilities")
async def capabilities(_owner: str = Depends(require_business_tests)):
    try:
        config, _key = await asyncio.to_thread(model_configuration, requires_vision=True)
        ready, model, error = True, config["model"], None
    except ReviewError as exc:
        ready, model, error = False, "", str(exc)
    return {"requirement_extensions": EXTENSIONS, "case_extensions": CASE_EXTENSIONS, "max_files": MAX_FILES,
        "max_file_bytes": MAX_FILE_BYTES, "max_cases": MAX_CASES, "methods": METHODS,
        "model_ready": ready, "model_name": model, "error": error}


@router.get("/template")
async def download_template(_owner: str = Depends(require_business_tests)):
    return xlsx_response(await asyncio.to_thread(export_cases, []), "业务测试用例模板.xlsx")


@router.post("/imports/preview")
async def preview_import(case_file: UploadFile = File(...), _owner: str = Depends(require_business_tests)):
    try:
        async with _UPLOAD_LIMIT:
            metadata, cases, sources = await asyncio.to_thread(import_cases, case_file.filename or "用例", await case_file.read(MAX_FILE_BYTES + 1))
        return {"file": metadata, "case_count": len(cases), "source_count": len(sources), "items": cases[:5]}
    except DocumentError as exc:
        raise HTTPException(422, str(exc)) from None
    finally:
        await case_file.close()


async def enqueue(db, owner, kind, title, description, files, sources, cases, images=None):
    await expire_stale(db, owner)
    row = FunctionalTestJob(owner_key=owner, kind=kind, title=title, description=description, files=files,
        sources=sources, images=images or [], input_cases=cases, status="queued", result={}, progress={"stage": "等待处理", "completed": 0, "total": 0},
        model_name="", cancel_requested=False, created_at=shanghai_now(), heartbeat_at=shanghai_now())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    try:
        from app.workers.celery_app import BUSINESS_AI_QUEUE, publish_task
        from app.workers.functional_testing import functional_test_job
        publish_task(functional_test_job, [row.id], queue=BUSINESS_AI_QUEUE)
    except Exception:
        logger.exception("business test task dispatch failed: %s", row.id)
        row.status, row.error, row.finished_at = "failed", "无法提交任务，请检查后台执行服务", shanghai_now()
        await db.commit()
        raise HTTPException(503, row.error) from None
    return {**summary(row), "result": {}}


@router.post("/jobs", status_code=202)
async def create_job(kind: Kind = Form(...), title: str = Form(default="", max_length=20),
    description: str = Form(default="", max_length=200), files: list[UploadFile] = File(default=[]),
    defect_files: list[UploadFile] = File(default=[]),
    case_file: UploadFile | None = File(default=None), owner: str = Depends(require_business_tests), db: AsyncSession = Depends(get_db)):
    uploads = [*files, *defect_files, *([case_file] if case_file else [])]
    try:
        if not files:
            raise HTTPException(422, "请上传需求文档")
        if len(files) > MAX_FILES:
            raise HTTPException(422, "需求文档仅支持上传一个文件")
        if len(defect_files) > MAX_FILES:
            raise HTTPException(422, "历史缺陷仅支持上传一个文件")
        if not description.strip():
            raise HTTPException(422, "请填写简短需求描述")
        if kind == "review" and case_file is None:
            raise HTTPException(422, "请导入需要评审的用例文件")
        if kind == "generate" and case_file is not None:
            raise HTTPException(422, "用例生成只需上传需求文档")
        try:
            await asyncio.to_thread(model_configuration, requires_vision=True)
        except ReviewError as exc:
            raise HTTPException(503, str(exc)) from None
        await db.rollback()
        metadata, sources, cases, images, total_bytes = [], [], [], [], 0
        async with _UPLOAD_LIMIT:
            if case_file:
                content = await case_file.read(MAX_FILE_BYTES + 1)
                total_bytes += len(content)
                info, cases, _embedded_sources = await asyncio.to_thread(import_cases, case_file.filename or "用例", content)
                metadata.append(info)
                images.extend(await asyncio.to_thread(extract_images, case_file.filename or "用例", content))
            for index, uploaded in enumerate(files, 1):
                content = await uploaded.read(MAX_FILE_BYTES + 1)
                total_bytes += len(content)
                if total_bytes > MAX_TOTAL_BYTES:
                    raise DocumentError("文件合计不能超过 30 MB")
                info, fragments = await asyncio.to_thread(extract_document, uploaded.filename or "未命名", content, f"f{index}")
                metadata.append(info); sources.extend(fragments)
                images.extend(await asyncio.to_thread(extract_images, uploaded.filename or "未命名", content))
            for index, uploaded in enumerate(defect_files, 1):
                content = await uploaded.read(MAX_FILE_BYTES + 1)
                total_bytes += len(content)
                if total_bytes > MAX_TOTAL_BYTES:
                    raise DocumentError("文件合计不能超过 30 MB")
                info, fragments = await asyncio.to_thread(extract_document, uploaded.filename or "历史缺陷", content, f"d{index}")
                info["kind"] = "historical_defect"
                for fragment in fragments:
                    fragment["kind"] = "historical_defect"
                metadata.append(info); sources.extend(fragments)
                images.extend(await asyncio.to_thread(extract_images, uploaded.filename or "历史缺陷", content))
            if sum(len(source["text"]) for source in sources) + len(description) > MAX_TEXT_CHARS:
                raise DocumentError("需求资料合计超过 6 万字，请拆分后处理")
        if description.strip():
            sources.insert(0, {"id": "description", "file_id": "description", "filename": "需求描述", "location": "用户输入", "text": description.strip()})
        if not images and not any(source["text"] for source in sources):
            raise DocumentError("没有提取到文字或图片；请上传包含文字或可识别图片的文档")
        automatic_title = metadata[0]["name"] if metadata else " ".join(description.strip().split())[:80]
        return await enqueue(db, owner, kind, title.strip() or automatic_title, description.strip(), metadata, sources, cases, images)
    except DocumentError as exc:
        raise HTTPException(422, str(exc)) from None
    finally:
        for upload in uploads:
            await upload.close()


@router.get("/jobs")
async def list_jobs(kind: Kind, page: int = Query(default=1, ge=1), page_size: int = Query(default=10, ge=1, le=50),
    owner: str = Depends(require_business_tests), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner); await db.commit()
    where = (FunctionalTestJob.owner_key == owner, FunctionalTestJob.kind == kind)
    total = await db.scalar(select(func.count()).select_from(FunctionalTestJob).where(*where))
    rows = (await db.scalars(select(FunctionalTestJob).where(*where).order_by(FunctionalTestJob.id.desc())
                            .offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [summary(row) for row in rows], "total": total}


@router.get("/jobs/{job_id}")
async def get_job(job_id: int, response: Response, owner: str = Depends(require_business_tests), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner); await db.commit()
    row = await owned(db, owner, job_id)
    response.headers["Cache-Control"] = "no-store"
    return {**summary(row), "result": result_payload(row)}


@router.get("/jobs/{job_id}/export")
async def export_job(job_id: int, owner: str = Depends(require_business_tests), db: AsyncSession = Depends(get_db)):
    row = await owned(db, owner, job_id)
    if row.status != "completed":
        raise HTTPException(409, "任务尚未完整完成，请完成后再导出全量用例")
    cases, result, sources = copy.deepcopy(row.result.get("cases", [])), copy.deepcopy(row.result), copy.deepcopy(row.sources)
    original_cases = copy.deepcopy(row.input_cases)
    name = f"{'生成' if row.kind == 'generate' else '评审'}全量用例-{job_id}.xlsx"
    await db.rollback()
    return xlsx_response(await asyncio.to_thread(export_cases, cases, result, sources, sequential_ids=True, original_cases=original_cases), name)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: int, owner: str = Depends(require_business_tests), db: AsyncSession = Depends(get_db)):
    row = await owned(db, owner, job_id, lock=True)
    if row.status in {"queued", "running"}:
        row.cancel_requested = True
        if row.status == "queued":
            row.status, row.finished_at = "cancelled", shanghai_now()
        await db.commit()
    return {**summary(row), "result": result_payload(row)}


@router.post("/jobs/{job_id}/retry", status_code=202)
async def retry_job(job_id: int, owner: str = Depends(require_business_tests), db: AsyncSession = Depends(get_db)):
    row = await owned(db, owner, job_id)
    if row.status in {"queued", "running"}:
        raise HTTPException(409, "当前任务尚未结束")
    if not row.description.strip():
        raise HTTPException(422, "该任务缺少简短需求描述，请新建任务补充后处理")
    if not any(source.get("file_id", "").startswith("f") and source.get("kind") != "historical_defect" for source in row.sources):
        raise HTTPException(422, "该任务缺少需求文档，请新建任务上传后处理")
    try:
        await asyncio.to_thread(model_configuration, requires_vision=True)
    except ReviewError as exc:
        raise HTTPException(503, str(exc)) from None
    values = (row.kind, row.title, row.description, copy.deepcopy(row.files), copy.deepcopy(row.sources), copy.deepcopy(row.input_cases), copy.deepcopy(row.images or []))
    return await enqueue(db, owner, *values)


@router.delete("/jobs/{job_id}", status_code=204)
async def delete_job(job_id: int, owner: str = Depends(require_business_tests), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner)
    row = await owned(db, owner, job_id, lock=True)
    if row.status in {"queued", "running"}:
        raise HTTPException(409, "请先停止任务，再删除记录")
    await db.delete(row); await db.commit()
