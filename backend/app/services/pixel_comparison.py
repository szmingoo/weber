"""Deterministic image differences at original resolution, without rescaling."""
from __future__ import annotations

import base64
import hashlib
from html import escape
from io import BytesIO
import math

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from app.services.design_comparison import MAX_PIXELS

COLOR_THRESHOLD = 16
GRID_SIZE = 4
MAX_COMPONENT_REGIONS = 60
SSIM_WINDOW = 7


def _ssim(expected, actual, overlap, ignored, regions):
    """Average RGB window SSIM, excluding any window touching masked/missing pixels.

    Stripe halos retain exact 7x7 neighbourhoods without allocating full-size
    floating point intermediates for all 24 million pixels.
    """
    import numpy as np
    from skimage.metrics import structural_similarity

    width, height = expected.size
    areas = [{"x": 0, "y": 0, "width": width, "height": height}, *regions]
    totals, samples = [0.0] * len(areas), [0] * len(areas)
    if min(width, height) >= SSIM_WINDOW:
        radius = SSIM_WINDOW // 2
        valid = ImageChops.subtract(overlap, ignored).filter(ImageFilter.MinFilter(SSIM_WINDOW))
        for top in range(radius, height - radius, 128):
            bottom = min(height - radius, top + 128)
            band = np.array(valid.crop((0, top, width, bottom)), dtype=bool)
            band[:, :radius] = False; band[:, width - radius:] = False
            if not band.any():
                continue
            box = (0, top - radius, width, bottom + radius)
            _, score = structural_similarity(np.asarray(expected.crop(box), dtype=np.float32), np.asarray(actual.crop(box), dtype=np.float32),
                                             data_range=255, channel_axis=-1, win_size=SSIM_WINDOW, full=True)
            score = score[radius:-radius].mean(axis=2)
            for index, area in enumerate(areas):
                left, right = area["x"] + radius, area["x"] + area["width"] - radius
                y0, y1 = max(top, area["y"] + radius) - top, min(bottom, area["y"] + area["height"] - radius) - top
                if y1 <= y0 or right <= left:
                    continue
                selected = band[y0:y1, left:right]
                count = int(selected.sum())
                if count:
                    samples[index] += count
                    totals[index] += float(score[y0:y1, left:right][selected].sum(dtype=np.float64))
    metrics = [{"ssim": round(max(-1.0, min(1.0, total / count)), 6) if count else None, "ssim_samples": count}
               for total, count in zip(totals, samples)]
    for region, values in zip(regions, metrics[1:]):
        region.update(values)
    return metrics[0]


def _rgb(content):
    with Image.open(BytesIO(content)) as source:
        if source.width * source.height > MAX_PIXELS:
            raise ValueError("图片超出像素对比范围")
        rgba = source.convert("RGBA")
    background = Image.new("RGBA", rgba.size, "white")
    return Image.alpha_composite(background, rgba).convert("RGB")


def _box(region, width, height, *, percent=False, inset=0):
    values = [region.get(key, 0) for key in ("x", "y", "width", "height")]
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in values):
        return None
    x, y, w, h = values
    if w <= 0 or h <= 0:
        return None
    if percent:
        x, w, y, h = x * width / 100, w * width / 100, y * height / 100, h * height / 100
    left, top = max(0, math.ceil(x) + inset), max(0, math.ceil(y) + inset)
    right, bottom = min(width, math.floor(x + w) - inset), min(height, math.floor(y + h) - inset)
    return (left, top, right, bottom) if right > left and bottom > top else None


def _count(mask, box=None):
    return (mask.crop(box) if box else mask).histogram()[255]


