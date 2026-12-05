"""Frame comparison acceptance checks: isolated PostgreSQL schema and read-only remote fixtures."""
import asyncio
import copy
import gzip
import hashlib
import itertools
import importlib
import json
import secrets
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.main import app
from app.models import ClientReparseRun, FrameComparisonRun, FrameReparseRun, FrameUploadFile, FrameUploadTask, PlatformRoleModuleVisibility, PlatformUser, TaskExecution, TestTask, TaskType
from app.services import comparison_environment as env
from app.services import frame_comparison as service
from app.services import frame_comparison_fields as fields
from app.services.frame_upload_storage import ensure_frame_directories, resolve_file
from app.services.schedule_timing import shanghai_now

CONTENT = b"same original CAD file in the two configured environments"
BASE_URL = "/api/frame-upload"


def parsed_fixture():
    return {"layerStyles": [{"name": "0", "colorIndex": 7, "lineTypeName": "Continuous", "lineWeight": -3},
                            {"name": "DIM", "colorIndex": 3, "lineTypeName": "CENTER", "lineWeight": 13}],
            "textStyles": [{"name": "Standard", "isDefault": True, "fileName": "isocp", "bigFileName": "intecad.shx", "textHeight": 0, "widthFactor": 0.707, "oblique": 0}],
            "dimStyles": [{"name": "INTE-1", "isDefault": True, "color": {"dimclrd": 1, "dimclre": 1, "dimclrt": 3},
                           "dimensionLine": {"dimlwd": -2}, "dimdli": 10,
                           "extensionLine": {"dimlwe": -2, "dimexe": 3, "dimexo": 0, "dimfxlon": False, "dimfxl": 1},
                           "arrow": {"dimasz": 3}, "text": {"styleName": "Standard", "dimtxt": 3.5, "dimtih": False, "dimtoh": True}}]}


def normalized_fixture():
    parsed = parsed_fixture()
    return {"technical": [{"name": "限位块01", "matchNames": ["限位块"], "projectionTypes": ["All"], "symmetryTypes": ["All"], "applyStates": ["StaticState"], "colors": []}],
            "layers": parsed["layerStyles"], "text": parsed["textStyles"], "dimension": parsed["dimStyles"]}


def pure_checks():
    a, b = normalized_fixture(), normalized_fixture()
    b["layers"].reverse()
    b["text"][0]["textHeight"] = 0.0
    b["dimension"][0]["dimensionLine"]["dimltype"] = "Continuous"
    b["dimension"][0]["arrow"].update(dimblk1="_Closed", dimblk2="_Closed")
    report = fields.compare_snapshots(a, b)
    assert not report["has_differences"]
    assert not report["sections"]["styles"]["dimension"]["source_only"]
    assert not report["sections"]["styles"]["text"]["source_only"]
    b["dimension"][0]["dimensionLine"]["dimlwd"] = 0
    b["dimension"][0]["text"]["dimtoh"] = False
    b["layers"][0]["colorIndex"] = 0
    report = fields.compare_snapshots(a, b)
    paths = [f["path"] for r in report["sections"]["styles"]["dimension"]["records"] for f in r["fields"] if f["different"]]
    assert "标注样式-尺寸线-线宽" in paths and "标注样式-文字-文字对齐" in paths
    assert report["sections"]["layers"]["records"][0]["name"] == "DIM"
    b["layers"].append({"name": "右侧新增", "colorIndex": 1, "lineTypeName": "Continuous", "lineWeight": -3})
    assert fields.compare_snapshots(a, b)["sections"]["layers"]["right_count"] == 3
    a["layers"].append({"name": "左侧新增", "colorIndex": 7, "lineTypeName": "Continuous", "lineWeight": -3})
    b["layers"].append({"name": "右侧新增2", "colorIndex": 3, "lineTypeName": "Continuous", "lineWeight": -3})
    layers = fields.compare_snapshots(a, b)["sections"]["layers"]
    assert (layers["left_count"], layers["right_count"]) == (3, 4)
    assert {(record["name"], record["kind"]) for record in layers["records"] if record["kind"] != "changed"} == {
        ("左侧新增", "left_only"), ("右侧新增", "right_only"), ("右侧新增2", "right_only")}
    assert fields.js_truthy([]) and fields.js_truthy({}) and not fields.js_truthy(0)
    duplicate = normalized_fixture(); duplicate["layers"].append(copy.deepcopy(duplicate["layers"][0]))
    try:
        fields.compare_snapshots(a, duplicate)
        raise AssertionError("Duplicate layer names must not be silently matched")
    except ValueError as exc:
        assert "重名" in str(exc)
    for pair, expected in [((False, False), "aligned"), ((True, True), "horizontal"), ((False, True), "iso"), ((True, False), "true|")]:
        value = fields.normalized(dict(zip(("dimtih", "dimtoh"), pair)), fields.DIMENSION[-2])
        assert value == expected
    mapping = {"temporary-left-id": {"node": "零件", "node_type": "part", "projection": "part", "name": "零件图"},
               "temporary-right-id": {"node": "零件", "node_type": "part", "projection": "part", "name": "零件图"}}
    left_node = fields.technical_row({"name": "piece"}, {"nodeProjectionTypes": ["temporary-left-id"]}, [], mapping)
    right_node = fields.technical_row({"name": "piece"}, {"nodeProjectionTypes": ["temporary-right-id"]}, [], mapping)
    field = fields.TECHNICAL[2]
    assert fields.stable(fields.field_value(left_node, field)["value"]) == fields.stable(fields.field_value(right_node, field)["value"])
    legacy = fields.technical_row({"name": "piece"}, {"projectionTypes": ["Part"]}, [], {"temporary-left-id": mapping["temporary-left-id"]})
    assert fields.field_value(legacy, field)["value"] == fields.field_value(left_node, field)["value"]
    print("PASS normalization: JS defaults, zero/false, integer/float, layer-name matching, alignment and exact difference paths")


