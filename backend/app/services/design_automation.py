"""Replay the complete user-authored task, then capture its final UI and DOM."""
from __future__ import annotations

import copy
import hashlib
from html import escape
import logging
import math
import threading
from types import SimpleNamespace
from urllib.parse import urlsplit

from sqlalchemy import update

from app.business_automation.steps import parse_script, SHOT_DIR
from app.database import SyncSessionLocal
from app.models import BusinessAutomationRun, DesignComparison
from app.services.design_comparison import (ComparisonError, SEVERITY, artifact_dir, compare_images, comparison_model,
                                           fetch_figma_design, normalize_image, parse_figma_url, render_report)
from app.services.dom_comparison import DOM_CAPTURE, compare_dom, merge_visual
from app.services.pixel_comparison import attach_pixel_diff
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)


def script_revision(script):
    return hashlib.sha256(script.strip().encode()).hexdigest()


def safe_step_name(item):
    action = item.get("action", {})
    kind = action.get("kind")
    if kind == "goto":
        return "打开 " + (urlsplit(action.get("url", "")).hostname or "页面")
    if kind == "fill":
        return "填写 " + str(action.get("field", "输入框"))[:80]
    if kind == "scroll":
        return f"滚动 横向 {action.get('delta_x', 0):g}px，纵向 {action.get('delta_y', 0):g}px"
    if kind == "switch_tab":
        return "切换标签页"
    return {"click": "点击 ", "dblclick": "双击 ", "wait": "等待 ", "press": "按键 ", "select": "选择 "}.get(kind, "操作 ") + str(action.get("text") or action.get("key") or "")[:120]


def case_info(case):
    steps = parse_script(case.script)
    return {"id": case.id, "title": case.title, "revision": script_revision(case.script),
            "steps": [{"index": index, "name": safe_step_name(item), "kind": item["action"]["kind"]} for index, item in enumerate(steps, 1)]}


def page_view(page):
    design = page.get("design", {})
    return {key: copy.deepcopy(value) for key, value in page.items() if key not in {"design", "dom", "visual_result"}} | {
        "design": {key: value for key, value in design.items() if key != "nodes"},
        "available_nodes": [{"id": node.get("id", ""), "name": node.get("name", ""), "type": node.get("type", "")} for node in design.get("nodes", []) if node.get("id")],
        "dom_elements": [{"selector": element["selector"], "name": element.get("name", ""), "tag": element.get("tag", "")} for element in page.get("dom", {}).get("elements", [])],
    }


def aggregate(pages):
    counts = {level: sum(page.get("result", {}).get("counts", {}).get(level, 0) for page in pages) for level in SEVERITY}
    failed = sum(page.get("status") == "failed" for page in pages)
    issues = [{**issue, "page_index": index, "page_name": page.get("design", {}).get("name", f"页面 {index + 1}")} for index, page in enumerate(pages) for issue in page.get("result", {}).get("issues", [])]
    summary = (f"DOM 与视觉模型标注 {len(issues)} 项差异；像素差异与 SSIM 见各页面统计。" if any(page.get("result", {}).get("pixel_diff") for page in pages)
               else f"已检查设计稿与实际界面，发现 {len(issues)} 项差异。")
    return {"summary": summary, "issues": issues, "counts": counts, "page_count": len(pages), "failed_pages": failed, "measurement_source": "dom-first"}


def _save(comparison_id, pages, *, progress=None, run_id=None, steps=None, run_done=False):
    now = shanghai_now()
    with SyncSessionLocal() as db:
        values = {"pages": copy.deepcopy(pages), "heartbeat_at": now}
        if progress is not None:
            values["progress"] = progress
        if pages:
            values["design"] = copy.deepcopy(pages[0].get("design", {}))
            values["screenshot"] = copy.deepcopy(pages[0].get("screenshot", {}))
        saved = db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "running").values(**values)).rowcount
        if not saved:
            raise ComparisonError("对比已终止，请重新提交")
        if run_id and steps is not None:
            run_values = {"steps": copy.deepcopy(steps), "heartbeat_at": now}
            if run_done:
                run_values.update(status="completed", finished_at=now, screenshot_version=BusinessAutomationRun.screenshot_version + 1)
            db.execute(update(BusinessAutomationRun).where(BusinessAutomationRun.id == run_id).values(**run_values))
        db.commit()


