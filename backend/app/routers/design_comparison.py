from __future__ import annotations

import asyncio
import copy
from datetime import timedelta
import logging
import re
import secrets
import shutil

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import settings
from app.database import get_db
from app.models import BusinessAutomationCase, BusinessAutomationRun, DesignComparison, PlatformRoleModuleVisibility, PlatformUser
from app.business_automation.steps import parse_script, StepError
from app.services.design_comparison import (ComparisonError, LIMITATION, MAX_IMAGE_BYTES, SCOPE, artifact_dir,
                                           comparison_model, figma_token, parse_figma_url, render_report)
from app.services.platform_modules import has_module
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/design-comparisons", tags=["design-comparisons"])


class CaptureTarget(BaseModel):
    figma_url: str = Field(min_length=1, max_length=2048)
    root_selector: str = Field(default="body", min_length=1, max_length=500)
    bindings: dict[str, str] = Field(default_factory=dict, max_length=100)
    auto_ignore_dynamic: bool = True
    dynamic_selectors: list[str] = Field(default_factory=list, max_length=50)


class AutomationInput(BaseModel):
    task_id: int = Field(gt=0)
    revision: str = Field(min_length=64, max_length=64)
    targets: list[CaptureTarget] = Field(min_length=1, max_length=1)
    tolerance: float = Field(default=1, ge=0, le=5)


class BindingsInput(BaseModel):
    page_index: int = Field(ge=0)
    bindings: dict[str, str] = Field(max_length=100)