def source_only_checks():
    """Raw field structure differences with identical page values are simply 无差异, not report entries."""
    left, right = normalized_fixture(), normalized_fixture()
    # Same page value "所有", but one side carries an extra nodeProjectionTypes key in the raw object.
    left["technical"][0]["_projection_raw"] = {"projectionTypes": ["All"]}
    right["technical"][0]["_projection_raw"] = {"projectionTypes": ["All"], "nodeProjectionTypes": ["All"]}
    report = fields.compare_snapshots(left, right)
    assert not report["has_differences"], report
    groups = [report["sections"]["technical"], report["sections"]["layers"],
              report["sections"]["styles"]["text"], report["sections"]["styles"]["dimension"]]
    for group in groups:
        assert not group["records"] and not group["source_only"] and group["difference_count"] == 0, group["title"]
    right["technical"][0]["layoutArea"] = "A区"
    changed = fields.compare_snapshots(left, right)
    assert changed["has_differences"], "A real page-value difference must still be reported"
    assert all("raw_different" not in field for record in changed["sections"]["technical"]["records"]
               for field in record["fields"]), "New reports must not carry raw_different"
    print("PASS identical page values with different raw field structures are not listed; real differences stay")


def projection_config_checks():
    """Read node settings from every config the page merges; never fail on a bad config."""
    standard = {"id": "std", "rootId": "root", "manufacturerStandardLibraryBranch": "branch",
                "manufacturerStandardLibraryDrawingJsonUrl": "root/drawing.json", "spaceConfig": "root/space.json"}
    rows = {"root": [{"id": "root"}],
            "branch": [{"id": "branch", "branchSettingConfig": "root/branch.json"}], "std": [standard]}
    docs = {"root/drawing.json": {"strategys": {}},
            "root/space.json": {"strategys": {"nodeTypeProjectionSettings": [
                {"name": "零件", "nodeType": "part", "projectSettings": [
                    {"key": "space-node", "projectType": "part", "projectTypeName": "零件图"}]}]}},
            "root/branch.json": {"standard": {"partTemplate": {"strategys": {"partType": [
                {"name": "装配", "projectSettings": [
                    {"key": "branch-node", "projectType": "assembly", "projectTypeName": "装配图"}]}]}}}}}
    catalog = lambda source, body: rows.get(str(body["id"]), [])
    with patch.object(service, "catalog", side_effect=catalog), \
         patch.object(service, "read_json", side_effect=lambda source, address: docs[address]):
        mapping = service.projection_mapping({"api_base": "x"}, standard)
    assert set(mapping) == {"space-node", "branch-node"}, mapping
    assert mapping["space-node"]["projection"] == "part" and mapping["branch-node"]["projection"] == "assembly"

    def failing_read(source, address):
        if address == "root/branch.json":
            raise RuntimeError("oss timeout")
        return docs[address]
    with patch.object(service, "catalog", side_effect=catalog), \
         patch.object(service, "read_json", side_effect=failing_read):
        partial = service.projection_mapping({"api_base": "x"}, standard)
    assert set(partial) == {"space-node"}, partial
    print("PASS projection configs read from standard/root/branch resources and any strategy group; unreadable configs skipped")


def unmapped_node_checks():
    """An unmapped/malformed drawing-type node must never interrupt a comparison."""
    node = "2ba57af474da48e0b6669e36d190a6d0"
    left_match = {"matchNames": ["限位块"], "projectionTypes": ["All"], "nodeProjectionTypes": [node]}
    right_match = {"matchNames": ["限位块"], "projectionTypes": ["All"]}

    def snapshot(match, mapping=None):
        data = normalized_fixture()
        data["technical"] = [fields.technical_row({"name": "限位块01"}, match, [], mapping)]
        return data

    report = fields.compare_snapshots(snapshot(left_match), snapshot(right_match))
    assert report["has_differences"], "A changed drawing type must still be reported"
    differences = [f for r in report["sections"]["technical"]["records"] for f in r["fields"] if f["different"]]
    assert [f["path"] for f in differences] == ["技术要求-图纸类型"], differences
    assert "未识别图纸类型" in differences[0]["left"]["display"] and node in differences[0]["left"]["display"]
    assert differences[0]["right"]["display"] == "所有"
    assert not fields.compare_snapshots(snapshot(left_match), snapshot(left_match))["has_differences"]
    mapping = {"left-node": {"node": "零件", "node_type": "part", "projection": "part", "name": "零件图"},
               "right-node": {"node": "零件", "node_type": "part", "projection": "part", "name": "零件图"}}
    assert not fields.compare_snapshots(
        snapshot({**left_match, "nodeProjectionTypes": ["left-node"]}, mapping),
        snapshot({**right_match, "nodeProjectionTypes": ["right-node"]}, mapping))["has_differences"]
    bad = snapshot({"matchNames": ["限位块"], "projectionTypes": ["All"], "nodeProjectionTypes": {"bad": True}})
    assert fields.compare_snapshots(bad, snapshot(right_match))["has_differences"]
    print("PASS unresolved/malformed drawing-type nodes never interrupt comparison; mapped nodes still use business identity")