def compare_pixels(design_image, screenshot, design, ignored_dynamic=(), *, threshold=COLOR_THRESHOLD):
    """Return counts plus a PNG. Percentages exclude paired dynamic interiors.

    Images share the top-left origin; missing image area always counts as changed.
    Only the intersection of paired masks is excluded, retaining moved edges.
    """
    if isinstance(threshold, bool) or not isinstance(threshold, int) or not 0 <= threshold < 255:
        raise ValueError("像素颜色容差必须为 0–254 的整数")
    expected, actual = _rgb(design_image), _rgb(screenshot)
    width, height = max(expected.width, actual.width), max(expected.height, actual.height)
    if width * height > MAX_PIXELS:
        raise ValueError("合并画布超过 2400 万像素，无法完成像素对比")
    expected_canvas, actual_canvas = Image.new("RGB", (width, height), "white"), Image.new("RGB", (width, height), "white")
    expected_canvas.paste(expected, (0, 0)); actual_canvas.paste(actual, (0, 0))
    expected_valid, actual_valid = Image.new("L", (width, height)), Image.new("L", (width, height))
    ImageDraw.Draw(expected_valid).rectangle((0, 0, expected.width - 1, expected.height - 1), fill=255)
    ImageDraw.Draw(actual_valid).rectangle((0, 0, actual.width - 1, actual.height - 1), fill=255)
    valid = ImageChops.lighter(expected_valid, actual_valid)
    overlap = ImageChops.darker(expected_valid, actual_valid)
    missing = ImageChops.difference(expected_valid, actual_valid)
    red, green, blue = ImageChops.difference(expected_canvas, actual_canvas).split()
    delta = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    changed = ImageChops.lighter(delta.point(lambda value: 255 if value > threshold else 0), missing)
    ignored = Image.new("L", (width, height))
    draw = ImageDraw.Draw(ignored)
    for item in ignored_dynamic:
        a = _box(item.get("design_region") or {}, *expected.size, percent=True, inset=1)
        b = _box(item.get("actual_region") or {}, *actual.size, percent=True, inset=1)
        if a and b:
            common = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
            if common[2] > common[0] and common[3] > common[1]:
                draw.rectangle((common[0], common[1], common[2] - 1, common[3] - 1), fill=255)
    ignored = ImageChops.darker(ignored, overlap)
    compared = ImageChops.subtract(valid, ignored)
    changed = ImageChops.darker(changed, compared)

    def stats(box=None):
        count, different, excluded = _count(compared, box), _count(changed, box), _count(ignored, box)
        return {"compared_pixels": count, "different_pixels": different, "ignored_pixels": excluded,
                "diff_percent": round(different / count * 100, 4) if count else None}

    regions, warnings = [], []
    nodes = design.get("nodes", [])
    root_id = nodes[0].get("id") if nodes else None
    candidates = [node for node in nodes[1:] if root_id and node.get("parent_id") == root_id]
    # Bound both row count and overlapping crops on unusually complex designs.
    area_budget = width * height * 4
    for node in candidates:
        box = _box(node, width, height)
        if not box:
            continue
        area = (box[2] - box[0]) * (box[3] - box[1])
        if sum(region["kind"] == "component" for region in regions) >= MAX_COMPONENT_REGIONS or area > area_budget:
            warnings.append("设计区域统计达到上限；整图与网格仍覆盖全部可比较像素。")
            break
        area_budget -= area
        regions.append({"id": "node:" + str(node.get("id", "")), "name": str(node.get("name") or "未命名区域"), "kind": "component",
                        "x": box[0], "y": box[1], "width": box[2] - box[0], "height": box[3] - box[1], **stats(box)})
    for row in range(GRID_SIZE):
        for column in range(GRID_SIZE):
            box = column * width // GRID_SIZE, row * height // GRID_SIZE, (column + 1) * width // GRID_SIZE, (row + 1) * height // GRID_SIZE
            if box[2] > box[0] and box[3] > box[1]:
                regions.append({"id": f"grid:{row}:{column}", "name": f"第 {row + 1} 行 · 第 {column + 1} 列", "kind": "grid",
                                "x": box[0], "y": box[1], "width": box[2] - box[0], "height": box[3] - box[1], **stats(box)})
    if expected.size != actual.size:
        warnings.append("两张图片尺寸不同，按共同左上角对齐；未缩放，单侧缺失区域计入差异。")
    similarity = _ssim(expected_canvas, actual_canvas, overlap, ignored, regions)
    if not similarity["ssim_samples"]:
        warnings.append("没有完整、未遮罩的 7×7 重叠窗口，SSIM 不可计算。")
    heatmap = Image.blend(actual_canvas, Image.new("RGB", (width, height), "white"), .82)
    strength = ImageChops.lighter(delta, missing)
    heat = Image.merge("RGB", (Image.new("L", (width, height), 255), strength.point(lambda value: 220 - value * 220 // 255),
                               strength.point(lambda value: 180 - value * 180 // 255)))
    heatmap.paste(heat, (0, 0), changed)
    heatmap.paste((192, 202, 214), (0, 0, width, height), ignored)
    output = BytesIO(); heatmap.save(output, format="PNG")
    content = output.getvalue()
    return {"status": "completed", "width": width, "height": height, "design_size": list(expected.size), "actual_size": list(actual.size),
            "color_threshold": threshold, "version": hashlib.sha256(content).hexdigest()[:24],
            "total_pixels": _count(valid), **stats(), **similarity, "ssim_window": SSIM_WINDOW, "regions": regions, "warnings": warnings}, content


def attach_pixel_diff(directory, index, design, result):
    metadata, content = compare_pixels((directory / f"design-{index}.png").read_bytes(),
                                       (directory / f"screenshot-{index}.png").read_bytes(), design, result.get("ignored_dynamic", []))
    # Content-addressed images keep old/in-flight responses consistent during recalibration.
    path = directory / f"diff-{index}-{metadata['version']}.png"
    if not path.is_file():
        path.write_bytes(content)
    result["pixel_diff"] = metadata


def render_pixel_report(result, heatmap=None):
    pixel = result.get("pixel_diff")
    if not pixel:
        return ""
    e = lambda value: escape(str(value), quote=True)
    percent = lambda value: "—（全部忽略）" if value is None else f"{value:.4f}%"
    score = lambda value: "—（无有效窗口）" if value is None else f"{value:.6f}"
    rows = "".join(f'<tr><td>{e(region["name"])}</td><td>{"设计区域" if region["kind"] == "component" else "页面网格"}</td>'
                   f'<td>{e(percent(region["diff_percent"]))}</td><td>{score(region["ssim"])}</td><td>{region["different_pixels"]:,} / {region["compared_pixels"]:,}</td></tr>'
                   for region in pixel["regions"])
    image = f'<img alt="像素差异热力图" src="data:image/png;base64,{base64.b64encode(heatmap).decode()}">' if heatmap else '<p>热力图文件已不可用，请重新对比。</p>'
    notes = "".join(f'<li>{e(note)}</li>' for note in pixel.get("warnings", []))
    return (f'<section class="pixel-diff"><style>.pixel-diff table{{width:100%;border-collapse:collapse}}.pixel-diff th,.pixel-diff td{{text-align:left;border-bottom:1px solid #e2e8f0;padding:8px}}.pixel-heatmap{{max-width:900px;border:1px solid #e2e8f0}}</style>'
            f'<h2>像素差异热力图、区域比例与 SSIM</h2><p>整图差异比例：<strong>{percent(pixel["diff_percent"])}</strong>；SSIM：<strong>{score(pixel["ssim"])}</strong>；'
            f'差异像素 {pixel["different_pixels"]:,} / 参与比较 {pixel["compared_pixels"]:,}；忽略 {pixel["ignored_pixels"]:,} 像素。</p>'
            '<p>红色越深表示颜色差异越大，蓝灰色表示忽略区域。图片按共同左上角对齐，不缩放；'
            f'任一 RGB 通道差值大于 {pixel["color_threshold"]} 计为差异。动态区域仅排除两侧内部重叠部分，保留边界及位移。</p>'
            '<p>区域按设计坐标计算，设计区域可能重叠；网格覆盖整张画布。差异比例用于复核，不直接判定业务失败。</p>'
            '<p>SSIM 为原图 RGB 通道 7×7 滑动窗口平均值，范围 −1 到 1，越接近 1 越相似；仅统计完整重叠且不接触动态遮罩的窗口。区域分数仅使用完整位于本区域内的窗口，高分不代表没有局部错误。</p>'
            f'<ul>{notes}</ul><div class="pixel-heatmap">{image}</div><table><thead><tr><th>区域</th><th>类型</th><th>差异比例</th>'
            f'<th>SSIM</th><th>差异 / 参与比较像素</th></tr></thead><tbody>{rows}</tbody></table></section>')
