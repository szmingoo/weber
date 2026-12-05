"""Measured Figma/DOM parity. Matching is explicit or uniquely anchored, never positional guessing."""
from __future__ import annotations

import math
import re

from app.services.design_comparison import SCOPE, SEVERITY
from app.services.dynamic_regions import dynamic_policy, merge_dynamic_checks

DOM_CAPTURE = r"""({rootSelector, aliases, autoIgnoreDynamic=false, dynamicSelectors=[]}) => {
  const roots = document.querySelectorAll(rootSelector);
  if (roots.length !== 1) throw new Error('页面区域必须唯一匹配一个 DOM 元素');
  const root = roots[0], viewportRoot = rootSelector === 'body' || rootSelector === 'html';
  const r0 = root.getBoundingClientRect();
  const origin = viewportRoot ? {x:0,y:0,width:innerWidth,height:innerHeight} : r0;
  const canvas = document.createElement('canvas'); canvas.width=canvas.height=1;
  const ctx = canvas.getContext('2d', {willReadFrequently:true});
  const rgba = value => { try { ctx.clearRect(0,0,1,1);ctx.fillStyle='rgba(0,0,0,0)';ctx.fillStyle=value;ctx.fillRect(0,0,1,1);return Array.from(ctx.getImageData(0,0,1,1).data); } catch { return null; } };
  const px = value => /^-?\d+(\.\d+)?px$/.test(value) ? parseFloat(value) : null;
  const uniq = s => {try{return document.querySelectorAll(s).length===1;}catch{return false;}};
  const selector = el => {
    for(const name of ['data-figma-id','data-testid','data-test-id','id']) {
      const value=el.getAttribute(name); if(!value)continue;
      const s='['+name+'="'+CSS.escape(value)+'"]'; if(uniq(s))return s;
    }
    const parts=[]; let item=el;
    while(item && item.nodeType===1){
      let s=item.localName; const parent=item.parentElement;
      if(parent){const siblings=Array.from(parent.children).filter(e=>e.localName===item.localName);if(siblings.length>1)s+=':nth-of-type('+(siblings.indexOf(item)+1)+')';}
      parts.unshift(s);const candidate=parts.join(' > ');if(uniq(candidate))return candidate;item=parent;
    }
    return parts.join(' > ');
  };
  const all=[root,...root.querySelectorAll('*')], elements=[];
  // Only semantic markers: never guess that arbitrary dates, numbers or images are dynamic.
  const automatic = ['time[datetime]', '[data-dynamic]:not([data-dynamic="false"])', '[data-ui-dynamic]:not([data-ui-dynamic="false"])', '[data-testid="timestamp"]',
    '.timestamp', '.session-id', '#session-id', '[data-testid="session-id"]', '[data-testid="sessionId"]', '[data-testid="avatar"]', '[data-session-id]',
    '.avatar', '.ant-avatar', '.user-avatar', 'img[alt="头像"]'];
  const rules=[...new Set([...(autoIgnoreDynamic?automatic:[]), ...dynamicSelectors])];
  const dynamicRules=[], dynamicErrors=[], marked=new Map();
  for(const rule of rules){try{const matches=[...document.querySelectorAll(rule)].filter(e=>e===root||root.contains(e));
    for(const match of matches){if(!marked.has(match))marked.set(match,[]);marked.get(match).push(rule);}
    dynamicRules.push({rule, matches:matches.length, elements:matches});}catch{dynamicErrors.push(rule);}}
  let scanned=0;
  for(const el of all){
    if(++scanned>12000 || elements.length>=1200)break;
    if(['SCRIPT','STYLE','META','LINK','NOSCRIPT','HEAD','TITLE'].includes(el.tagName))continue;
    const s=getComputedStyle(el), r=el.getBoundingClientRect();
    const visible=s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0;
    const anchored=el.hasAttribute('data-figma-id')||el.hasAttribute('data-testid')||el.id;
    if(!visible && !anchored)continue;
    if(visible && (r.right<origin.x||r.bottom<origin.y||r.left>origin.x+origin.width||r.top>origin.y+origin.height))continue;
    const secret=el.tagName==='INPUT'&&el.type==='password';
    const input=el.tagName==='INPUT'||el.tagName==='TEXTAREA';
    const placeholderShown=input&&!el.value&&!!el.getAttribute('placeholder');
    const textStyle=placeholderShown?getComputedStyle(el,'::placeholder'):s;
    let text=secret?'':(input?(el.value||el.getAttribute('placeholder')||''):(el.innerText||el.textContent||''));
    if(text.length>2500)text=text.slice(0,2500);
    const selectedAliases=[];
    for(const a of aliases||[]){try{const matches=document.querySelectorAll(a);if(matches.length===1&&matches[0]===el)selectedAliases.push(a);}catch{}}
    const props={width:r.width,height:r.height,x:r.x-origin.x,y:r.y-origin.y,text,visible,
      sensitive:secret,color:rgba(textStyle.color),backgroundColor:rgba(s.backgroundColor),opacity:parseFloat(s.opacity),
      fontSize:px(textStyle.fontSize),fontWeight:parseFloat(textStyle.fontWeight)||textStyle.fontWeight,fontFamily:textStyle.fontFamily,
      lineHeight:px(s.lineHeight),letterSpacing:s.letterSpacing==='normal'?0:px(s.letterSpacing),textAlign:s.textAlign==='start'?(s.direction==='rtl'?'right':'left'):s.textAlign==='end'?(s.direction==='rtl'?'left':'right'):s.textAlign,
      paddingTop:px(s.paddingTop),paddingRight:px(s.paddingRight),paddingBottom:px(s.paddingBottom),paddingLeft:px(s.paddingLeft),
      borderTopWidth:px(s.borderTopWidth),borderRightWidth:px(s.borderRightWidth),borderBottomWidth:px(s.borderBottomWidth),borderLeftWidth:px(s.borderLeftWidth),
      borderTopColor:rgba(s.borderTopColor),borderRightColor:rgba(s.borderRightColor),borderBottomColor:rgba(s.borderBottomColor),borderLeftColor:rgba(s.borderLeftColor),
      radiusTopLeft:px(s.borderTopLeftRadius),radiusTopRight:px(s.borderTopRightRadius),radiusBottomRight:px(s.borderBottomRightRadius),radiusBottomLeft:px(s.borderBottomLeftRadius),
      gap:s.gap==='normal'?0:px(s.gap),backgroundImage:s.backgroundImage,boxShadow:s.boxShadow,
      disabled:el.matches(':disabled')||el.getAttribute('aria-disabled')==='true',
      checked:el.checked===true||el.getAttribute('aria-checked')==='true',
      placeholder:el.getAttribute('placeholder')||'',boxSizing:s.boxSizing,display:s.display,overflow:s.overflow};
    // body/html represent the screenshot viewport, not their content-height box.
    // Collapsed margins must not offset every child measurement from the frame.
    if(viewportRoot&&el===root)Object.assign(props,{x:0,y:0,width:innerWidth,height:innerHeight});
    const dynamicSet=new Set();
    for(let ancestor=el;ancestor;ancestor=ancestor.parentElement){for(const rule of marked.get(ancestor)||[])dynamicSet.add(rule);if(ancestor===root)break;}
    const dynamic=[...dynamicSet];
    elements.push({selector:selector(el),aliases:selectedAliases,dynamic,dynamic_format:(el.getAttribute('data-dynamic-format')||el.getAttribute('data-ui-dynamic-format')||'').slice(0,120),figma_id:el.getAttribute('data-figma-id')||'',
      testid:el.getAttribute('data-testid')||el.getAttribute('data-test-id')||'',id:el.id||'',
      name:(el.getAttribute('aria-label')||el.getAttribute('title')||text||el.localName).slice(0,160),tag:el.localName,
      role:el.getAttribute('role')||'',parent:el.parentElement?selector(el.parentElement):null,properties:props});
  }
  return {width:origin.width,height:origin.height,viewport:{width:innerWidth,height:innerHeight,device_scale_factor:devicePixelRatio},
    root_selector:rootSelector,root_is_viewport:viewportRoot,elements,truncated:scanned<all.length,
    dynamic_rules:dynamicRules.map(({rule,matches})=>({rule,matches,automatic:automatic.includes(rule)&&autoIgnoreDynamic})),dynamic_errors:dynamicErrors,
    unsupported:elements.filter(e=>['canvas','iframe','video','img','svg'].includes(e.tag)).map(e=>({selector:e.selector,tag:e.tag}))};
}"""