def malformed_node_snapshot_checks():
    """A bad node payload must not abort the read phase of a real comparison run."""
    resource = {"id": "tpl", "name": "frame", "dwgTemplateParsed": "root/parsed.json"}
    records = [{"resource": {"id": "legend", "name": "限位块09", "dwgLegendMatches": "root/match.json"}, "group_path": []}]

    def fake_read_json(source, address):
        if address == "root/parsed.json":
            return {"layerStyles": [], "textStyles": [], "dimStyles": []}
        return {"matchNames": ["限位块"], "projectionTypes": ["All"], "nodeProjectionTypes": "bad-node"}
    with patch.object(service, "template_resource", return_value=resource), \
         patch.object(service, "legends", return_value=records), \
         patch.object(service, "read_json", side_effect=fake_read_json), \
         patch.object(service, "catalog", return_value=[{"id": "std"}]), \
         patch.object(service, "projection_mapping", return_value={}):
        snapshot = service.collect_snapshot({"side": "offline", "standard_id": "std"},
                                             {"resource_id": "tpl"}, {"name": "frame.dwg"}, lambda fraction: None)
    assert len(snapshot["technical"]) == 1
    assert "未识别图纸类型" in fields.field_value(snapshot["technical"][0], fields.TECHNICAL[2])["display"]
    print("PASS malformed drawing-type node payload does not interrupt the snapshot read phase")


def blank_value_checks():
    """All field definitions must treat every "未设置" representation as equal."""
    blanks = [("missing", fields.MISSING), ("none", None), ("empty_str", ""),
              ("empty_list", []), ("empty_tuple", ())]

    def row_for(definition, value):
        if definition.kind == "alignment":
            return {"text": {"dimtih": value, "dimtoh": fields.MISSING}}
        row = {}
        if value is not fields.MISSING:
            parts = definition.key.split(".")
            cursor = row
            for part in parts[:-1]:
                cursor = cursor.setdefault(part, {})
            cursor[parts[-1]] = value
        return row

    checked = 0
    for definitions in (fields.TECHNICAL, fields.LAYERS, fields.TEXT, fields.DIMENSION):
        for definition in definitions:
            results = []
            for label, value in blanks:
                item = fields.field_value(row_for(definition, value), definition)
                results.append((label, fields.comparison_key(item["value"]), item["display"],
                                fields.comparison_key(item["raw"])))
            for a, b in itertools.combinations(results, 2):
                checked += 1
                if a[2] == b[2]:
                    assert a[1] == b[1], ("same display but different value", definition.key, a, b)
                    assert a[3] == b[3], ("same display but different raw", definition.key, a, b)
    assert checked >= 300, checked

    left, right = normalized_fixture(), normalized_fixture()
    left["technical"][0]["matchNames"] = []
    right["technical"][0].pop("matchNames", None)
    left["technical"][0].pop("layoutArea", None)
    right["technical"][0]["layoutArea"] = ""
    left["layers"][0].pop("lineTypeName", None)
    right["layers"][0]["lineTypeName"] = ""
    report = fields.compare_snapshots(left, right)
    assert not report["has_differences"], report
    assert not report["sections"]["technical"]["records"] and not report["sections"]["technical"]["source_only"]
    assert not report["sections"]["layers"]["records"]
    right["technical"][0]["layoutArea"] = "A区"
    assert fields.compare_snapshots(left, right)["has_differences"], "A real value must still be reported"

    line_type = next(d for d in fields.DIMENSION if d.key == "dimensionLine.dimltype")
    absent = fields.field_value({}, line_type)
    empty = fields.field_value(row_for(line_type, ""), line_type)
    assert absent["display"] == "Continuous" and empty["display"] == "未设置"
    assert fields.comparison_key(absent["value"]) != fields.comparison_key(empty["value"]), \
        "A defaulted field vs an explicit empty value renders differently and must stay different"
    flag = next(d for d in fields.DIMENSION if d.kind == "bool")
    assert fields.field_value({}, flag)["display"] == fields.field_value(row_for(flag, ""), flag)["display"] == "关闭"
    plain = next(d for d in fields.TECHNICAL if d.key == "layoutArea")
    assert fields.comparison_key(fields.field_value({"layoutArea": "All"}, plain)["value"]) == \
           fields.comparison_key(fields.field_value({"layoutArea": "all"}, plain)["value"])
    print("PASS all 38 fields treat missing/null/empty-string/empty-array as one 未设置 value; real differences, defaults, booleans and case folding retained")


def case_insensitive_checks():
    left = normalized_fixture()
    left["technical"][0].update(name="PartA", group_path=["GroupA"], matchNames=["Beta", "alpha"])
    left["text"][0].update(fileName="romans.shx", bigFileName="gbcbig.shx")
    left["dimension"][0]["dimensionLine"]["dimltype"] = "Continuous"
    left["dimension"][0]["arrow"].update(dimblk1="_Closed", dimblk2="_Closed")
    right = copy.deepcopy(left)
    right["technical"][0].update(name="pARTa", group_path=["gROUPa"], matchNames=["ALPHA", "bETA"], applyStates=["STATICSTATE"])
    for row in right["layers"]:
        row["name"] = row["name"].swapcase()
        row["lineTypeName"] = row["lineTypeName"].swapcase()
    right["text"][0].update(name="STANDARD", fileName="ROMANS.SHX", bigFileName="GBCBIG.SHX")
    right["dimension"][0]["name"] = "inte-1"
    right["dimension"][0]["dimensionLine"]["dimltype"] = "CONTINUOUS"
    right["dimension"][0]["arrow"].update(dimblk1="_CLOSED", dimblk2="_CLOSED")
    right["dimension"][0]["text"]["styleName"] = "STANDARD"
    report = fields.compare_snapshots(left, right)
    assert not report["has_differences"], report
    assert report["sections"]["layers"]["names"] == ["0", "DIM"]
    assert not report["sections"]["styles"]["text"]["source_only"]
    assert not report["sections"]["styles"]["text"]["default_selection"]["different"]
    assert fields.field_value(right["text"][0], fields.TEXT[1])["value"] == "GBCBIG.SHX"
    assert left["text"][0]["bigFileName"] == "gbcbig.shx" and right["text"][0]["bigFileName"] == "GBCBIG.SHX"
    right["text"][0]["fileName"] = "ISOCP.SHX"
    report = fields.compare_snapshots(left, right)
    text_group = report["sections"]["styles"]["text"]
    assert text_group["difference_count"] == 1
    changed = next(field for field in text_group["records"][0]["fields"] if field["different"])
    assert changed["left"]["display"] == "romans.shx" and changed["right"]["display"] == "ISOCP.SHX"
    right["text"][0]["widthFactor"] = 0.8
    assert fields.compare_snapshots(left, right)["sections"]["styles"]["text"]["difference_count"] == 2
    ambiguous = copy.deepcopy(left)
    ambiguous["layers"].append({**ambiguous["layers"][1], "name": "dim"})
    try:
        fields.compare_snapshots(ambiguous, right)
        raise AssertionError("Case-only name collisions must not silently merge different source rows")
    except ValueError as exc:
        assert "重名" in str(exc)
    print("PASS case-insensitive values/names/default styles/sets; original spelling, real font/numeric differences and ambiguous-name protection retained")


