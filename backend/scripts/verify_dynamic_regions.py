"""Real Chromium capture + deterministic dynamic-content/vision regression checks."""
import base64
import copy
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from PIL import Image
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.design_automation import _capture
from app.services.design_comparison import ComparisonError, compare_images, render_report
from app.services.dom_comparison import compare_dom, merge_visual
from app.services.dynamic_regions import mask_dynamic_content
from app.routers.design_comparison import CaptureTarget

HTML = """<style>body{margin:0;background:white}time,span{display:block;width:260px;height:24px;font:16px/24px sans-serif}img{display:block;width:48px;height:48px;border:2px solid black}</style>
<time id="clock" datetime="2026-11-25">2026-11-25 12:34:56</time>
<span id="session" data-testid="session-id">session-current-987</span>
<img id="portrait" class="avatar" alt="头像" src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='48' height='48'%3E%3Crect width='48' height='48' fill='red'/%3E%3C/svg%3E">
<span id="custom">volatile-999</span><span id="static">Order 123456</span>"""


def design_for(snapshot):
    nodes = [{"id": "frame", "name": "frame", "type": "FRAME", "x": 0, "y": 0, "width": 400, "height": 240}]
    for element in snapshot["elements"]:
        if not element.get("id"):
            continue
        p = element["properties"]
        node = {"id": element["id"], "name": element["id"], "type": "RECTANGLE" if element["tag"] == "img" else "TEXT",
                "parent_id": "frame", **{key: p[key] for key in ("x", "y", "width", "height")}}
        if node["type"] == "TEXT":
            node.update(characters="reference-" + element["id"], fontSize=p["fontSize"], fontWeight=p["fontWeight"], fontFamily="sans-serif")
        else:
            node.update(fills=[{"type": "IMAGE"}], strokeWeight=2, strokes=[{"type": "SOLID", "color": {"r": 0, "g": 0, "b": 0}}])
        nodes.append(node)
    return {"nodes": nodes, "width": 400, "height": 240, "frame_width": 400, "frame_height": 240, "name": "dynamic fixture"}