METRICS = {
    "width": ("宽度", "size", "px"), "height": ("高度", "size", "px"), "x": ("横向位置", "alignment", "px"), "y": ("纵向位置", "alignment", "px"),
    "paddingTop": ("上内边距", "spacing", "px"), "paddingRight": ("右内边距", "spacing", "px"), "paddingBottom": ("下内边距", "spacing", "px"), "paddingLeft": ("左内边距", "spacing", "px"), "gap": ("子元素间距", "spacing", "px"),
    "radiusTopLeft": ("左上圆角", "shape", "px"), "radiusTopRight": ("右上圆角", "shape", "px"), "radiusBottomRight": ("右下圆角", "shape", "px"), "radiusBottomLeft": ("左下圆角", "shape", "px"),
    "fontSize": ("字号", "typography", "px"), "fontWeight": ("字重", "typography", ""), "fontFamily": ("字体", "typography", ""),
    "lineHeight": ("行高", "typography", "px"), "letterSpacing": ("字间距", "typography", "px"), "textAlign": ("文字对齐", "typography", ""),
    "text": ("文字内容", "content", ""), "color": ("文字颜色", "color", "RGBA"), "backgroundColor": ("背景颜色", "color", "RGBA"), "opacity": ("不透明度", "color", ""),
    "visible": ("可见状态", "state", ""), "backgroundImage": ("背景图像", "asset", ""), "boxShadow": ("阴影", "shape", ""),
    "disabled": ("禁用状态", "state", ""), "checked": ("选中状态", "state", ""),
}
for _side, _label in (("Top", "上"), ("Right", "右"), ("Bottom", "下"), ("Left", "左")):
    METRICS[f"border{_side}Width"] = (_label + "边框宽度", "shape", "px")
    METRICS[f"border{_side}Color"] = (_label + "边框颜色", "color", "RGBA")


