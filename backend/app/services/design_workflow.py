"""Explicit, independent actions: read design, capture the final UI, compare saved evidence."""
from __future__ import annotations

import copy
import logging
import math
import threading

from sqlalchemy import update

from app.business_automation.steps import SHOT_DIR
from app.database import SyncSessionLocal
from app.models import BusinessAutomationRun, DesignComparison
from app.services.design_automation import _capture, aggregate
from app.services.design_comparison import (ComparisonError, artifact_dir, compare_images, comparison_model,
                                           fetch_figma_design, parse_figma_url)
from app.services.dom_comparison import compare_dom, merge_visual
from app.services.pixel_comparison import attach_pixel_diff
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)


def execute_workflow(comparison_id, operation_id=None):
    with SyncSessionLocal() as db:
        row = db.get(DesignComparison, comparison_id)
        if row is None or row.status != "queued":
            return
        config = copy.deepcopy(row.automation)
        operation_id = operation_id or config.get("operation_id")
        if not operation_id or config.get("operation_id") != operation_id:
            return
        stage, run_id = config.get("stage"), config.get("run_id")
        if stage not in {"design", "capture", "compare"}:
            return
        condition = (DesignComparison.id == comparison_id, DesignComparison.automation["operation_id"].astext == operation_id)
        claimed = db.execute(update(DesignComparison).where(*condition, DesignComparison.status == "queued").values(status="running", heartbeat_at=shanghai_now())).rowcount
        db.commit()
        if not claimed:
            return
        pages, directory = copy.deepcopy(row.pages), artifact_dir(row.artifact_key)
        owner = row.owner_key
    stop = threading.Event()

    def save(*, progress=None, status=None, model_name=None, steps=None, run_done=False):
        now = shanghai_now()
        with SyncSessionLocal() as db:
            values = {"pages": copy.deepcopy(pages), "heartbeat_at": now}
            if pages:
                values.update(design=pages[0].get("design", {}), screenshot=pages[0].get("screenshot", {}))
            if progress:
                values["progress"] = progress
            if status:
                values["status"] = status
                if status == "completed":
                    values.update(result=aggregate(pages), finished_at=now)
            if model_name:
                values["model_name"] = model_name
            if not db.execute(update(DesignComparison).where(*condition, DesignComparison.status == "running").values(**values)).rowcount:
                raise ComparisonError("当前操作已结束，请刷新页面")
            if stage == "capture" and run_id and steps is not None:
                run_values = {"steps": copy.deepcopy(steps), "heartbeat_at": now}
                if run_done:
                    run_values.update(status="completed", finished_at=now, screenshot_version=BusinessAutomationRun.screenshot_version + 1)
                db.execute(update(BusinessAutomationRun).where(BusinessAutomationRun.id == run_id, BusinessAutomationRun.owner_key == owner,
                           BusinessAutomationRun.status == "running").values(**run_values))
            db.commit()

    def heartbeat():
        while not stop.wait(10):
            try:
                with SyncSessionLocal() as db:
                    changed = db.execute(update(DesignComparison).where(*condition, DesignComparison.status == "running").values(heartbeat_at=shanghai_now())).rowcount
                    if changed and stage == "capture" and run_id:
                        db.execute(update(BusinessAutomationRun).where(BusinessAutomationRun.id == run_id, BusinessAutomationRun.status == "running").values(heartbeat_at=shanghai_now()))
                    db.commit()
            except Exception:
                logger.exception("UI workflow heartbeat failed")

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    steps = []
    try:
        if stage == "design":
            save(progress="正在读取 Figma 设计图")
            target = config["targets"][0]
            content, design = fetch_figma_design(parse_figma_url(target["figma_url"]))
            (directory / "design-0.png").write_bytes(content)
            (directory / "design.png").write_bytes(content)
            pages = [{"index": 0, **target, "design": design, "screenshot": {"source": "automation", "ready": False}, "status": "ready", "result": {}}]
            save(status="ready", progress="设计图已就绪，点击获取截图")
            return
        if stage == "capture":
            with SyncSessionLocal() as db:
                run = db.get(BusinessAutomationRun, run_id)
                if run is None or run.owner_key != owner or run.status != "queued":
                    raise ComparisonError("关联的自动化执行记录不存在或已结束")
                steps = copy.deepcopy(run.steps)
                run.status, run.started_at, run.heartbeat_at = "running", shanghai_now(), shanghai_now()
                db.commit()
            from playwright.sync_api import sync_playwright
            from app.business_automation.runner import _browser_args, _perform
            width, height = math.ceil(pages[0]["design"]["frame_width"]), math.ceil(pages[0]["design"]["frame_height"])
            if not 16 <= width <= 3840 or not 16 <= height <= 8000 or width * height > 24_000_000:
                raise ComparisonError("设计图尺寸超出截图范围，请使用较小画板")
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True, args=_browser_args())
                context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1)
                page = context.new_page()
                try:
                    for offset, step in enumerate(steps):
                        step.update(status="running", detail="执行中")
                        save(progress=f"正在获取截图 · {offset + 1}/{len(steps)}：{step['name']}", steps=steps)
                        try:
                            nxt = steps[offset + 1]["action"] if offset + 1 < len(steps) else {}
                            page, _ = _perform(page, step["action"], expect_popup=nxt.get("kind") == "switch_tab")
                        except Exception:
                            step.update(status="failed", detail="操作失败，请检查登录或页面状态")
                            for later in steps[offset + 1:]:
                                later.update(status="failed", detail="未执行")
                            raise ComparisonError(f"第 {offset + 1} 步失败：{step['name']}。未获取截图，请检查自动化任务。") from None
                        step.update(status="passed", detail="操作完成")
                        save(steps=steps)
                    dom, screenshot, image = _capture(page, pages[0], pages[0]["design"], directory, 0)
                    screenshot["captured_at"] = shanghai_now().isoformat()
                    pages[0].update(dom=dom, screenshot=screenshot, status="captured", result={})
                    (directory / "screenshot.png").write_bytes(image)
                    SHOT_DIR.mkdir(parents=True, exist_ok=True)
                    (SHOT_DIR / f"{run_id}.png").write_bytes(image)
                    save(status="captured", progress="截图已就绪，点击开始对比", steps=steps, run_done=True)
                finally:
                    context.close()
                    browser.close()
            return
        # Analysis deliberately has no browser launch and never rereads the design.
        target = pages[0]
        save(progress="正在逐项对比设计图与已保存截图")
        result = compare_dom(target["design"], target["dom"], target.get("bindings"), config.get("tolerance", 1))
        model_name = "DOM 优先"
        if config.get("demo"):
            result["warnings"].append("演示数据：使用本地样例设计与截图，未读取真实 Figma，未执行真实业务任务，未调用视觉模型。")
        else:
            try:
                model, key = comparison_model()
                visual = compare_images((directory / "design-0.png").read_bytes(), (directory / "screenshot-0.png").read_bytes(),
                                        target["design"], target["screenshot"], model, key, dom_evidence=result)
                target["visual_result"] = visual
                result = merge_visual(result, visual)
                model_name += " · " + str(model["model"])
            except Exception as exc:
                result["warnings"].append("视觉补充未完成：" + (str(exc) if isinstance(exc, ComparisonError) else "无法读取或调用视觉模型，请检查基础设置"))
        attach_pixel_diff(directory, 0, target["design"], result)
        target.update(result=result, status="completed")
        save(status="completed", model_name=model_name, progress="对比已完成，请查看下方差异说明")
    except Exception as exc:
        if not isinstance(exc, ComparisonError):
            logger.exception("UI workflow failed: %s/%s", comparison_id, stage)
        error = str(exc) if isinstance(exc, ComparisonError) else "本次操作失败，请检查任务配置或执行服务后重试"
        with SyncSessionLocal() as db:
            changed = db.execute(update(DesignComparison).where(*condition, DesignComparison.status == "running").values(status="failed", pages=pages,
                                error=error, progress="操作失败，可重试", finished_at=shanghai_now())).rowcount
            if changed and stage == "capture" and run_id:
                db.execute(update(BusinessAutomationRun).where(BusinessAutomationRun.id == run_id, BusinessAutomationRun.status.in_(["queued", "running"])).values(
                    status="failed", steps=steps, error=error, finished_at=shanghai_now(), heartbeat_at=shanghai_now()))
            db.commit()
    finally:
        stop.set()
        thread.join(timeout=1)
