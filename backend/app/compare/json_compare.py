from __future__ import annotations

import gzip
import hashlib
import json
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.config import settings
from app.models import COUNT_TASK_TYPES, empty_type_counts
from app.services.json_lanes import enforce_parse_limit
from app.services.private_http import https_stream_to_path

WATCH_FIELDS = (
    "catiaVersion",
    "children",
    "matrix",
    "name",
    "nameExt",
    "worldMatrix",
    "partType",
    "projectFileType",
    "type",
    "projectionType",
    "properties",
    "partName",
)
SCALAR_FIELDS = tuple(field for field in WATCH_FIELDS if field != "children")
OSS_KEYS = ("featureCollect", "projectPartTree")
FLOAT_TOLERANCE = 1e-6
_OSS_EXECUTION_ID: ContextVar[int | None] = ContextVar("oss_execution_id", default=None)
_OSS_FETCH_STATS: ContextVar[dict[str, float] | None] = ContextVar("oss_fetch_stats", default=None)
_LOCAL_ONLY: ContextVar[bool] = ContextVar("comparison_local_only", default=False)


@contextmanager
def local_json_scope(enabled: bool):
    token = _LOCAL_ONLY.set(enabled)
    try:
        yield
    finally:
        _LOCAL_ONLY.reset(token)


@contextmanager
def oss_execution_scope(execution_id: int | None) -> Iterator[None]:
    token = _OSS_EXECUTION_ID.set(execution_id)
    stats_token = _OSS_FETCH_STATS.set(
        {
            "oss_local": 0,
            "oss_http": 0,
            "oss_http_s": 0,
        }
    )
    try:
        yield
    finally:
        _OSS_EXECUTION_ID.reset(token)
        _OSS_FETCH_STATS.reset(stats_token)


def oss_fetch_stats() -> dict[str, float]:
    stats = _OSS_FETCH_STATS.get()
    if not stats:
        return {}
    return {key: round(value, 3) if isinstance(value, float) else value for key, value in stats.items()}


def _bump_oss_stat(key: str, amount: float = 1) -> None:
    stats = _OSS_FETCH_STATS.get()
    if stats is None:
        return
    stats[key] = stats.get(key, 0) + amount


def _parse_jsonish(value: Any) -> Any:
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return {} if value is None else value


def load_task_records(path: Path) -> list[dict[str, Any]]:
    envelope = json.loads(path.read_text(encoding="utf-8"))
    records = []
    for item in envelope.get("data", {}).get("records") or []:
        records.append(
            {
                "id": item.get("id"),
                "taskType": item.get("taskType") or "",
                "input": _parse_jsonish(item.get("inputVariables")),
                "output": _parse_jsonish(item.get("outputVariables")),
            }
        )
    return records


def count_task_types(records: list[dict[str, Any]]) -> dict[str, int]:
    counter = Counter(str(record.get("taskType") or "") for record in records)
    result = {task_type: int(counter.get(task_type, 0)) for task_type in COUNT_TASK_TYPES}
    for key, total in counter.items():
        if key and key not in result:
            result[key] = int(total)
    return result


def count_task_types_from_paths(online_path: Path, offline_path: Path) -> dict[str, dict[str, int]]:
    counts = empty_type_counts()
    for side, path in (("online", online_path), ("offline", offline_path)):
        if not path.exists():
            continue
        for task_type, total in count_task_types(load_task_records(path)).items():
            counts[side][task_type] = total
    return counts


def count_engineering_task_types(
    online_engineering_id: str,
    offline_engineering_id: str,
    *,
    online_path: Path | None = None,
    offline_path: Path | None = None,
) -> dict[str, dict[str, int]]:
    root = Path(settings.client_json_local_dir)
    return count_task_types_from_paths(
        online_path or (root / "online" / f"{online_engineering_id}.json"),
        offline_path or (root / "offline" / f"{offline_engineering_id}.json"),
    )