def paint_color(paints):
    visible = [paint for paint in paints or [] if paint.get("visible", True)]
    if not visible:
        return [0, 0, 0, 0]
    if len(visible) != 1 or visible[0].get("type") != "SOLID":
        return None
    paint = visible[0]
    color = paint.get("color", {})
    return [round(max(0, min(1, color.get(key, 0))) * 255) for key in ("r", "g", "b")] + [round(color.get("a", 1) * paint.get("opacity", 1) * 255)]


def expected_properties(node):
    props, pending = {"visible": True, "opacity": node.get("opacity", 1)}, []
    for name, variant in node.get("componentProperties", {}).items():
        value = str(variant.get("value", "")).casefold()
        if name.split("#")[0].casefold() in {"disabled", "禁用"} and value in {"true", "false"}:
            props["disabled"] = value == "true"
        elif name.split("#")[0].casefold() in {"checked", "选中"} and value in {"true", "false"}:
            props["checked"] = value == "true"
        elif name.split("#")[0].casefold() in {"state", "状态"} and value in {"disabled", "enabled", "禁用", "可用"}:
            props["disabled"] = value in {"disabled", "禁用"}
    if node.get("type") == "TEXT":
        if node.get("styleOverrideTable"):
            pending.append("富文本混合样式转视觉核验，DOM 仅核验基础样式与文案")
        for source, dest in (("characters", "text"), ("fontSize", "fontSize"), ("fontWeight", "fontWeight"), ("fontFamily", "fontFamily"), ("lineHeightPx", "lineHeight"), ("letterSpacing", "letterSpacing")):
            if source in node:
                props[dest] = node[source]
        if "textAlignHorizontal" in node:
            props["textAlign"] = {"JUSTIFIED": "justify"}.get(node["textAlignHorizontal"], node["textAlignHorizontal"].lower())
        if "fills" in node:
            color = paint_color(node["fills"])
            if color is not None:
                props["color"] = color
            else:
                pending.append("文字使用渐变或多重填充，转视觉核验")
        pending.append("文字实际字形、换行与文字框几何转视觉核验，避免将 Figma 字形边界当成 DOM 行框")
    else:
        for metric, sizing in (("width", "layoutSizingHorizontal"), ("height", "layoutSizingVertical")):
            if node.get(sizing) not in {"HUG", "FILL"}:
                props[metric] = node[metric]
            else:
                pending.append(("宽度" if metric == "width" else "高度") + "为自适应布局，转视觉核验其实际排布")
        for metric in ("paddingTop", "paddingRight", "paddingBottom", "paddingLeft"):
            if metric in node:
                props[metric] = node[metric]
        if node.get("layoutMode") in {"HORIZONTAL", "VERTICAL"} and "itemSpacing" in node:
            props["gap"] = node["itemSpacing"]
        radii = node.get("rectangleCornerRadii") or [node.get("cornerRadius", 0)] * 4
        props.update(zip(("radiusTopLeft", "radiusTopRight", "radiusBottomRight", "radiusBottomLeft"), radii))
        if "fills" in node:
            color = paint_color(node["fills"])
            if color is not None:
                props["backgroundColor"] = color
                props["backgroundImage"] = "none"
            else:
                pending.append("背景使用渐变/图片/多重填充，转视觉核验")
        stroke = paint_color(node.get("strokes"))
        weight = node.get("strokeWeight", 0) if stroke and stroke[3] else 0
        for side in ("Top", "Right", "Bottom", "Left"):
            props[f"border{side}Width"] = weight
            if weight and stroke is not None:
                props[f"border{side}Color"] = stroke
        if node.get("effects"):
            pending.append("阴影/模糊效果转视觉核验")
        else:
            props["boxShadow"] = "none"
    if "opacity" in node:
        props["opacity"] = node["opacity"]
    if node.get("type") in {"VECTOR", "BOOLEAN_OPERATION", "STAR", "ELLIPSE", "LINE"}:
        pending.append("矢量/图标轮廓转视觉核验")
    return props, pending