def _capture(page, target, design, directory, index):
    width, height = math.ceil(design["frame_width"]), math.ceil(design["frame_height"])
    if not 16 <= width <= 3840 or not 16 <= height <= 8000 or width * height > 24_000_000:
        raise ComparisonError("画板尺寸超出自动采集范围（宽度 16–3840，高度 16–8000，最多 2400 万像素）")
    page.set_viewport_size({"width": width, "height": height})
    page.wait_for_load_state("domcontentloaded", timeout=15000)
    page.evaluate("""async () => { await Promise.race([document.fonts.ready, new Promise((_, reject) => setTimeout(() => reject(new Error('页面字体加载超时')), 10000))]); await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))); }""")
    page.add_style_tag(content="*,*::before,*::after { animation:none!important; transition:none!important; caret-color:transparent!important; }")
    root = target.get("root_selector") or "body"
    locator = page.locator(root)
    if locator.count() != 1:
        raise ComparisonError("截图区域未唯一匹配 DOM 元素，请检查页面状态和区域选择器")
    locator.wait_for(state="visible", timeout=15000)
    if root not in {"body", "html"}:
        locator.scroll_into_view_if_needed()
    dom = page.evaluate(DOM_CAPTURE, {"rootSelector": root, "aliases": list(target.get("bindings", {}).values()),
                                   "autoIgnoreDynamic": target.get("auto_ignore_dynamic", True), "dynamicSelectors": target.get("dynamic_selectors", [])})
    if dom.get("dynamic_errors"):
        raise ComparisonError("动态区域 CSS 选择器无效：" + "；".join(dom["dynamic_errors"]))
    content = page.screenshot(full_page=False, animations="disabled") if root in {"body", "html"} else locator.screenshot(animations="disabled")
    normalized, dimensions = normalize_image(content)
    (directory / f"screenshot-{index}.png").write_bytes(normalized)
    dom["width"], dom["height"] = dimensions["width"], dimensions["height"]
    return dom, {**dimensions, "source": "automation", "ready": True, "viewport": dom["viewport"]}, normalized