def selected_style_checks():
    left = normalized_fixture()
    right = copy.deepcopy(left)
    left["text"].append({"name": "Unused", "isDefault": False, "fileName": "romans.shx", "textHeight": 10})
    right["text"].extend([
        {"name": "Unused", "isDefault": False, "fileName": "ISOCP.SHX", "textHeight": "unused invalid numeric field"},
        {"name": "AnotherUnused", "isDefault": False, "fileName": "different.shx"},
    ])
    left["dimension"].append({"name": "UnusedDimension", "isDefault": False, "text": {"dimtxt": 123}})
    right["dimension"].append({"name": "DifferentUnusedDimension", "isDefault": False, "text": {"dimtxt": 999}})
    report = fields.compare_snapshots(left, right)
    assert not report["has_differences"], report
    for group in report["sections"]["styles"]["text"], report["sections"]["styles"]["dimension"]:
        assert group["scope"] == "selected" and (group["left_count"], group["right_count"]) == (1, 1)
        assert not group["records"] and not group["source_only"] and group["difference_count"] == 0
    # Pair the two selected rows by their role, even when their names differ.
    right["text"][0]["isDefault"] = False
    right["text"][1] = {**copy.deepcopy(left["text"][0]), "name": "DifferentSelection", "isDefault": True}
    group = fields.compare_snapshots(left, right)["sections"]["styles"]["text"]
    assert group["difference_count"] == 1 and group["default_selection"]["different"] and not group["records"]
    right["text"][1]["fileName"] = "other.shx"
    group = fields.compare_snapshots(left, right)["sections"]["styles"]["text"]
    assert group["difference_count"] == 2 and len(group["records"]) == 1
    # Match the page's existing fallback: first text style, no dimension selection.
    for snapshot in (left, right):
        for row in snapshot["text"] + snapshot["dimension"]:
            row["isDefault"] = False
    report = fields.compare_snapshots(left, right)
    assert not report["has_differences"]
    assert report["sections"]["styles"]["text"]["default_selection"]["left"] == "Standard"
    assert report["sections"]["styles"]["dimension"]["left_count"] == 0
    left["text"][0]["isDefault"] = left["text"][1]["isDefault"] = True
    try:
        fields.compare_snapshots(left, right)
        raise AssertionError("Ambiguous page selection must fail instead of guessing")
    except ValueError as exc:
        assert "多个默认样式" in str(exc)
    print("PASS only page-selected text/dimension styles are compared; unused values/counts are ignored, selected names/fields and page fallbacks are checked")


def selected_field_coverage_checks():
    expected = {
        "text": {"fileName": "", "bigFileName": "", "textHeight": 0, "widthFactor": 0, "oblique": 0},
        "dimension": {
            "color.dimclrd": 3, "dimensionLine.dimltype": "Continuous", "dimensionLine.dimlwd": -1, "dimdli": 0,
            "color.dimclre": 3, "extensionLine.dimlwe": -1, "extensionLine.dimexe": 0, "extensionLine.dimexo": None,
            "extensionLine.dimltex1": "Continuous", "extensionLine.dimltex2": "Continuous",
            "extensionLine.dimfxlon": False, "extensionLine.dimfxl": 0,
            "arrow.dimblk1": "_Closed", "arrow.dimblk2": "_Closed", "arrow.dimasz": 0,
            "text.styleName": "", "text.dimtxt": 0, "text.alignment": "aligned", "color.dimclrt": 3,
        },
    }
    def put(row, path, value):
        keys = path.split(".")
        for key in keys[:-1]:
            row = row.setdefault(key, {})
        row[keys[-1]] = value
    checked = 0
    for section, defaults in expected.items():
        definitions = fields.TEXT if section == "text" else fields.DIMENSION
        assert {field.key for field in definitions} == set(defaults), "A page subitem is missing from the comparison contract"
        left = normalized_fixture()
        left[section] = [{"name": "Selected", "isDefault": True}]
        right = copy.deepcopy(left)
        for key, value in defaults.items():
            if key == "text.alignment":
                right[section][0].setdefault("text", {}).update(dimtih=False, dimtoh=False)
            else:
                put(right[section][0], key, value)
        group = fields.compare_snapshots(left, right)["sections"]["styles"][section]
        assert group["equal"] and group["difference_count"] == 0, "Explicit API values must match effective page defaults"
        for key, value in defaults.items():
            changed = copy.deepcopy(right)
            if key == "text.alignment":
                changed[section][0]["text"].update(dimtih=True, dimtoh=True)
            else:
                other = not value if isinstance(value, bool) else value + 1 if isinstance(value, (int, float)) else "Different" if isinstance(value, str) else 1
                put(changed[section][0], key, other)
            group = fields.compare_snapshots(left, changed)["sections"]["styles"][section]
            differences = [field for record in group["records"] for field in record["fields"] if field["different"]]
            assert group["difference_count"] == 1 and [field["key"] for field in differences] == [key], key
            # Blank defaults are normalized to None (still rendered as 未设置).
            expected_left = None if fields.blank(value) else value
            assert differences[0]["left"]["value"] == expected_left, (key, differences)
            assert differences[0]["left"]["origin"] == ("derived" if key == "text.alignment" else "default" if value is not None else "api")
            checked += 1
        changed_name = copy.deepcopy(right)
        changed_name[section][0]["name"] = "AnotherSelected"
        group = fields.compare_snapshots(left, changed_name)["sections"]["styles"][section]
        assert group["difference_count"] == 1 and group["default_selection"]["different"]
        checked += 1
    assert checked == 26
    print("PASS all text subitems and dimension first/second-level items participate, including selected names, API values, every default and derived text alignment")