def _merged_vars(record: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for blob in (record.get("output") or {}, record.get("input") or {}):
        if isinstance(blob, dict):
            merged.update(blob)
    return merged


def record_match_key(record: dict[str, Any]) -> tuple[str, str, str]:
    blob = _merged_vars(record)
    return (
        str(record.get("taskType") or ""),
        str(blob.get("partName") or ""),
        str(blob.get("name") or ""),
    )


def _oss_cache_path(kind: str, relative: str) -> Path:
    safe = hashlib.sha256(relative.strip().lstrip("/").encode()).hexdigest() + ".json"
    execution_id = _OSS_EXECUTION_ID.get()
    root = Path(settings.client_json_local_dir)
    if execution_id is not None:
        folder = root / "executions" / str(execution_id) / "oss-cache" / kind
    else:
        folder = root / "oss-cache" / kind
    folder.mkdir(parents=True, exist_ok=True)
    return folder / safe


def list_record_oss_rels(records: list[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for record in records:
        blob = _merged_vars(record)
        for key in OSS_KEYS:
            rel = blob.get(key)
            if not isinstance(rel, str) or not rel.strip():
                continue
            rel = rel.strip().lstrip("/")
            if rel in seen:
                continue
            seen.add(rel)
            found.append(rel)
    return found


def _load_json_file(path: Path) -> Any:
    size = path.stat().st_size
    enforce_parse_limit(size)
    with path.open("rb") as handle:
        magic = handle.read(2)
        handle.seek(0)
        if magic != b"\x1f\x8b":
            raw = handle.read()
        else:
            chunks = bytearray()
            with gzip.GzipFile(fileobj=handle) as gz:
                while True:
                    chunk = gz.read(1024 * 1024)
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    enforce_parse_limit(len(chunks))
            raw = bytes(chunks)
    return json.loads(raw.decode("utf-8"))


def fetch_oss_json(kind: str, relative: str) -> Any:
    if not isinstance(relative, str) or not relative.strip():
        return None
    rel = relative.strip().lstrip("/")
    cache_path = _oss_cache_path(kind, rel)
    if cache_path.exists() and cache_path.stat().st_size:
        _bump_oss_stat("oss_local")
    else:
        if _LOCAL_ONLY.get():
            raise ValueError("本地关联 JSON 不存在，请重新执行一键重解析准备数据")
        base = settings.online_oss_base if kind == "online" else settings.offline_oss_base
        url = base.rstrip("/") + "/" + rel
        mark = time.perf_counter()
        https_stream_to_path(url, cache_path)
        _bump_oss_stat("oss_http")
        _bump_oss_stat("oss_http_s", time.perf_counter() - mark)
    return _load_json_file(cache_path)


def _values_equal(left: Any, right: Any) -> bool:
    if isinstance(left, float) or isinstance(right, float):
        try:
            return abs(float(left) - float(right)) <= FLOAT_TOLERANCE
        except (TypeError, ValueError):
            return left == right
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return False
        return all(_values_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        if set(left) != set(right):
            return False
        return all(_values_equal(left[key], right[key]) for key in left)
    return left == right


def _preview(value: Any) -> Any:
    if isinstance(value, dict):
        return {"keys": sorted(value.keys()), "size": len(value)}
    if isinstance(value, list):
        return {"len": len(value), "head": value[:8]}
    if isinstance(value, str) and len(value) > 200:
        return value[:200] + "..."
    return value


class JsonComparer:
    def __init__(self) -> None:
        self.diffs: list[dict[str, Any]] = []
        self.compared_oss: set[tuple[str, str]] = set()

    def add_diff(self, path: str, online: Any, offline: Any, reason: str = "value") -> None:
        self.diffs.append(
            {
                "path": path,
                "reason": reason,
                "online": _preview(online),
                "offline": _preview(offline),
            }
        )

    def compare_value(self, path: str, online: Any, offline: Any) -> None:
        if not _values_equal(online, offline):
            self.add_diff(path, online, offline)

    def compare_properties(self, path: str, online: Any, offline: Any) -> None:
        left = online if isinstance(online, dict) else {}
        right = offline if isinstance(offline, dict) else {}
        if not isinstance(online, dict) or not isinstance(offline, dict):
            self.compare_value(path, online, offline)
            return
        for key in sorted(set(left) | set(right)):
            if key not in left:
                self.add_diff(f"{path}.{key}", None, right.get(key), "missing_online")
            elif key not in right:
                self.add_diff(f"{path}.{key}", left.get(key), None, "missing_offline")
            else:
                self.compare_value(f"{path}.{key}", left[key], right[key])

    def compare_watch_map(self, path: str, online: dict[str, Any], offline: dict[str, Any]) -> None:
        for field in SCALAR_FIELDS:
            if field not in online and field not in offline:
                continue
            if field == "properties":
                self.compare_properties(f"{path}.{field}", online.get(field), offline.get(field))
                continue
            if field not in online:
                self.add_diff(f"{path}.{field}", None, offline.get(field), "missing_online")
            elif field not in offline:
                self.add_diff(f"{path}.{field}", online.get(field), None, "missing_offline")
            else:
                self.compare_value(f"{path}.{field}", online[field], offline[field])

    def compare_records(self, online_records: list[dict[str, Any]], offline_records: list[dict[str, Any]]) -> None:
        online_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        offline_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for record in online_records:
            online_groups[record_match_key(record)].append(record)
        for record in offline_records:
            offline_groups[record_match_key(record)].append(record)
        for key in sorted(set(online_groups) | set(offline_groups)):
            task_type, part_name, geom_name = key
            label = f"records[{task_type}|partName={part_name}|name={geom_name}]"
            left_list = online_groups.get(key, [])
            right_list = offline_groups.get(key, [])
            paired = min(len(left_list), len(right_list))
            for index in range(paired):
                left = _merged_vars(left_list[index])
                right = _merged_vars(right_list[index])
                self.compare_watch_map(label if paired == 1 else f"{label}#{index}", left, right)
                self.compare_oss_pair(
                    f"{label}.featureCollect",
                    left.get("featureCollect"),
                    right.get("featureCollect"),
                    "featureCollect",
                )
                self.compare_oss_pair(
                    f"{label}.projectPartTree",
                    left.get("projectPartTree"),
                    right.get("projectPartTree"),
                    "projectPartTree",
                )
            for extra in left_list[paired:]:
                self.add_diff(label, extra.get("id"), None, "unmatched_online_record")
            for extra in right_list[paired:]:
                self.add_diff(label, None, extra.get("id"), "unmatched_offline_record")

    def compare_oss_pair(self, path: str, online_rel: Any, offline_rel: Any, oss_kind: str) -> None:
        online_blank = not isinstance(online_rel, str) or not online_rel.strip()
        offline_blank = not isinstance(offline_rel, str) or not offline_rel.strip()
        if online_blank and offline_blank:
            return
        if online_blank:
            self.add_diff(path, online_rel, offline_rel, "missing_online_oss")
            return
        if offline_blank:
            self.add_diff(path, online_rel, offline_rel, "missing_offline_oss")
            return
        marker = (online_rel, offline_rel)
        if marker in self.compared_oss:
            return
        self.compared_oss.add(marker)
        try:
            online_obj = fetch_oss_json("online", online_rel)
        except Exception as exc:
            self.add_diff(path, str(exc), offline_rel, "online_oss_fetch_failed")
            return
        try:
            offline_obj = fetch_oss_json("offline", offline_rel)
        except Exception as exc:
            self.add_diff(path, online_rel, str(exc), "offline_oss_fetch_failed")
            return
        if oss_kind == "projectPartTree":
            self.compare_tree(path, online_obj, offline_obj)
        else:
            self.compare_feature_collect(path, online_obj, offline_obj)

    def compare_tree(self, path: str, online: Any, offline: Any) -> None:
        if not isinstance(online, dict) or not isinstance(offline, dict):
            self.compare_value(path, online, offline)
            return
        self.compare_watch_map(path, online, offline)
        self.compare_oss_pair(
            f"{path}.featureCollect",
            online.get("featureCollect"),
            offline.get("featureCollect"),
            "featureCollect",
        )
        left_children = online.get("children") if isinstance(online.get("children"), list) else []
        right_children = offline.get("children") if isinstance(offline.get("children"), list) else []
        self.compare_children(f"{path}.children", left_children, right_children)

    def _child_key(self, node: Any) -> tuple[str, str]:
        if not isinstance(node, dict):
            return ("", "")
        name_ext = str(node.get("nameExt") or "")
        name = str(node.get("name") or "")
        return (name_ext or name, name)

    def compare_children(self, path: str, online_children: list[Any], offline_children: list[Any]) -> None:
        online_groups: dict[tuple[str, str], list[Any]] = defaultdict(list)
        offline_groups: dict[tuple[str, str], list[Any]] = defaultdict(list)
        for child in online_children:
            online_groups[self._child_key(child)].append(child)
        for child in offline_children:
            offline_groups[self._child_key(child)].append(child)
        for key in sorted(set(online_groups) | set(offline_groups)):
            name_ext, name = key
            child_path = f"{path}[{name_ext or name}]"
            left_list = online_groups.get(key, [])
            right_list = offline_groups.get(key, [])
            paired = min(len(left_list), len(right_list))
            for index in range(paired):
                suffix = "" if paired == 1 else f"#{index}"
                self.compare_tree(child_path + suffix, left_list[index], right_list[index])
            for extra in left_list[paired:]:
                self.add_diff(child_path, extra.get("name") if isinstance(extra, dict) else extra, None, "unmatched_online_child")
            for extra in right_list[paired:]:
                self.add_diff(child_path, None, extra.get("name") if isinstance(extra, dict) else extra, "unmatched_offline_child")

    def compare_feature_collect(self, path: str, online: Any, offline: Any) -> None:
        if not isinstance(online, dict) or not isinstance(offline, dict):
            self.compare_value(path, online, offline)
            return
        left_elements = online.get("elements") if isinstance(online.get("elements"), list) else []
        right_elements = offline.get("elements") if isinstance(offline.get("elements"), list) else []
        left_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        right_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for element in left_elements:
            if isinstance(element, dict):
                left_groups[self._element_key(element)].append(element)
        for element in right_elements:
            if isinstance(element, dict):
                right_groups[self._element_key(element)].append(element)
        for key in sorted(set(left_groups) | set(right_groups)):
            elem_type, elem_name = key
            elem_path = f"{path}.elements[{elem_type}:{elem_name}]"
            left_list = left_groups.get(key, [])
            right_list = right_groups.get(key, [])
            paired = min(len(left_list), len(right_list))
            for index in range(paired):
                suffix = "" if paired == 1 else f"#{index}"
                self.compare_feature_element(elem_path + suffix, left_list[index], right_list[index])
            for extra in left_list[paired:]:
                self.add_diff(elem_path, extra.get("name"), None, "unmatched_online_element")
            for extra in right_list[paired:]:
                self.add_diff(elem_path, None, extra.get("name"), "unmatched_offline_element")

    def _element_key(self, element: dict[str, Any]) -> tuple[str, str]:
        data = element.get("data") if isinstance(element.get("data"), dict) else {}
        name = str(element.get("name") or data.get("partName") or "")
        return (str(element.get("type") or ""), name)

    def compare_feature_element(self, path: str, online: dict[str, Any], offline: dict[str, Any]) -> None:
        online_data = online.get("data") if isinstance(online.get("data"), dict) else {}
        offline_data = offline.get("data") if isinstance(offline.get("data"), dict) else {}
        left = {**online_data, **{k: online.get(k) for k in ("name", "type") if k in online}}
        right = {**offline_data, **{k: offline.get(k) for k in ("name", "type") if k in offline}}
        self.compare_watch_map(path, left, right)


def compare_engineering_files(online_path: Path, offline_path: Path) -> dict[str, Any]:
    comparer = JsonComparer()
    online_records = load_task_records(online_path)
    offline_records = load_task_records(offline_path)
    comparer.compare_records(online_records, offline_records)
    passed = not comparer.diffs
    return {
        "onlineFile": str(online_path),
        "offlineFile": str(offline_path),
        "onlineRecordCount": len(online_records),
        "offlineRecordCount": len(offline_records),
        "typeCounts": {
            "online": count_task_types(online_records),
            "offline": count_task_types(offline_records),
        },
        "passed": passed,
        "diffCount": len(comparer.diffs),
        "diffs": comparer.diffs,
    }


def compare_json_files(
    online_path: Path,
    offline_path: Path,
    *,
    online_engineering_id: str = "",
    offline_engineering_id: str = "",
    execution_id: int | None = None,
    local_only: bool = False,
) -> dict[str, Any]:
    with oss_execution_scope(execution_id), local_json_scope(local_only):
        if not online_path.exists() or not offline_path.exists():
            return {
                "passed": False,
                "diffCount": 0,
                "diffs": [],
                "error": f"本地 JSON 不存在: online={online_path.exists()} offline={offline_path.exists()}",
                "onlineFile": str(online_path),
                "offlineFile": str(offline_path),
                "onlineEngineeringId": online_engineering_id,
                "offlineEngineeringId": offline_engineering_id,
            }
        result = compare_engineering_files(online_path, offline_path)
        result["onlineEngineeringId"] = online_engineering_id
        result["offlineEngineeringId"] = offline_engineering_id
        return result


def compare_client_data_row(online_engineering_id: str, offline_engineering_id: str) -> dict[str, Any]:
    root = Path(settings.client_json_local_dir)
    return compare_json_files(
        root / "online" / f"{online_engineering_id}.json",
        root / "offline" / f"{offline_engineering_id}.json",
        online_engineering_id=online_engineering_id,
        offline_engineering_id=offline_engineering_id,
    )


def format_compare_json_result(compare: dict[str, Any] | None) -> str:
    if not compare:
        return json.dumps({"result": "不通过", "failed": ["无对比结果"]}, ensure_ascii=False)
    if compare.get("error"):
        return json.dumps(
            {"result": "不通过", "failed": [str(compare.get("error"))]},
            ensure_ascii=False,
        )
    if compare.get("passed"):
        return json.dumps({"result": "通过"}, ensure_ascii=False)
    failed = []
    for item in compare.get("diffs") or []:
        path = item.get("path") or ""
        reason = item.get("reason") or "value"
        failed.append(
            {
                "path": path,
                "reason": reason,
                "online": item.get("online"),
                "offline": item.get("offline"),
            }
        )
    return json.dumps(
        {
            "result": "不通过",
            "diffCount": int(compare.get("diffCount") or len(failed)),
            "failed": failed,
        },
        ensure_ascii=False,
    )


def compare_result_passed(raw: str | None) -> bool:
    if not raw or not str(raw).strip():
        return False
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return False
    return isinstance(data, dict) and data.get("result") == "通过"


def compare_test_data(test_data) -> dict[str, Any]:
    result = compare_client_data_row(test_data.online_engineering_id, test_data.offline_engineering_id)
    result["dataName"] = test_data.name
    result["testDataId"] = test_data.id
    return result


def main() -> None:
    from app.database import SyncSessionLocal
    from app.models import TestClientData

    with SyncSessionLocal() as db:
        rows = db.query(TestClientData).order_by(TestClientData.id.asc()).all()
    reports = []
    for row in rows:
        report = compare_test_data(row)
        reports.append(
            {
                "testDataId": row.id,
                "name": row.name,
                "passed": report.get("passed"),
                "diffCount": report.get("diffCount"),
                "error": report.get("error"),
                "onlineRecordCount": report.get("onlineRecordCount"),
                "offlineRecordCount": report.get("offlineRecordCount"),
            }
        )
        print(json.dumps(reports[-1], ensure_ascii=False))
        if report.get("diffs"):
            print("  sample diffs:")
            for item in report["diffs"][:8]:
                print("   ", json.dumps(item, ensure_ascii=False)[:300])
    print("summary", json.dumps(reports, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
