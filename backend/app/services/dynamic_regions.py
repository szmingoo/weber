"""Dynamic-content policies and scoped visual evidence; pixel masks stay separate."""
import hashlib
from html import escape
from io import BytesIO
import json
import math
import re

from PIL import Image, ImageDraw

MAX_DYNAMIC_CHECKS = 20
DISPLAY_PROBLEMS = {
    "broken_image": "图片加载异常", "distortion": "图片拉伸变形", "clipping": "内容异常裁切",
    "overflow": "内容溢出", "overlap": "内容遮挡", "unreadable": "内容无法辨认", "format": "显示格式异常",
}


def dynamic_policy(node, element, content):
    rules = " ".join(element.get("dynamic", []))
    timed = element.get("tag") == "time" or any(token in rules for token in ("timestamp", "datetime"))
    image = "image" in content
    kind = "image" if image else "time" if timed else "text"
    allowed = ("图片或头像内容可以变化，不要求与设计图相同" if image else "日期与时间数值可以变化，不要求与设计图逐字相同" if timed
               else "文字数值、会话 ID、条目内容与数量可以变化，不要求逐字相同")
    checks = ["clipping", "overflow", "overlap", "unreadable"]
    if image:
        checks += ["broken_image", "distortion"]
    explicit = str(element.get("dynamic_format") or "").strip()[:120]
    sample = str(node.get("characters") or "").strip()
    # Only an explicit declaration or an unambiguous date/time design sample.
    recognizable = re.fullmatch(r"(?:\d{4}[-/.]\d{2}[-/.]\d{2}(?:[ T])?)?\d{2}:\d{2}(?::\d{2})?|\d{4}[-/.]\d{2}[-/.]\d{2}", sample)
    expected_format = explicit or ("保持设计示例的格式形态，日期与时间数值可变：" + sample if timed and recognizable else "")
    if expected_format and not image:
        checks.append("format")
    return {"kind": kind, "allowed_changes": allowed, "check_types": checks,
            "display_checks": [DISPLAY_PROBLEMS[check] for check in checks], "expected_format": expected_format}


def dynamic_scope(regions):
    return {item["node_id"]: hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            for item in regions}


def merge_dynamic_checks(regions, visual_report=None):
    """Validate model coverage/scope before accepting any dynamic display finding."""
    visual_report = visual_report or {}
    scope = visual_report.get("dynamic_review_scope", {})
    current = dynamic_scope(regions)
    checks, duplicates = {}, set()
    for check in visual_report.get("dynamic_checks", []):
        identifier = check.get("node_id")
        if identifier in checks:
            duplicates.add(identifier)
        checks[identifier] = check
    reviews, issues = [], []
    for item in regions:
        identifier = item["node_id"]
        policy = item.get("review_policy") or dynamic_policy({}, {"dynamic": item.get("rules", [])}, item["content"])
        check = checks.get(identifier)
        verdict, problem, reason = "uncertain", "none", "尚未执行动态区域原图检查，需配置可用视觉模型并开始对比。"
        if visual_report:
            reason = "模型未返回该区域的检查结论，需重新对比或人工复核。"
        if check and scope.get(identifier) == current[identifier] and identifier not in duplicates:
            verdict, problem, reason = check["verdict"], check["problem_type"], check["reason"]
            if verdict not in {"normal", "issue", "uncertain"} or (verdict == "issue" and problem not in policy["check_types"]) or (verdict == "normal" and problem != "none"):
                verdict, problem, reason = "uncertain", "none", "模型结论超出该区域已明确的显示规则，请人工复核。"
        elif check:
            reason = "区域映射或规则已变化，或模型返回重复结论；请重新对比后检查。"
        reviews.append({"node_id": identifier, "name": item["name"], "selector": item["selector"], **policy,
                        "verdict": verdict, "problem_type": problem, "reason": reason})
        if verdict == "issue":
            issues.append({"category": "asset" if problem in {"broken_image", "distortion"} else "content" if problem in {"format", "unreadable"} else "layout",
                           "severity": "medium", "title": item["name"] + " · " + DISPLAY_PROBLEMS[problem], "location": item["selector"],
                           "expected": policy["expected_format"] if problem == "format" else "允许内容变化；区域内内容应正常显示，无" + DISPLAY_PROBLEMS[problem],
                           "actual": reason, "suggestion": "结合原图复核动态内容及其显示样式。", "source": "visual", "requires_review": True,
                           "dynamic_anomaly": problem, "node_id": identifier, "design_region": item.get("design_region"), "actual_region": item.get("actual_region")})
    reviewed = sum(item["verdict"] != "uncertain" for item in reviews)
    status = "not_applicable" if not reviews else "not_run" if not visual_report else "completed" if reviewed == len(reviews) else "partial"
    return {"status": status, "total": len(reviews), "reviewed": reviewed, "checks": reviews}, issues


def render_dynamic_review(result):
    review = result.get("dynamic_review") or {}
    if not review.get("checks"):
        return ""
    e = lambda value: escape(str(value), quote=True)
    labels = {"normal": "未发现显示异常", "issue": "疑似显示异常", "uncertain": "待核验"}
    rows = "".join(f'<tr><td>{e(item["name"])}</td><td>{e(item["allowed_changes"])}</td>'
                   f'<td>{e("、".join(item["display_checks"]))}{("；格式依据：" + e(item["expected_format"])) if item["expected_format"] else ""}</td>'
                   f'<td>{labels[item["verdict"]]}（待复核）<br>{e(item["reason"])}</td></tr>' for item in review["checks"])
    return (f'<section class="dynamic-review"><h2>动态区域显示检查</h2><p>有效结论 {review["reviewed"]} / {review["total"]} 个区域。'
            '视觉模型查看未遮罩原图，允许正常内容变化，检查明确的显示异常；所有结论均需人工复核，待核验不代表通过。'
            'DOM、像素差异与 SSIM 仍忽略动态内容本身的变化。</p><table><thead><tr><th>区域</th><th>允许变化</th><th>检查点</th><th>模型判断</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></section>')


def mask_dynamic_content(content, regions, side):
    regions = [item.get(side) for item in regions if item.get(side)]
    if not regions:
        return content
    with Image.open(BytesIO(content)) as source:
        image = source.convert("RGB")
    draw = ImageDraw.Draw(image)
    for region in regions:
        x, y = region["x"] * image.width / 100, region["y"] * image.height / 100
        right, bottom = x + region["width"] * image.width / 100, y + region["height"] * image.height / 100
        # An inset retains borders; the placeholder silhouette preserves visible geometry.
        box = (math.ceil(x + 1), math.ceil(y + 1), math.floor(right - 1), math.floor(bottom - 1))
        if box[2] >= box[0] and box[3] >= box[1]:
            draw.rectangle(box, fill=(192, 202, 214))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