class Remote:
    def __init__(self):
        self.parsed = {side: parsed_fixture() for side in ("offline", "online")}
        self.calls = []
        self.http_calls = []
        self.missing = False
        self.fail_json = False
        self.repeat_page = False
        self.count = 205
        self.residual = False
        # designorder sometimes stores gzip bytes under a .json object key.
        self.gzip_json = False
        self.broken_gzip = False
        self.gzip_calls = 0

    def rows(self, side):
        return [{"id": f"{side}-legend-{i}", "name": f"零件{i:03d}", "pid": f"{side}-frame", "code": "dwgLegend",
                 "dwgLegendMatches": f"root/{side}-match-{i}.json"} for i in range(self.count)]

    def request(self, source, method, url, body=None, **_kwargs):
        assert method == "POST", "Comparison must only use catalog read requests"
        parsed = urlparse(url); query = parse_qs(parsed.query); endpoint = parsed.path.split("/")[-1]; side = source["side"]
        self.calls.append((side, endpoint, copy.deepcopy(body), copy.deepcopy(source.get("hosts"))))
        assert query["currentApp"] == ["shanshe-enterprise"]
        if endpoint == "findByCondition":
            if body.get("resourceCode") == "dwgTemplate":
                result = [] if self.missing else [{"id": f"{side}-frame", "pid": f"{side}-library", "code": "dwgTemplate", "name": "same-frame"}]
                if self.residual and side == "online":
                    result.append({"id": "old-frame", "pid": f"{side}-library", "code": "dwgTemplate", "name": "旧图框"})
                return {"result": result}
            assert "id" in body
            identifier = str(body["id"])
            if identifier == f"{side}-frame":
                result = [] if self.missing else [{"id": identifier, "name": "same-frame", "pid": f"{side}-library", "code": "dwgTemplate", "dwgTemplateParsed": f"root/{side}-parsed.json"}]
            elif identifier == source["standard_id"]:
                result = [{"id": identifier, "code": "manufacturerStandardLibrary"}]
            elif identifier == f"{side}-library":
                result = [{"id": identifier, "code": "dwgProjectLibrary", "pid": source["standard_id"], "dwgProjectLibraryType": service.CAD_TYPE}]
            else:
                raise AssertionError(body)
            return {"result": result}
        assert endpoint == "findByConditionPlus", endpoint
        parent = body["conditions"][0]["pid"]
        assert parent == f"{side}-frame"
        rows = self.rows(side)
        page = int(query["pageNumber"][0]); size = int(query["pageSize"][0])
        if self.repeat_page: page = 1
        return {"success": True, "code": 200, "result": rows[(page-1)*size:page*size], "total": len(rows)}

    def http(self, url, **kwargs):
        assert kwargs.get("method", "GET") == "GET"
        assert "X-Access-Token" not in kwargs.get("headers", {})
        path = urlparse(url).path
        side = "offline" if "/offline-" in path else "online"
        self.http_calls.append(url)
        if self.broken_gzip and "-match-" in path:
            return 200, "application/json", b"\x1f\x8b" + b"not-a-gzip-stream", "fixture"
        if "-parsed.json" in path:
            result = self.parsed[side]
        else:
            if self.fail_json: return 503, "text/plain", b"unavailable", "fixture"
            result = {"matchNames": ["限位块"], "projectionTypes": ["All"], "symmetryTypes": ["AsymmetryLeft"], "applyStates": ["StaticState"], "colors": []}
        payload = json.dumps(result, ensure_ascii=False).encode()
        if self.gzip_json:
            self.gzip_calls += 1
            payload = gzip.compress(payload, mtime=0)
        return 200, "application/json", payload, "fixture"