def normalized_text(value):
    return re.sub(r"\s+", " ", str(value)).strip()


def region(box, width, height):
    x, y = max(0, box.get("x", 0)), max(0, box.get("y", 0))
    w = min(box.get("width", 0), width - x)
    h = min(box.get("height", 0), height - y)
    if width <= 0 or height <= 0 or w <= 0 or h <= 0:
        return None
    return {"x": x / width * 100, "y": y / height * 100, "width": w / width * 100, "height": h / height * 100}


def _equal(metric, expected, actual, tolerance):
    if metric == "text":
        return normalized_text(expected) == normalized_text(actual), None
    if metric == "fontFamily":
        first = lambda value: str(value).split(",")[0].strip().strip("\"'").casefold()
        return first(expected) == first(actual), None
    if isinstance(expected, list):
        return isinstance(actual, list) and len(expected) == len(actual) and all(abs(a - b) <= 1 for a, b in zip(expected, actual)), None
    if isinstance(expected, bool):
        return expected is actual, None
    if isinstance(expected, (int, float)):
        if not isinstance(actual, (int, float)) or not math.isfinite(actual):
            return False, None
        delta = round(actual - expected, 3)
        allowed = 0 if metric == "fontWeight" else .01 if metric == "opacity" else tolerance
        return abs(delta) <= allowed, delta
    return str(expected).casefold() == str(actual).casefold(), None