def execute_automation(comparison_id):
    with SyncSessionLocal() as db:
        claimed = db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "queued")
                             .values(status="running", progress="正在读取设计画板", heartbeat_at=shanghai_now())).rowcount
        db.commit()
        if not claimed:
            return
        row = db.get(DesignComparison, comparison_id)
        config = copy.deepcopy(row.automation)
        directory = artifact_dir(row.artifact_key)
        run_id = config["run_id"]
        run = db.get(BusinessAutomationRun, run_id)
        if run is None or run.owner_key != row.owner_key:
            row.status, row.error, row.finished_at = "failed", "关联的自动化执行记录不存在", shanghai_now()
            db.commit()
            return
        steps = copy.deepcopy(run.steps)
        run.status, run.started_at, run.heartbeat_at = "running", shanghai_now(), shanghai_now()
        db.commit()
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(10):
            try:
                with SyncSessionLocal() as db:
                    now = shanghai_now()
                    db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "running").values(heartbeat_at=now))
                    db.execute(update(BusinessAutomationRun).where(BusinessAutomationRun.id == run_id, BusinessAutomationRun.status == "running").values(heartbeat_at=now))
                    db.commit()
            except Exception:
                logger.exception("Automation comparison heartbeat failed")

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    pages = []
    try:
        for index, target in enumerate(config["targets"]):
            image, design = fetch_figma_design(parse_figma_url(target["figma_url"]))
            (directory / f"design-{index}.png").write_bytes(image)
            if index == 0:
                (directory / "design.png").write_bytes(image)
            pages.append({"index": index, **target, "design": design, "screenshot": {"source": "automation", "ready": False}, "status": "pending", "result": {}})
            _save(comparison_id, pages, progress=f"已读取 {index + 1}/{len(config['targets'])} 张设计稿")
        from playwright.sync_api import sync_playwright
        from app.business_automation.runner import _browser_args, _perform

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=_browser_args())
            context = browser.new_context(viewport={"width": math.ceil(pages[0]["design"]["frame_width"]), "height": math.ceil(pages[0]["design"]["frame_height"])}, device_scale_factor=1)
            page = context.new_page()
            try:
                for offset, step in enumerate(steps):
                    step.update(status="running", detail="执行中")
                    _save(comparison_id, pages, progress=f"自动操作 {offset + 1}/{len(steps)}：{step['name']}", run_id=run_id, steps=steps)
                    nxt = steps[offset + 1]["action"] if offset + 1 < len(steps) else {}
                    try:
                        page, _detail = _perform(page, step["action"], expect_popup=nxt.get("kind") == "switch_tab")
                    except Exception:
                        step.update(status="failed", detail="操作失败，请检查登录、页面状态或定位条件")
                        for later in steps[offset + 1:]:
                            later.update(status="failed", detail="未执行")
                        raise ComparisonError(f"自动化任务在第 {offset + 1} 步失败：{step['name']}。本次不会使用错误页面生成对比结论。") from None
                    step.update(status="passed", detail="操作完成")
                    _save(comparison_id, pages, run_id=run_id, steps=steps)
                for index, target in enumerate(pages):
                    dom, screenshot, image = _capture(page, target, target["design"], directory, index)
                    target.update(dom=dom, screenshot=screenshot, status="captured")
                    if index == 0:
                        (directory / "screenshot.png").write_bytes(image)
                    _save(comparison_id, pages, progress="任务已完成，已采集最终界面截图与 DOM", run_id=run_id, steps=steps)
                SHOT_DIR.mkdir(parents=True, exist_ok=True)
                (SHOT_DIR / f"{run_id}.png").write_bytes((directory / "screenshot.png").read_bytes())
                _save(comparison_id, pages, run_id=run_id, steps=steps, run_done=True)
            finally:
                context.close(); browser.close()
        try:
            model, key = comparison_model()
            model_error = ""
        except Exception as exc:
            model, key, model_error = None, "", str(exc) if isinstance(exc, ComparisonError) else "无法读取视觉模型配置，请检查基础设置"
        for index, target in enumerate(pages):
            if "dom" not in target:
                raise ComparisonError(f"检查点 {index + 1} 未生成 DOM 与截图，无法对比")
            _save(comparison_id, pages, progress=f"DOM 优先核验 {index + 1}/{len(pages)}；视觉模型补充图像及未匹配部分")
            result = compare_dom(target["design"], target["dom"], target.get("bindings"), config.get("tolerance", 1))
            if model:
                try:
                    visual = compare_images((directory / f"design-{index}.png").read_bytes(), (directory / f"screenshot-{index}.png").read_bytes(), target["design"], target["screenshot"], model, key, dom_evidence=result)
                    target["visual_result"] = visual
                    result = merge_visual(result, visual)
                except ComparisonError as exc:
                    result["warnings"].append("视觉补充未完成：" + str(exc))
            else:
                result["warnings"].append("视觉补充未完成：" + model_error)
            attach_pixel_diff(directory, index, target["design"], result)
            target.update(result=result, status="completed")
            _save(comparison_id, pages)
        with SyncSessionLocal() as db:
            db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "running").values(
                status="completed", pages=pages, result=aggregate(pages), progress="DOM 与视觉对比报告已生成", model_name="DOM 优先" + (" · " + str(model["model"]) if model else ""), finished_at=shanghai_now()))
            db.commit()
    except Exception as exc:
        if not isinstance(exc, ComparisonError):
            logger.exception("Automation UI comparison failed: %s", comparison_id)
        error = str(exc) if isinstance(exc, ComparisonError) else "自动化采集或对比执行失败，请检查任务和执行服务"
        with SyncSessionLocal() as db:
            db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "running").values(status="failed", pages=pages, error=error, progress="执行失败", finished_at=shanghai_now()))
            db.execute(update(BusinessAutomationRun).where(BusinessAutomationRun.id == run_id, BusinessAutomationRun.status.in_(["queued", "running"])).values(status="failed", steps=steps, error=error, finished_at=shanghai_now(), heartbeat_at=shanghai_now()))
            db.commit()
    finally:
        stop.set(); thread.join(timeout=1)


def render_automation_report(row, directory):
    parts, style = [], ""
    for index, page in enumerate(row.pages):
        if page.get("status") != "completed":
            continue
        view = SimpleNamespace(id=row.id if len(row.pages) == 1 else f"{row.id}-{index + 1}", result=page["result"], design=page["design"], image_name=f"{row.automation.get('case_title', '')} · {'演示样例' if row.automation.get('demo') else '最终界面'}", created_at=row.created_at, model_name=row.model_name, figma_url=page["figma_url"])
        pixel = page["result"].get("pixel_diff")
        heatmap = directory / f"diff-{index}-{pixel['version']}.png" if pixel else None
        html = render_report(view, (directory / f"design-{index}.png").read_bytes(), (directory / f"screenshot-{index}.png").read_bytes(),
                             heatmap=heatmap.read_bytes() if heatmap and heatmap.is_file() else None)
        if len(row.pages) == 1:
            return html
        style = html[html.index("<style>"):html.index("</style>") + 8]
        parts.append('<section style="break-before:page">' + html[html.index("<h1>"):html.rindex("</html>")] + "</section>")
    return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>自动化 UI 对比报告</title>' + style + '<h1>自动化 UI 对比报告</h1><p>' + escape(row.result.get("summary", "")) + '</p>' + "".join(parts) + '</html>'