async def main():
    pure_checks()
    source_only_checks()
    projection_config_checks()
    unmapped_node_checks()
    malformed_node_snapshot_checks()
    blank_value_checks()
    case_insensitive_checks()
    selected_style_checks()
    selected_field_coverage_checks()
    schema = "qa_frame_compare_" + secrets.token_hex(6)
    with sync_engine.begin() as conn: conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    qa_engine = sync_engine.execution_options(schema_translate_map={None: schema})
    sessions = sessionmaker(qa_engine, expire_on_commit=False)
    async_sessions = async_sessionmaker(engine.execution_options(schema_translate_map={None: schema}), expire_on_commit=False)
    original = dict(app.dependency_overrides)
    async def qa_db():
        async with async_sessions() as session: yield session
    app.dependency_overrides[get_db] = qa_db
    remote = Remote()
    try:
        Base.metadata.create_all(qa_engine)
        with tempfile.TemporaryDirectory(prefix="frame-compare-") as folder, \
             patch.object(settings, "frame_upload_dir", folder), \
             patch.object(settings, "offline_data_access_token", "private-fixture-secret"), \
             patch.object(settings, "online_data_access_token", "public-fixture-secret"), \
             patch.object(service, "SyncSessionLocal", sessions), patch.object(env, "SyncSessionLocal", sessions), \
             patch.object(importlib.import_module("app.main"), "SessionLocal", async_sessions), \
             patch.object(service, "request_json", side_effect=remote.request), \
             patch.object(service, "catalog", side_effect=lambda s,b: remote.request(s,"POST",s["api_base"]+"/esResource/findByCondition?currentApp=shanshe-enterprise",b)["result"]), \
             patch.object(service, "https_request", side_effect=remote.http), patch.object(service.logger, "exception"), \
             patch("app.workers.frame_comparison.compare_frame_job.apply_async") as publish, \
             patch("app.workers.data_sync.catalog_sync_in_progress", return_value=False):
            ensure_frame_directories(); resolve_file("cad/fixture.dwg").write_bytes(CONTENT)
            now = shanghai_now()
            with sessions() as db:
                user = PlatformUser(username="FrameCompare"+secrets.token_hex(4), phone="138"+f"{secrets.randbelow(100000000):08d}", password_hash="unused", role="admin", created_at=now)
                limited = PlatformUser(username="NoCompare"+secrets.token_hex(4), phone="139"+f"{secrets.randbelow(100000000):08d}", password_hash="unused", role="restricted", created_at=now)
                file = FrameUploadFile(name="same-frame.dwg", stored_path="cad/fixture.dwg", frame_type="cad", size=len(CONTENT), created_at=now)
                db.add_all([user, limited, file, PlatformRoleModuleVisibility(role="restricted", modules=["/dashboard"])]); db.flush()
                task = FrameUploadTask(name="图框对比验收", task_type="cad", file_id=file.id, parse_status="pending", created_at=now, updated_at=now)
                db.add(task); db.commit(); task_id, file_id = task.id, file.id
                cookie = f"{settings.auth_cookie_name}={issue_session(user.username)}"
                limited_cookie = f"{settings.auth_cookie_name}={issue_session(limited.username)}"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://fixture", headers={"Cookie": cookie}) as client:
                async def task_view():
                    response = await client.get(BASE_URL+"/tasks"); assert response.status_code == 200, response.text
                    return next(t for t in response.json()["items"] if t["id"] == task_id)
                async def start():
                    task = await task_view()
                    return await client.post(f"{BASE_URL}/tasks/{task_id}/comparison/runs", json={"version": task["version"]})
                assert not (await task_view())["comparison_ready"]
                assert (await start()).status_code == 409
                with sessions() as db:
                    environment, revision = env.selection(db)
                    sources = env.sources(db=db)
                    for s in sources:
                        s["credential_side"] = "offline" if ".private." in s["api_base"] else "online"
                        s["standard_id"] = s["side"]+"-standard"
                    task = db.get(FrameUploadTask, task_id); task.parse_status = "completed"
                    parse = FrameReparseRun(task_id=task_id, lock_key="frame-upload", status="completed", environment=environment,
                        environment_revision=revision, created_by=user.username,
                        file_snapshot={"id": file_id, "name": "same-frame.dwg", "size": len(CONTENT), "stored_path": "cad/fixture.dwg", "sha1": hashlib.sha1(CONTENT).hexdigest()},
                        source_configs=[{k:v for k,v in s.items() if k!="token"} for s in sources],
                        items=[{"side": s["side"], "label": s["label"], "stage": "completed", "percent": 100,
                                "resource_id": s["side"]+"-frame", "library_id": s["side"]+"-library"} for s in sources], created_at=now, heartbeat_at=now, finished_at=now)
                    db.add(parse); db.commit(); parse_id = parse.id
                assert (await task_view())["comparison_ready"]
                async def check_failed_parse_gating():
                    for stage in ("deleting", "uploading", "parsing"):
                        with sessions() as db:
                            previous = db.get(FrameReparseRun, parse_id)
                            items = copy.deepcopy(previous.items)
                            items[1].update(stage="failed", failed_stage=stage, percent=0, error="fixture " + stage + " failure")
                            failed = FrameReparseRun(task_id=task_id, status="failed", environment=previous.environment,
                                environment_revision=previous.environment_revision, created_by=user.username,
                                file_snapshot=copy.deepcopy(previous.file_snapshot), source_configs=copy.deepcopy(previous.source_configs),
                                items=items, error="fixture " + stage + " failure", created_at=now, heartbeat_at=now, finished_at=now)
                            task = db.get(FrameUploadTask, task_id); task.parse_status = "failed"; task.version += 1
                            db.add(failed); db.commit(); failed_parse_id = failed.id
                        current = await task_view()
                        assert current["parse_status"] == "failed" and not current["comparison_ready"]
                        rejected = await start()
                        assert rejected.status_code == 409 and rejected.json()["detail"] == "解析失败，请先解析", rejected.text
                        # Even a stale task flag or client version cannot reuse the earlier successful parse.
                        with sessions() as db:
                            db.get(FrameUploadTask, task_id).parse_status = "completed"; db.commit()
                        rejected = await client.post(f"{BASE_URL}/tasks/{task_id}/comparison/runs", json={"version": current["version"] - 1})
                        assert rejected.status_code == 409 and rejected.json()["detail"] == "解析失败，请先解析", rejected.text
                        with sessions() as db:
                            assert db.scalar(select(FrameComparisonRun.id).where(FrameComparisonRun.task_id == task_id).limit(1)) is None
                            assert db.get(FrameReparseRun, parse_id).status == "completed"
                            db.delete(db.get(FrameReparseRun, failed_parse_id)); db.commit()
                        publish.assert_not_called()
                        assert not remote.calls and not remote.http_calls
                    assert (await task_view())["comparison_ready"]
                    print("PASS latest deletion/upload/parse failure returns the exact prompt, creates no comparison or queued job, and cannot fall back to an earlier successful parse")
                await check_failed_parse_gating()
                with sessions() as db:
                    p=db.get(FrameReparseRun,parse_id); items=copy.deepcopy(p.items);items[1]["percent"]=40;p.items=items;db.commit()
                assert not (await task_view())["comparison_ready"] and (await start()).status_code == 409
                with sessions() as db:
                    p=db.get(FrameReparseRun,parse_id);items=copy.deepcopy(p.items);items[1]["percent"]=100;p.items=items;db.commit()
                # Model-upload jobs belong to a different team space. They must
                # neither block frame comparison nor get changed by its completion.
                with sessions() as db:
                    model_parse = ClientReparseRun(created_by=user.username, status="running", source_configs=[], created_at=now, heartbeat_at=now)
                    model_task = TestTask(name="independent-model-compare", type=TaskType.DATA_UPLOAD, sub_type="client", status=1,
                        config={}, created_at=now, updated_at=now)
                    db.add_all([model_parse, model_task]); db.flush()
                    model_execution = TaskExecution(task_id=model_task.id, phase="queued", execution_time=now)
                    db.add(model_execution); db.commit()
                    model_parse_id, model_task_id, model_execution_id = model_parse.id, model_task.id, model_execution.id
                    p = db.get(FrameReparseRun, parse_id); p.status = "running"; p.heartbeat_at = now; db.commit()
                internal_block = await start()
                assert internal_block.status_code == 409 and "图框重新解析" in internal_block.text, internal_block.text
                with sessions() as db:
                    db.get(FrameReparseRun, parse_id).status = "completed"; db.commit()
                response = await start(); assert response.status_code == 202, response.text
                first_id=response.json()["id"]
                assert not remote.calls and not remote.http_calls
                publish.assert_called_with(args=[first_id],queue="frame_testing",retry=False)
                assert (await start()).status_code == 409
                assert (await client.delete(f"/api/project-config/frame-data/{file_id}")).status_code == 409
                state=env.environment_view()
                assert (await client.put("/api/project-config/comparison-environments/selection",json={"selected_ids":["test","pre89"],"version":state["version"]})).status_code == 409
                service.execute_run(first_id)
                run=service.run_view(run_id=first_id);assert run["status"]=="completed",run
                calls=len(remote.calls);service.execute_run(first_id);assert len(remote.calls)==calls
                with sessions() as db:
                    saved_report_before_view = copy.deepcopy(db.get(FrameComparisonRun, first_id).report)
                response=await client.get(f"{BASE_URL}/comparison/runs/{first_id}/report");assert response.status_code==200,response.text
                report=response.json();assert not report["report"]["has_differences"] and report["current"]
                assert report["report"]["sections"]["technical"]["left_count"]==205
                assert report["report"]["sections"]["layers"]["names"] == ["0", "DIM"]
                assert all(s["equal"] for key,s in report["report"]["sections"].items())
                assert (await task_view())["status"]==2 and (await task_view())["report_id"]==first_id
                with sessions() as db:
                    saved=db.get(FrameComparisonRun,first_id)
                    assert "fixture-secret" not in json.dumps(saved.source_configs)
                    assert len(saved.snapshots)==2 and len(saved.snapshots[0]["technical"])==205
                    assert saved.report == saved_report_before_view, "Report views must not mutate stored historical results"
                print("PASS start gating, both-side 100%, async execution, full 200+5 pagination, saved snapshots, deduplicated delivery and green report")
                with sessions() as db:
                    assert db.get(ClientReparseRun, model_parse_id).status == "running"
                    assert db.get(TaskExecution, model_execution_id).phase == "queued"
                    db.delete(db.get(TaskExecution, model_execution_id)); db.delete(db.get(TestTask, model_task_id))
                    db.delete(db.get(ClientReparseRun, model_parse_id)); db.commit()
                print("PASS frame comparison runs during model reparse/comparison without altering model jobs; frame-local parsing still blocks comparison")

                remote.parsed["online"]["layerStyles"].reverse()
                remote.parsed["online"]["layerStyles"][0]["colorIndex"]=1
                remote.parsed["online"]["dimStyles"][0]["dimensionLine"]["dimlwd"]=13
                remote.parsed["online"]["dimStyles"][0]["text"]["dimtoh"]=False
                response=await start();assert response.status_code==202,response.text
                second_id=response.json()["id"];service.execute_run(second_id)
                report=service.report_view(second_id);assert report["report"]["has_differences"]
                dimension=report["report"]["sections"]["styles"]["dimension"]
                assert {f["path"] for r in dimension["records"] for f in r["fields"] if f["different"]}=={"标注样式-尺寸线-线宽","标注样式-文字-文字对齐"}
                history=(await client.get(f"{BASE_URL}/tasks/{task_id}/comparison/reports?page=1&page_size=1")).json()
                assert history["total"]==2 and history["items"][0]["id"]==second_id and history["items"][0]["has_differences"]
                assert not service.report_view(first_id)["report"]["has_differences"]
                remote.parsed["offline"]["layerStyles"].append({"name": "左侧新增", "colorIndex": 7, "lineTypeName": "Continuous", "lineWeight": -3})
                remote.parsed["online"]["layerStyles"].extend([
                    {"name": "右侧新增1", "colorIndex": 1, "lineTypeName": "Continuous", "lineWeight": -3},
                    {"name": "右侧新增2", "colorIndex": 3, "lineTypeName": "Continuous", "lineWeight": -3}])
                response=await start(); assert response.status_code==202,response.text
                layer_run_id=response.json()["id"]; service.execute_run(layer_run_id)
                layer_report=(await client.get(f"{BASE_URL}/comparison/runs/{layer_run_id}/report")).json()["report"]["sections"]["layers"]
                assert set(layer_report["names"]) == {"0", "DIM", "左侧新增", "右侧新增1", "右侧新增2"}
                assert (layer_report["left_count"], layer_report["right_count"]) == (3, 4)
                assert {(r["name"], r["kind"]) for r in layer_report["records"] if r["kind"] != "changed"} == {
                    ("左侧新增", "left_only"), ("右侧新增1", "right_only"), ("右侧新增2", "right_only")}
                assert service.report_view(first_id)["report"]["sections"]["layers"]["names"] == ["0", "DIM"]
                print("PASS exact field differences, layer-name matching after reorder, report history paging and immutable old report")

                remote.fail_json=True
                response=await start();assert response.status_code==202
                failed_id=response.json()["id"];service.execute_run(failed_id)
                assert service.run_view(run_id=failed_id)["status"]=="failed"
                assert (await client.get(f"{BASE_URL}/comparison/runs/{failed_id}/report")).status_code==404
                assert (await client.get(f"{BASE_URL}/tasks/{task_id}/comparison/reports")).json()["total"]==3
                remote.fail_json=False;remote.repeat_page=True
                response=await start();repeated_id=response.json()["id"];service.execute_run(repeated_id)
                assert service.run_view(run_id=repeated_id)["status"]=="failed"
                remote.repeat_page=False;remote.missing=True
                response=await start();missing_id=response.json()["id"];service.execute_run(missing_id)
                assert service.run_view(run_id=missing_id)["status"]=="failed"
                remote.missing=False
                print("PASS JSON failure, repeated pagination and deleted original resource fail without fabricating reports")

                # designorder can store gzip bytes under a .json object key even
                # with Accept-Encoding: identity. Plain, compressed and corrupt
                # payloads must all be handled without hiding the real cause.
                json_source = {"oss_base": "https://oss.designorder.cn/", "hosts": {}}
                remote.gzip_json = False
                plain = service.read_json(json_source, "root/online-match-0.json")
                assert plain["matchNames"] == ["限位块"], plain
                remote.gzip_json = True
                assert service.read_json(json_source, "root/online-match-0.json") == plain
                assert remote.gzip_calls >= 1, remote.gzip_calls
                remote.broken_gzip = True
                with patch.object(service.logger, "exception") as logged:
                    try:
                        service.read_json(json_source, "root/online-match-1.json")
                        raise AssertionError("A corrupt gzip payload must not be accepted")
                    except service.ReparseError as exc:
                        assert "gzip" in str(exc), str(exc)
                assert logged.called, "The original decode exception must reach the worker log"
                remote.broken_gzip = False
                with sessions() as db:
                    db.get(FrameUploadTask, task_id).parse_status = "completed"; db.commit()
                response = await start(); assert response.status_code == 202, response.text
                gzip_run_id = response.json()["id"]; service.execute_run(gzip_run_id)
                assert service.run_view(run_id=gzip_run_id)["status"] == "completed", service.run_view(run_id=gzip_run_id)
                with sessions() as db:
                    saved_gzip = db.get(FrameComparisonRun, gzip_run_id)
                    assert len(saved_gzip.snapshots) == 2
                    for snapshot in saved_gzip.snapshots:
                        matches = snapshot["raw"]["matches"]
                        assert len(matches) == 205 and all("matchNames" in m for m in matches.values()), len(matches)
                remote.gzip_json = False
                print("PASS gzip-compressed associated JSON decodes and compares; corrupt gzip fails with an explicit reason and a logged cause")

                with sessions() as db:
                    db.get(FrameUploadTask, task_id).parse_status = "completed"; db.commit()
                remote.residual = True
                response = await start(); assert response.status_code == 202, response.text
                residual_id = response.json()["id"]; service.execute_run(residual_id)
                result = service.run_view(run_id=residual_id)
                assert result["status"] == "failed" and "其他图框" in result["error"], result
                assert (await task_view())["parse_status"] == "failed"
                assert (await client.get(f"{BASE_URL}/comparison/runs/{residual_id}/report")).status_code == 404
                assert (await start()).status_code == 409
                assert service.report_view(first_id)["report"]["has_differences"] is False
                remote.residual = False
                with sessions() as db:
                    db.get(FrameUploadTask, task_id).parse_status = "completed"; db.commit()
                print("PASS a late old-template residue blocks a green comparison report, marks parsing failed and preserves earlier reports")

                saved_labels=service.report_view(first_id)["report"]["environments"]
                state=env.environment_view()
                assert (await client.put("/api/project-config/comparison-environments/selection",json={"selected_ids":["test","pre89"],"version":state["version"]})).status_code==200
                assert not (await task_view())["comparison_ready"] and (await start()).status_code==409
                assert not service.report_view(first_id)["current"]
                assert service.report_view(first_id)["report"]["environments"]==saved_labels
                assert (await client.get(f"{BASE_URL}/tasks/{task_id}/comparison/reports",headers={"Cookie":limited_cookie})).status_code==403
                print("PASS environment revision invalidation, historical environment labels and permission checks")
    finally:
        app.dependency_overrides.clear();app.dependency_overrides.update(original)
        with sync_engine.begin() as conn:conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


if __name__=="__main__":
    asyncio.run(main())
