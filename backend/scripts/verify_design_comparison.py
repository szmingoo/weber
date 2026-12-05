"""Mocked Figma/vision and offline report checks; no real credentials or model calls."""
import base64
from io import BytesIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services import design_comparison as service
from app.services.schedule_timing import shanghai_now

FIGMA_URL = "https://www.figma.com/design/TestFile/Test?node-id=12-34"
CONFIG = {"base_url": "https://vision.example.test/v1", "model": "vision-test", "max_tokens": 8192}
ORIGINAL_CLIENT = httpx.Client


def png():
    output = BytesIO()
    Image.new("RGB", (320, 240), "#aabbcc").save(output, "PNG")
    return output.getvalue()


IMAGE = png()


class Remote:
    mode = "success"

    def handle(self, request):
        if request.url.host == "api.figma.com":
            assert request.headers["X-Figma-Token"] == "test-figma-token"
            if self.mode == "figma-limit":
                return httpx.Response(429)
            if request.url.path.endswith("/nodes"):
                assert request.url.params["ids"] == "12:34"
                return httpx.Response(200, json={"version": "12345", "nodes": {"12:34": {"document": {
                    "id": "12:34", "name": "<script>unsafe()</script>", "type": "FRAME", "absoluteBoundingBox": {"x": 100, "y": 100, "width": 320, "height": 240},
                    "children": [{"id": "12:35", "type": "TEXT", "characters": "Hint text", "fills": [{"type": "SOLID", "color": {"r": 1}}],
                                  "absoluteBoundingBox": {"x": 110, "y": 120, "width": 60, "height": 24}, "style": {"fontSize": 14, "fontWeight": 400}}],
                }}}})
            if request.url.path.startswith("/v1/images/"):
                assert request.url.params["version"] == "12345"
                return httpx.Response(200, json={"images": {"12:34": "https://figma-test.s3.amazonaws.com/frame.png"}})
        if request.url.host == "figma-test.s3.amazonaws.com":
            assert "X-Figma-Token" not in request.headers and "Authorization" not in request.headers
            return httpx.Response(200, content=IMAGE)
        if request.url.host == "vision.example.test":
            body = json.loads(request.content)
            if self.mode == "format-fallback" and body["response_format"]["type"] == "json_schema":
                return httpx.Response(400, text="response_format must use json_object")
            content = body["messages"][1]["content"]
            assert len(content) == 3 and "characters" in content[0]["text"] and "fills" in content[0]["text"]
            for item in content[1:]:
                with Image.open(BytesIO(base64.b64decode(item["image_url"]["url"].split(",", 1)[1]))) as image:
                    assert image.mode == "RGB", "Colors must remain available to visual verification"
            issue = {"category": self.mode if self.mode in {"color", "content"} else "spacing", "severity": "medium", "title": "卡片间距偏大", "location": "页面中部卡片区域",
                     "expected": "紧凑间距", "actual": "留白增加", "suggestion": "调整间距", "design_region": {"x": 5, "y": 10, "width": 40, "height": 20}, "actual_region": {"x": 5, "y": 10, "width": 40, "height": 25}}
            report = {"comparable": self.mode != "unrelated", "summary": "存在间距差异", "issues": [] if self.mode == "empty" else [issue], "warnings": []}
            if self.mode == "bad-region":
                issue["actual_region"]["width"] = 100
            if self.mode == "model-error":
                return httpx.Response(400, json={"error": "image inputs unsupported"})
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(report, ensure_ascii=False)}}]})
        raise AssertionError(f"Unexpected external request {request.url}")


def pure_checks():
    assert service.parse_figma_url(FIGMA_URL).node_id == "12:34"
    branch = service.parse_figma_url("https://www.figma.com/design/Main/branch/BranchKey/Test?node-id=2%3A3&version-id=456")
    assert (branch.file_key, branch.node_id, branch.version) == ("BranchKey", "2:3", "456")
    for url in ("https://figma.com.evil.test/design/X?node-id=1-2", "http://www.figma.com/design/X?node-id=1-2", "https://www.figma.com/design/X", "https://www.figma.com/design/X?node-id=1-2,3-4", "https://www.figma.com:bad/design/X?node-id=1-2"):
        try:
            service.parse_figma_url(url)
        except service.ComparisonError:
            continue
        raise AssertionError("Invalid Figma URL accepted")
    for content in (b"invalid", b"", b"x" * (service.MAX_IMAGE_BYTES + 1)):
        try:
            service.normalize_image(content)
        except service.ComparisonError:
            continue
        raise AssertionError("Invalid capture image accepted")
    assert service.normalize_image(IMAGE)[1] == {"width": 320, "height": 240}
    print("PASS Figma URL/branch/version validation and capture image limits")


def main():
    pure_checks()
    remote = Remote()
    with patch.object(service, "figma_token", return_value="test-figma-token"), patch.object(service.httpx, "Client", side_effect=lambda **kwargs: ORIGINAL_CLIENT(transport=httpx.MockTransport(remote.handle), **kwargs)):
        image, design = service.fetch_figma_design(service.parse_figma_url(FIGMA_URL))
        result = service.compare_images(image, IMAGE, design, {"width": 320, "height": 240}, CONFIG, "")
        assert result["excluded"] == [] and result["issues"][0]["source"] == "visual"
        row = SimpleNamespace(id=1, design=design, result=result, figma_url=FIGMA_URL, image_name="Final page", created_at=shanghai_now(), model_name="fixture-vision")
        report = service.render_report(row, image, IMAGE)
        assert report.count("data:image/png;base64,") == 2 and "卡片间距偏大" in report
        assert "<script>unsafe()" not in report and "&lt;script&gt;unsafe()" in report
        assert "视觉模型判断" in report and "left:5.0%" in report
        print("PASS version-pinned Figma export, token isolation, full text/color metadata and escaped offline report")
        for mode in ("empty", "format-fallback", "color", "content", "unrelated", "bad-region", "model-error"):
            remote.mode = mode
            try:
                checked = service.compare_images(image, IMAGE, design, {"width": 320, "height": 240}, CONFIG, "")
            except service.ComparisonError:
                assert mode in {"unrelated", "bad-region", "model-error"}
            else:
                assert mode in {"empty", "format-fallback", "color", "content"}
                assert len(checked["issues"]) == (0 if mode == "empty" else 1)
        remote.mode = "figma-limit"
        try:
            service.fetch_figma_design(service.parse_figma_url(FIGMA_URL))
        except service.ComparisonError as exc:
            assert "额度" in str(exc) or "频繁" in str(exc)
        else:
            raise AssertionError("Figma rate limit not handled")
    print("PASS content/color differences, zero findings, format fallback and external failure paths")
    print("All Figma/visual report checks passed; no real external calls")


if __name__ == "__main__":
    main()