def main():
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as temp:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 400, "height": 240})
        page.set_content(HTML)
        target = {"root_selector": "body", "auto_ignore_dynamic": True, "dynamic_selectors": ["#custom", ".missing"]}
        snapshot, dimensions, screenshot = _capture(page, target, {"frame_width": 400, "frame_height": 240}, Path(temp), 0)
        design = design_for(snapshot)
        result = compare_dom(design, snapshot)
        assert {item["node_id"] for item in result["ignored_dynamic"]} == {"clock", "session", "portrait", "custom"}
        assert {issue["measurement"]["node_id"] for issue in result["issues"] if issue["measurement"]["metric"] == "text"} == {"static"}, result
        assert any(".missing" in warning for warning in result["warnings"])
        assert not any(p["name"].endswith('portrait"]') and p["kind"] == "visual" for p in result["pending"])
        print("PASS automatic timestamp/avatar/session markers, explicit CSS rules, static numeric text retained, unmatched-rule evidence")

        # CSS and layout regressions survive ignored content.
        changed = copy.deepcopy(snapshot)
        for element in changed["elements"]:
            if element["id"] == "clock": element["properties"]["fontSize"] += 4
            if element["id"] == "portrait": element["properties"].update(width=60, x=15, borderTopWidth=5)
        regressed = compare_dom(design, changed)
        measured = {(i["measurement"]["node_id"], i["measurement"]["metric"]) for i in regressed["issues"]}
        assert {("clock", "fontSize"), ("portrait", "width"), ("portrait", "x"), ("portrait", "borderTopWidth")} <= measured, measured

        mask = mask_dynamic_content(screenshot, result["ignored_dynamic"], "actual_region")
        with Image.open(BytesIO(mask)) as image, Image.open(BytesIO(screenshot)) as original:
            assert image.getpixel((20, 65)) == (192, 202, 214)
            assert image.getpixel((350, 220)) == original.convert("RGB").getpixel((350, 220))
        assert screenshot == (Path(temp) / "screenshot-0.png").read_bytes(), "Original review screenshot must remain intact"

        region = result["ignored_dynamic"][0]
        base = {"severity": "medium", "title": "fixture", "location": "clock", "expected": "before", "actual": "after", "suggestion": "check",
                "design_region": region["design_region"], "actual_region": region["actual_region"]}
        merged = merge_visual(result, {"issues": [{**base, "category": "content"}, {**base, "category": "typography"}, {**base, "category": "alignment"},
                                                  {**base, "category": "content", "actual_region": {"x": 0, "y": 0, "width": 100, "height": 100}}]})
        assert len(merged["visual_suppressed"]) == 1
        assert {i["category"] for i in merged["issues"] if i.get("source") == "visual"} == {"typography", "alignment", "content"}
        print("PASS CSS/geometry regressions preserved, paired visual masks, original screenshot intact, only scoped visual content suppressed")

        original_client = httpx.Client
        def remote(request):
            body = json.loads(request.content)
            content = body["messages"][1]["content"]
            metadata = json.loads(content[0]["text"].split("\n按顺序对比")[0])
            regions = metadata["动态区域规则"]["原图检查区域"]
            assert {item["node_id"] for item in regions} == {"clock", "session", "portrait", "custom"}
            assert next(n for n in metadata["设计几何信息"] if n["id"] == "clock")["characters"] == "reference-clock"
            assert "broken_image" in next(item for item in regions if item["node_id"] == "portrait")["review_policy"]["check_types"]
            assert "format" not in next(item for item in regions if item["node_id"] == "session")["review_policy"]["check_types"]
            for item in content[1:]:
                with Image.open(BytesIO(base64.b64decode(item["image_url"]["url"].split(",")[1]))) as image:
                    red, green, blue = image.getpixel((20, 65))
                    assert red > 240 and green < 15 and blue < 15, "Dynamic avatar content must remain visible to the model"
            checks = [{"node_id": item["node_id"], "verdict": "normal", "problem_type": "none", "reason": "内容正常变化，未发现显示异常"} for item in regions]
            next(item for item in checks if item["node_id"] == "portrait").update(verdict="issue", problem_type="broken_image", reason="模拟模型发现图片加载异常")
            next(item for item in checks if item["node_id"] == "custom").update(verdict="uncertain", reason="无法可靠辨认，需人工复核")
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"comparable": True, "summary": "fixture", "issues": [], "warnings": [], "dynamic_checks": checks})}}]})
        def client(*args, **kwargs):
            return original_client(*args, **kwargs, transport=httpx.MockTransport(remote))
        with patch("app.services.design_comparison.httpx.Client", client):
            visual = compare_images(screenshot, screenshot, design, dimensions, {"model": "fixture", "base_url": "https://vision.example.test/v1"}, "", dom_evidence=result)
        checked = merge_visual(result, visual)
        assert checked["dynamic_review"]["status"] == "partial" and checked["dynamic_review"]["reviewed"] == 3
        assert any(issue.get("dynamic_anomaly") == "broken_image" for issue in checked["issues"]), "Dynamic display findings must survive content-difference suppression"
        assert all(issue.get("node_id") not in {"clock", "session"} for issue in checked["issues"] if issue.get("dynamic_anomaly"))
        html = render_report(SimpleNamespace(id=1, result=checked, design=design, image_name="fixture", created_at="fixture", model_name="fixture", figma_url="https://www.figma.com"), screenshot, screenshot)
        assert "动态区域内容忽略" in html and "文字内容" in html and "图片内容" in html
        assert "动态区域显示检查" in html and "疑似显示异常" in html and "待核验" in html
        from app.services.pixel_comparison import compare_pixels
        pixels, _ = compare_pixels(screenshot, screenshot, design, checked["ignored_dynamic"])
        assert pixels["diff_percent"] == 0 and pixels["ssim"] == 1, "Visual display verdicts must not change numerical masks"

        disabled, _, _ = _capture(page, {"auto_ignore_dynamic": False}, design, Path(temp), 1)
        assert not compare_dom(design, disabled)["ignored_dynamic"]
        try:
            _capture(page, {"dynamic_selectors": ["[["]}, design, Path(temp), 2)
            raise AssertionError("invalid selectors cannot silently disable exclusion")
        except ComparisonError as exc:
            assert "选择器无效" in str(exc)
        unmapped = copy.deepcopy(design)
        unmapped["nodes"] = [n for n in unmapped["nodes"] if n["id"] != "session"]
        assert any(p["kind"] == "dynamic-mapping" for p in compare_dom(unmapped, snapshot)["pending"])
        assert CaptureTarget(figma_url="fixture").auto_ignore_dynamic
        browser.close()
    print("PASS unmasked vision request, scoped display verdicts, unchanged pixel/SSIM masks, offline evidence, opt-out and invalid/unmapped selectors")


if __name__ == "__main__": main()