def compare_dom(design, snapshot, bindings=None, tolerance=1):
    bindings = bindings or {}
    elements = snapshot.get("elements", [])
    measurements, issues, pending, ignored = [], [], [], []
    nodes = design.get("nodes", [])
    nodes_by_id = {node["id"]: node for node in nodes if node.get("id")}
    pairs = {}
    for offset, node in enumerate(nodes):
        node_id = node.get("id") or f"node-{offset}"
        explicit = bindings.get(node_id)
        if explicit:
            candidates = [e for e in elements if e["selector"] == explicit or explicit in e.get("aliases", [])]
            method = "explicit"
        else:
            candidates = [e for e in elements if e.get("figma_id") == node_id]
            method = "data-figma-id"
            if not candidates and node.get("name"):
                candidates = [e for e in elements if node["name"] in {e.get("testid"), e.get("id")}]
                method = "testid/id"
            if not candidates and node.get("type") == "TEXT" and normalized_text(node.get("characters", "")):
                candidates = [e for e in elements if normalized_text(e.get("properties", {}).get("text", "")) == normalized_text(node["characters"])]
                # Prefer a unique deepest text-bearing element; never pick one of repeated labels.
                parents = {e.get("parent") for e in candidates}
                candidates = [e for e in candidates if e["selector"] not in parents]
                method = "unique-exact-text"
            if offset == 0 and not candidates:
                candidates = [e for e in elements if e["selector"] == snapshot.get("root_selector") or (snapshot.get("root_selector") in {"body", "html"} and e.get("tag") == snapshot["root_selector"])]
                method = "capture-root"
        if len(candidates) != 1:
            pending.append({"node_id": node_id, "name": node.get("name", node_id), "reason": "未找到唯一 DOM 对应关系，转视觉核验", "selector": explicit or "", "kind": "mapping"})
            continue
        element = candidates[0]
        pairs[node_id] = element
    for offset, node in enumerate(nodes):
        node_id = node.get("id") or f"node-{offset}"
        element = pairs.get(node_id)
        if not element:
            continue
        explicit = bindings.get(node_id)
        method = "explicit" if explicit else "capture-root" if offset == 0 and element.get("tag") == snapshot.get("root_selector") else "stable-anchor/text"
        expected, unavailable = expected_properties(node)
        if method == "capture-root" and snapshot.get("root_is_viewport"):
            expected.pop("width", None); expected.pop("height", None)
        actual = dict(element.get("properties", {}))
        dynamic = element.get("dynamic", [])
        content = []
        if dynamic and node.get("type") == "TEXT":
            expected.pop("text", None)
            content.append("text")
        if dynamic and (element.get("tag") in {"img", "svg", "video", "canvas"} or "url(" in str(actual.get("backgroundImage", ""))):
            expected.pop("backgroundImage", None)
            content.append("image")
        if content:
            ignored.append({"node_id": node_id, "name": node.get("name", node_id), "selector": element["selector"], "rules": dynamic,
                            "review_policy": dynamic_policy(node, element, content),
                            "content": content, "design_region": region(node, design["width"], design["height"]),
                            "actual_region": region(element["properties"], snapshot["width"], snapshot["height"])})
        if actual.get("sensitive"):
            expected.pop("text", None)
            pending.append({"node_id": node_id, "name": node.get("name", node_id), "reason": "密码内容不导出，掩码显示状态转视觉核验", "kind": "property"})
        if node.get("layoutMode") in {"HORIZONTAL", "VERTICAL"}:
            # Figma auto-layout spacing describes visible geometry. CSS may implement it
            # using gap, child margins or wrappers, so compare the matched child boxes.
            for metric in ("paddingTop", "paddingRight", "paddingBottom", "paddingLeft", "gap"):
                expected.pop(metric, None)
            children = [n for n in nodes if n.get("parent_id") == node_id and n.get("type") != "TEXT"]
            pending.append({"node_id": node_id, "name": node.get("name", node_id), "reason": "自动布局留白转视觉核验；已匹配子元素的位置及可靠间距另行实测，避免 CSS gap/margin 实现差异造成误报", "kind": "property"})
            if len(children) >= 2 and all(n.get("id") in pairs for n in children):
                axis, extent = ("x", "width") if node["layoutMode"] == "HORIZONTAL" else ("y", "height")
                ordered = sorted(children, key=lambda n: n[axis])
                design_gaps = [b[axis] - a[axis] - a[extent] for a, b in zip(ordered, ordered[1:])]
                actual_boxes = [pairs[n["id"]]["properties"] for n in ordered]
                actual_gaps = [b[axis] - a[axis] - a[extent] for a, b in zip(actual_boxes, actual_boxes[1:])]
                if max(design_gaps) - min(design_gaps) <= .1 and max(actual_gaps) - min(actual_gaps) <= tolerance:
                    expected["gap"], actual["gap"] = design_gaps[0], sum(actual_gaps) / len(actual_gaps)
                else:
                    pending.append({"node_id": node_id, "name": node.get("name", node_id), "reason": "子元素间距不均匀或有换行，转视觉核验", "kind": "property"})
        for reason in unavailable:
            if "image" in content and "图片/多重填充" in reason and all(p.get("type") == "IMAGE" for p in node.get("fills", []) if p.get("visible", True)):
                continue
            if "text" in content and reason.startswith("文字实际字形"):
                reason = "动态文字内容已忽略，文字区域边界及排布继续转视觉核验"
            pending.append({"node_id": node_id, "name": node.get("name", node_id), "reason": reason, "kind": "property"})
        if not actual.get("visible", True):
            expected = {"visible": True}
        parent = nodes_by_id.get(node.get("parent_id"))
        if parent and parent["id"] in pairs and node.get("type") != "TEXT":
            parent_actual = pairs[parent["id"]]["properties"]
            expected.update(x=node["x"] - parent["x"], y=node["y"] - parent["y"])
            actual = {**actual, "x": actual["x"] - parent_actual["x"], "y": actual["y"] - parent_actual["y"]}
        for metric, target in expected.items():
            if metric not in METRICS:
                continue
            value = actual.get(metric)
            if value is None:
                pending.append({"node_id": node_id, "name": node.get("name", node_id), "reason": METRICS[metric][0] + "无法从 DOM 可靠读取，转视觉核验", "kind": "property"})
                continue
            if METRICS[metric][2] == "RGBA" and isinstance(target, list) and isinstance(value, list) and (target[3] < 255 or value[3] < 255):
                pending.append({"node_id": node_id, "name": node.get("name", node_id), "reason": METRICS[metric][0] + "涉及透明叠加，单一 CSS 色值不足以表示最终颜色，转视觉核验", "kind": "property"})
                continue
            equal, delta = _equal(metric, target, value, tolerance)
            label, category, unit = METRICS[metric]
            measurement = {"node_id": node_id, "name": node.get("name", node_id), "selector": element["selector"], "metric": metric, "property": label, "expected": target, "actual": value, "delta": delta, "unit": unit, "passed": equal, "matched_by": method,
                           "design_region": region(node, design["width"], design["height"])}
            measurements.append(measurement)
            if equal:
                continue
            severity = "high" if metric in {"visible", "text"} else "medium"
            issues.append({"id": len(issues) + 1, "category": category, "severity": severity, "title": f"{node.get('name', node_id)} · {label}不一致",
                           "location": element["selector"], "expected": f"{label}：{target}{unit}", "actual": f"DOM 实测：{value}{unit}" + (f"，偏差 {delta:+g}{unit}" if delta is not None else ""),
                           "suggestion": f"检查该元素的{label}及其布局/样式，调整到设计值。", "source": "dom", "measurement": measurement,
                           "design_region": region(node, design["width"], design["height"]), "actual_region": region(element["properties"], snapshot["width"], snapshot["height"])})
    if design.get("nodes_truncated"):
        pending.append({"node_id": "", "name": "设计节点采集", "reason": "设计节点超过 600 个，未采集节点转视觉核验", "kind": "capture"})
    if snapshot.get("truncated"):
        pending.append({"node_id": "", "name": "页面采集", "reason": "DOM 数量超过采集上限，未采集区域转视觉核验", "kind": "capture"})
    ignored_images = {item["selector"] for item in ignored if "image" in item["content"]}
    for unsupported in snapshot.get("unsupported", []):
        if unsupported["selector"] in ignored_images:
            continue
        pending.append({"node_id": "", "name": unsupported["selector"], "reason": unsupported["tag"] + "内部图像/图形内容转视觉核验", "kind": "visual"})
    warnings = []
    for rule in snapshot.get("dynamic_rules", []):
        if not rule["matches"] and not rule.get("automatic"):
            warnings.append(f"动态区域选择器未匹配：{rule['rule']}")
    paired = {item["selector"] for item in ignored}
    for element in elements:
        if element.get("dynamic") and element["selector"] not in paired and (element.get("tag") == "img" or not any(e.get("parent") == element["selector"] for e in elements)):
            pending.append({"node_id": "", "name": element["selector"], "kind": "dynamic-mapping", "reason": "动态内容缺少唯一设计节点映射，尚未忽略；请校准元素映射后重新对比"})
    dynamic_review, _ = merge_dynamic_checks(ignored)
    return {"summary": f"DOM 已核验 {len(pairs)}/{len(nodes)} 个设计节点、{len(measurements)} 项属性，发现 {len(issues)} 项实测差异；{len(pending)} 项转视觉核验。",
            "issues": issues, "measurements": measurements, "pending": pending, "warnings": warnings, "scope": SCOPE, "excluded": [], "measurement_source": "dom",
            "ignored_dynamic": ignored, "dynamic_rules": snapshot.get("dynamic_rules", []), "dynamic_review": dynamic_review,
            "coverage": {"total_nodes": len(nodes), "matched_nodes": len(pairs), "properties": len(measurements), "pending": len(pending)},
            "counts": {level: sum(issue["severity"] == level for issue in issues) for level in SEVERITY},
            "limitation": "DOM 数据为实际 CSS 像素；未匹配节点及图像/矢量内容由视觉模型补充，报告逐条标注来源。"}