async def require_comparison(request: Request, db: AsyncSession = Depends(get_db)):
    if not settings.auth_enabled:
        return "local"
    session = current_user(request) or {}
    account = await db.scalar(select(PlatformUser).where(func.lower(PlatformUser.username) == str(session.get("sub", "")).lower()))
    if account is None or account.auth_version != session.get("ver", 0):
        raise HTTPException(401, "未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or not has_module(visibility.modules, "/design-comparison"):
            raise HTTPException(403, "没有UI对比测试模块的访问权限")
    return f"user:{account.id}"


async def require_both(request: Request, owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    from app.routers.business_automation import require_automation
    await require_automation(request, db)
    return owner


def summary(row):
    return {"id": row.id, "figma_url": row.figma_url, "image_name": row.image_name, "status": row.status,
            "progress": row.progress, "design": {k: v for k, v in row.design.items() if k != "nodes"},
            "screenshot": row.screenshot, "model_name": row.model_name, "error": row.error,
            "created_at": row.created_at.isoformat(), "finished_at": row.finished_at.isoformat() if row.finished_at else None,
            "issue_count": len(row.result.get("issues", [])), "counts": row.result.get("counts", {}),
            "automation": row.automation or {}, "page_count": len(row.pages or [])}


async def expire_stale(db, owner):
    now = shanghai_now()
    expired = (await db.execute(update(DesignComparison).where(DesignComparison.owner_key == owner, or_(
        (DesignComparison.status == "queued") & (DesignComparison.heartbeat_at < now - timedelta(minutes=30)),
        (DesignComparison.status == "running") & (DesignComparison.heartbeat_at < now - timedelta(minutes=3))))
        .values(status="failed", error="对比服务中断或排队超时，请重新提交", progress="对比失败", finished_at=now).returning(DesignComparison.automation))).scalars().all()
    run_ids = [config["run_id"] for config in expired if config and config.get("run_id")]
    if run_ids:
        await db.execute(update(BusinessAutomationRun).where(BusinessAutomationRun.id.in_(run_ids), BusinessAutomationRun.owner_key == owner,
                         BusinessAutomationRun.status.in_(["queued", "running"])).values(status="failed", error="关联 UI 对比已中断，请重新提交", finished_at=now))


async def owned_row(db, owner, comparison_id):
    row = await db.scalar(select(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.owner_key == owner))
    if row is None:
        raise HTTPException(404, "对比记录不存在")
    return row


@router.get("/capabilities")
async def capabilities(request: Request, _owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    errors, model_name = [], ""
    try:
        await asyncio.to_thread(figma_token)
    except ComparisonError as exc:
        errors.append(str(exc))
    figma_ready = not errors
    try:
        config, _ = await asyncio.to_thread(comparison_model)
        model_name = str(config["model"])
    except (ComparisonError, RuntimeError, SQLAlchemyError) as exc:
        errors.append(str(exc) if isinstance(exc, ComparisonError) else "无法读取模型配置，请联系管理员检查基础设置")
    try:
        from app.routers.business_automation import require_automation
        await require_automation(request, db)
        automation_allowed = True
    except HTTPException:
        automation_allowed = False
    return {"ready": figma_ready and automation_allowed, "figma_ready": figma_ready, "model_ready": bool(model_name), "automation_allowed": automation_allowed,
            "errors": errors, "model_name": model_name, "max_image_bytes": MAX_IMAGE_BYTES,
            "scope": SCOPE, "excluded": [], "limitation": LIMITATION}


@router.get("/automation/tasks")
async def automation_tasks(keyword: str = Query("", max_length=80), page: int = Query(1, ge=1),
                           owner=Depends(require_both), db: AsyncSession = Depends(get_db)):
    from app.services.design_automation import case_info, script_revision
    filters = [BusinessAutomationCase.owner_key == owner, BusinessAutomationCase.is_draft.is_(False)]
    if keyword.strip():
        filters.append(BusinessAutomationCase.title.ilike(f"%{keyword.strip()}%"))
    rows = (await db.scalars(select(BusinessAutomationCase).where(*filters).order_by(BusinessAutomationCase.id.desc()).offset((page - 1) * 50).limit(50))).all()
    items = []
    for case in rows:
        reason = ""
        try:
            info = case_info(case)
        except StepError:
            info = {"id": case.id, "title": case.title, "revision": script_revision(case.script or ""), "steps": []}
            reason = "请先录制并保存有效的任务脚本"
        if case.record_status == "recording":
            reason = "录制中，请结束录制后再选择"
        items.append({**info, "ready": not bool(reason), "unavailable_reason": reason, "record_status": case.record_status})
    return {"items": items}


@router.get("/automation/tasks/{case_id}")
async def automation_task(case_id: int, owner=Depends(require_both), db: AsyncSession = Depends(get_db)):
    from app.services.design_automation import case_info
    case = await db.scalar(select(BusinessAutomationCase).where(
        BusinessAutomationCase.id == case_id, BusinessAutomationCase.owner_key == owner,
        BusinessAutomationCase.is_draft.is_(False),
    ))
    if case is None:
        raise HTTPException(404, "自动化任务不存在")
    if case.record_status == "recording":
        raise HTTPException(409, "请先结束自动化任务录制")
    try:
        return case_info(case)
    except StepError as exc:
        raise HTTPException(422, str(exc)) from None


def validate_bindings(bindings):
    if any(not key or len(key) > 100 or not value.strip() or len(value) > 500 for key, value in bindings.items()):
        raise HTTPException(422, "节点映射需要有效的 Figma 节点 ID 和 CSS 选择器（最长 500 字符）")


def detail(row):
    from app.services.design_automation import page_view
    return {**summary(row), "result": row.result, "pages": [page_view(page) for page in row.pages or []]}


@router.post("/automation", status_code=201)
async def create_automation(payload: AutomationInput, owner=Depends(require_both), db: AsyncSession = Depends(get_db)):
    from app.services.design_automation import safe_step_name, script_revision
    case = await db.scalar(select(BusinessAutomationCase).where(
        BusinessAutomationCase.id == payload.task_id, BusinessAutomationCase.owner_key == owner,
        BusinessAutomationCase.is_draft.is_(False),
    ).with_for_update())
    if case is None:
        raise HTTPException(404, "自动化任务不存在")
    if case.record_status == "recording" or script_revision(case.script) != payload.revision:
        raise HTTPException(409, "自动化任务已更新或仍在录制，请重新选择任务")
    try:
        steps = parse_script(case.script)
        targets = []
        for target in payload.targets:
            parsed = parse_figma_url(target.figma_url)
            validate_bindings(target.bindings)
            if any(not selector.strip() or len(selector) > 500 for selector in target.dynamic_selectors):
                raise HTTPException(422, "动态区域每条 CSS 选择器需为 1–500 字符")
            if not target.root_selector.strip():
                raise HTTPException(422, "请填写有效的截图区域 CSS 选择器")
            targets.append({**target.model_dump(), "root_selector": target.root_selector.strip(), "figma_url": parsed.url,
                            "step_index": len(steps), "step_name": safe_step_name(steps[-1])})
    except (ComparisonError, StepError) as exc:
        raise HTTPException(422, str(exc)) from None
    now, key = shanghai_now(), secrets.token_hex(16)
    directory = artifact_dir(key)
    row = DesignComparison(owner_key=owner, artifact_key=key, figma_url=targets[0]["figma_url"], file_key=parse_figma_url(targets[0]["figma_url"]).file_key,
                           node_id=parse_figma_url(targets[0]["figma_url"]).node_id, image_name=case.title, status="draft", progress="配置已保存，待获取截图",
                           design={}, screenshot={"source": "automation", "ready": False}, result={}, pages=[], model_name="DOM 优先", created_at=now, heartbeat_at=now)
    created_directory = False
    try:
        row.automation = {"case_id": case.id, "case_title": case.title, "revision": payload.revision, "run_id": None,
                          "capture_mode": "task_end", "workflow": "manual", "stage": "", "targets": targets, "tolerance": payload.tolerance}
        directory.mkdir(parents=True, exist_ok=False)
        created_directory = True
        db.add(row)
        await db.commit()
    except Exception as exc:
        await db.rollback()
        if created_directory:
            await asyncio.to_thread(shutil.rmtree, directory, True)
        if isinstance(exc, IntegrityError):
            raise HTTPException(409, "已有自动化回放或 UI 对比正在执行，请等待结束") from None
        raise
    return detail(row)


async def enqueue_stage(db, row, stage, run=None):
    now = shanghai_now()
    config = copy.deepcopy(row.automation)
    config.update(workflow="manual", stage=stage, operation_id=secrets.token_hex(16))
    try:
        if run:
            db.add(run)
            await db.flush()
            config["run_id"] = run.id
        row.automation, row.status, row.error = config, "queued", None
        row.progress = {"design": "等待读取 Figma 设计稿", "capture": "等待执行自动化并获取截图", "compare": "等待分析 UI 差异"}[stage]
        row.heartbeat_at, row.finished_at = now, None
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "已有 UI 对比或自动化任务正在执行，请稍后重试") from None
    try:
        from app.workers.celery_app import BUSINESS_AI_QUEUE, publish_task
        from app.workers.design_comparison import design_comparison_job
        await asyncio.to_thread(publish_task, design_comparison_job, [row.id, config["operation_id"]], queue=BUSINESS_AI_QUEUE)
    except Exception:
        logger.exception("Unable to enqueue UI %s for %s", stage, row.id)
        row.status, row.error, row.finished_at = "failed", "无法提交执行任务，请检查执行服务后重试", shanghai_now()
        if run:
            run.status, run.error, run.finished_at = "failed", row.error, row.finished_at
        await db.commit()
        raise HTTPException(503, row.error) from None
    return detail(row)


async def editable_row(db, owner, comparison_id):
    await expire_stale(db, owner)
    row = await db.scalar(select(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.owner_key == owner).with_for_update())
    if row is None:
        raise HTTPException(404, "对比记录不存在")
    if row.status in {"queued", "running"}:
        raise HTTPException(409, "当前操作正在执行，请等待完成")
    if not row.automation:
        raise HTTPException(409, "历史记录仅支持查看，请新建对比")
    return row


@router.post("/{comparison_id}/prepare", status_code=202)
async def prepare_design(comparison_id: int, owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    row = await owned_row(db, owner, comparison_id)
    if row.design.get("width") and (artifact_dir(row.artifact_key) / "design-0.png").is_file():
        return detail(row)
    if row.status in {"queued", "running"} and row.automation.get("stage") == "design":
        return detail(row)
    row = await editable_row(db, owner, comparison_id)
    try:
        await asyncio.to_thread(figma_token)
    except ComparisonError as exc:
        raise HTTPException(503, str(exc)) from None
    return await enqueue_stage(db, row, "design")


@router.post("/{comparison_id}/capture", status_code=202)
async def capture_screenshot(comparison_id: int, owner=Depends(require_both), db: AsyncSession = Depends(get_db)):
    from app.routers.business_automation import _expire
    from app.services.design_automation import safe_step_name, script_revision
    row = await editable_row(db, owner, comparison_id)
    if not row.pages or not row.design.get("width"):
        raise HTTPException(409, "请先读取 Figma 设计稿")
    case = await db.scalar(select(BusinessAutomationCase).where(BusinessAutomationCase.id == row.automation.get("case_id"), BusinessAutomationCase.owner_key == owner).with_for_update())
    if case is None:
        raise HTTPException(404, "关联自动化任务不存在，请新建对比并选择任务")
    if case.record_status == "recording" or script_revision(case.script) != row.automation.get("revision"):
        raise HTTPException(409, "自动化任务已更新或正在录制，请新建对比以使用最新任务")
    try:
        steps = [{**step, "index": i, "name": safe_step_name(step), "status": "pending"} for i, step in enumerate(parse_script(case.script), 1)]
    except StepError as exc:
        raise HTTPException(422, str(exc)) from None
    await _expire(db, owner)
    run = BusinessAutomationRun(owner_key=owner, case_id=case.id, title=case.title, steps_text="UI 对比 · 手动获取截图", script=case.script,
                                status="queued", steps=steps, created_at=shanghai_now(), heartbeat_at=shanghai_now())
    pages = copy.deepcopy(row.pages)
    for page in pages:
        page.pop("dom", None)
        page.pop("visual_result", None)
        page.update(result={}, screenshot={"source": "automation", "ready": False}, status="pending")
    row.pages, row.screenshot, row.result = pages, pages[0]["screenshot"], {}
    return await enqueue_stage(db, row, "capture", run)


@router.post("/{comparison_id}/compare", status_code=202)
async def start_comparison(comparison_id: int, owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    row = await editable_row(db, owner, comparison_id)
    if not row.pages or not row.pages[0].get("dom") or not row.pages[0].get("screenshot", {}).get("ready"):
        raise HTTPException(409, "请先获取截图，再开始对比")
    if not all((artifact_dir(row.artifact_key) / name).is_file() for name in ("design-0.png", "screenshot-0.png")):
        raise HTTPException(410, "对比图片已不可用，请重新获取截图")
    # Only analyse immutable saved evidence; this action never starts a browser.
    pages = copy.deepcopy(row.pages)
    for page in pages:
        page.pop("visual_result", None)
        page.update(result={}, status="captured")
    row.pages, row.result = pages, {}
    return await enqueue_stage(db, row, "compare")


@router.get("")
async def list_comparisons(page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=50),
                           owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner)
    await db.commit()
    total = await db.scalar(select(func.count()).select_from(DesignComparison).where(DesignComparison.owner_key == owner))
    rows = (await db.scalars(select(DesignComparison).where(DesignComparison.owner_key == owner)
                            .order_by(DesignComparison.id.desc()).offset((page - 1) * page_size).limit(page_size))).all()
    running = next((row for row in rows if row.status in {"queued", "running"}), None)
    if running is None:
        running = await db.scalar(select(DesignComparison).where(DesignComparison.owner_key == owner, DesignComparison.status.in_(["queued", "running"])).limit(1))
    return {"items": [summary(row) for row in rows], "total": total, "active": summary(running) if running else None}


@router.get("/{comparison_id}")
async def get_comparison(comparison_id: int, response: Response, owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner)
    await db.commit()
    row = await owned_row(db, owner, comparison_id)
    response.headers["Cache-Control"] = "no-store"
    from app.services.design_automation import page_view
    return {**summary(row), "result": row.result, "pages": [page_view(page) for page in row.pages or []]}


@router.put("/{comparison_id}/dom-bindings")
async def update_bindings(comparison_id: int, payload: BindingsInput, owner=Depends(require_both), db: AsyncSession = Depends(get_db)):
    from app.services.design_automation import aggregate, page_view
    from app.services.dom_comparison import compare_dom, merge_visual
    row = await db.scalar(select(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.owner_key == owner).with_for_update())
    if row is None:
        raise HTTPException(404, "对比记录不存在")
    if row.status != "completed" or not row.automation or payload.page_index >= len(row.pages):
        raise HTTPException(409, "仅能校准已完成的自动化对比检查点")
    validate_bindings(payload.bindings)
    pages, automation = copy.deepcopy(row.pages), copy.deepcopy(row.automation)
    page = pages[payload.page_index]
    nodes = {node.get("id") for node in page["design"].get("nodes", [])}
    for node_id, selector in payload.bindings.items():
        candidates = [el for el in page["dom"].get("elements", []) if el["selector"] == selector or selector in el.get("aliases", [])]
        if node_id not in nodes or len(candidates) != 1:
            raise HTTPException(422, "映射必须对应本次采集中的设计节点和唯一 DOM 元素")
    page["bindings"] = payload.bindings
    result = compare_dom(page["design"], page["dom"], payload.bindings, automation.get("tolerance", 1))
    if page.get("visual_result"):
        result = merge_visual(result, page["visual_result"])
    else:
        result["warnings"] = page.get("result", {}).get("warnings", [])
    result["calibrated_at"] = shanghai_now().isoformat()
    from app.services.pixel_comparison import attach_pixel_diff
    await asyncio.to_thread(attach_pixel_diff, artifact_dir(row.artifact_key), payload.page_index, page["design"], result)
    page["result"] = result
    automation["targets"][payload.page_index]["bindings"] = payload.bindings
    row.pages, row.automation, row.result = pages, automation, aggregate(pages)
    await db.commit()
    return {**summary(row), "result": row.result, "pages": [page_view(item) for item in pages]}


@router.get("/{comparison_id}/images/{side}")
async def get_image(comparison_id: int, side: str, page_index: int = Query(0, ge=0), owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    row = await owned_row(db, owner, comparison_id)
    if side not in {"design", "screenshot", "diff"}:
        raise HTTPException(404, "图片不存在")
    if side == "screenshot" and row.screenshot.get("ready") is False:
        raise HTTPException(404, "实际截图尚未就绪")
    if row.automation and page_index >= len(row.pages):
        raise HTTPException(404, "检查点尚未生成")
    if not row.automation and page_index:
        raise HTTPException(404, "检查点不存在")
    if side == "diff":
        pixel = row.pages[page_index].get("result", {}).get("pixel_diff") if row.automation else None
        if row.status != "completed" or not pixel or not re.fullmatch(r"[a-f0-9]{24}", pixel.get("version", "")):
            raise HTTPException(404, "像素差异热力图尚未生成，请重新对比")
        name = f"diff-{page_index}-{pixel['version']}.png"
    else:
        name = f"{side}-{page_index}.png" if row.automation else side + ".png"
    path = artifact_dir(row.artifact_key) / name
    if not path.is_file():
        raise HTTPException(404, "对比图片不存在或尚未生成")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/{comparison_id}/report")
async def download_report(comparison_id: int, owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    row = await owned_row(db, owner, comparison_id)
    if row.status != "completed":
        raise HTTPException(409, "对比完成后才能下载报告")
    directory = artifact_dir(row.artifact_key)
    try:
        if row.automation:
            from app.services.design_automation import render_automation_report
            content = await asyncio.to_thread(render_automation_report, row, directory)
            return HTMLResponse(content, headers={"Content-Disposition": f'attachment; filename="design-comparison-{row.id}.html"', "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
        design, actual = await asyncio.gather(asyncio.to_thread((directory / "design.png").read_bytes),
                                              asyncio.to_thread((directory / "screenshot.png").read_bytes))
    except OSError:
        raise HTTPException(410, "报告图片已不可用，请重新提交对比") from None
    content = await asyncio.to_thread(render_report, row, design, actual)
    return HTMLResponse(content, headers={"Content-Disposition": f'attachment; filename="design-comparison-{row.id}.html"',
                                         "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.delete("/{comparison_id}", status_code=204)
async def delete_comparison(comparison_id: int, owner=Depends(require_comparison), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner)
    row = await owned_row(db, owner, comparison_id)
    if row.status in {"queued", "running"}:
        raise HTTPException(409, "对比进行中，请结束后删除")
    directory = artifact_dir(row.artifact_key)
    await db.delete(row)
    await db.commit()
    await asyncio.to_thread(shutil.rmtree, directory, True)