def merge_visual(dom_report, visual_report):
    """DOM wins: visual findings cannot override an already measured node/property category."""
    issues = list(dom_report["issues"])
    checked = {(m["node_id"], m["metric"]) for m in dom_report["measurements"]}
    measured_regions = {}
    for item in dom_report["measurements"]:
        measured_regions.setdefault(item["metric"], []).append(item.get("design_region"))
    suppressed = []
    for issue in visual_report.get("issues", []):
        ignored = next((item for item in dom_report.get("ignored_dynamic", []) if _ignored_content(issue, item)), None)
        if ignored:
            suppressed.append({**issue, "reason": "动态区域内容已按规则忽略，布局与 CSS 属性仍以实测及视觉核验为准"})
            continue
        r = issue.get("design_region")
        duplicate = bool(issue.get("node_id") and issue.get("metric") and (issue["node_id"], issue["metric"]) in checked)
        # Unspecified visual effects remain reviewable: matching a box alone does not
        # prove typography, occlusion or artwork was measured by the DOM.
        metric = issue.get("metric") or {"content": "text"}.get(issue["category"])
        for old in measured_regions.get(metric, []):
            if r and old and all(abs(r[key] - old[key]) < 3 for key in ("x", "y", "width", "height")):
                duplicate = True
        if not duplicate:
            issues.append({**issue, "source": "visual", "requires_review": True})
        else:
            suppressed.append({**issue, "reason": "相同元素的具体属性已有 DOM 实测，采用 DOM 结论"})
    dynamic_review, dynamic_issues = merge_dynamic_checks(dom_report.get("ignored_dynamic", []), visual_report)
    issues.extend(dynamic_issues)
    for index, issue in enumerate(issues, 1):
        issue["id"] = index
    visual_summary = (f"视觉模型发现的 {len(suppressed)} 项判断已按 DOM 实测或动态区域规则处理；保留 {sum(i.get('source') == 'visual' for i in issues)} 项视觉差异供复核。" if suppressed else visual_report.get("summary", ""))
    return {**dom_report, "issues": issues, "visual_summary": visual_summary, "visual_suppressed": suppressed,
            "warnings": dom_report.get("warnings", []) + visual_report.get("warnings", []),
            "counts": {level: sum(issue["severity"] == level for issue in issues) for level in SEVERITY},
            "visual_checked": True, "dynamic_review": dynamic_review}


def _ignored_content(issue, ignored):
    """Suppress only content within a paired region. Layout/style findings always survive."""
    if issue.get("metric") not in {None, "text", "backgroundImage"}:
        return False
    kind = {"content": "text", "asset": "image"}.get(issue.get("category"))
    if kind not in ignored["content"]:
        return False
    if issue.get("node_id"):
        return issue["node_id"] == ignored["node_id"]
    found = False
    for side in ("design_region", "actual_region"):
        box, outer = issue.get(side), ignored.get(side)
        if box:
            if not outer or any(box[k] < outer[k] - .2 for k in ("x", "y")) or any(box[k] + box[s] > outer[k] + outer[s] + .2 for k, s in (("x", "width"), ("y", "height"))):
                return False
            found = True
    return found
