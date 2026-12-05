"""Strict case-table import and round-trip XLSX export, without executing cells."""
from __future__ import annotations

import csv
import io
import re
from pathlib import PurePosixPath

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.functional_testing.language import apply_precondition, mentions_login_or_permission
from app.functional_testing.names import without_revision_label
from app.requirement_review.documents import DocumentError, MAX_FILE_BYTES, MAX_TEXT_CHARS, _office_archive

HEADERS = ("编号", "用例名称", "前置条件", "操作步骤", "预期结果")
REQUIRED_HEADERS = ("用例名称", "操作步骤", "预期结果")
CASE_EXTENSIONS = (".xlsx", ".xls", ".csv")
MAX_CASES = 1000
MAX_CASE_CHARACTERS = 800000
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_STEP_PREFIX = re.compile(
    r"^(?:\d+\s*[\.、．\)）](?!\d)\s*|[（(]\s*\d+\s*[)）]\s*|第\s*\d+\s*步\s*[:：]?\s*|步骤\s*\d+\s*[:：]?\s*|/?step\s*\d+\s*[:：]\s*)",
    re.IGNORECASE)


def step_body(value):
    text = str(value or "").strip()
    while True:
        stripped = _STEP_PREFIX.sub("", text, count=1).strip()
        if stripped == text:
            return text
        text = stripped


def clean_step_lines(value):
    if not isinstance(value, list):
        return value
    cleaned = []
    for item in value:
        text = step_body(item) if isinstance(item, str) else item
        if isinstance(text, str) and not text.strip():
            raise ValueError("步骤或预期结果不能只有序号")
        cleaned.append(text)
    return cleaned


def case_text(value):
    if isinstance(value, list):
        return "\n".join(f"{index}. {step_body(part)}" for index, part in enumerate(value, 1))
    return str(value or "")


def _read_rows(rows):
    iterator = iter(rows)
    header = next(iterator, ())
    labels = [str(value or "").strip().lstrip("\ufeff") for value in header]
    if any(labels.count(name) != 1 for name in REQUIRED_HEADERS):
        raise DocumentError("第一行必须包含且不能重复：用例名称、操作步骤、预期结果")
    id_position = labels.index("编号") if labels.count("编号") == 1 else None
    positions = [labels.index(name) for name in REQUIRED_HEADERS]
    cases, seen, characters = [], set(), 0
    next_id = 1

    def unique_id(preferred):
        nonlocal next_id
        if preferred and preferred not in seen and len(preferred) <= 128 and not _ILLEGAL.search(preferred):
            seen.add(preferred)
            return preferred
        while str(next_id) in seen:
            next_id += 1
        allocated = str(next_id)
        seen.add(allocated)
        next_id += 1
        return allocated

    for row_number, row in enumerate(iterator, 2):
        if row_number > MAX_CASES + 100:
            raise DocumentError("表格行数过多，请删除空行或拆分文件")
        if not any(value is not None and str(value).strip() for value in row):
            continue
        values = []
        for position, label in zip(positions, REQUIRED_HEADERS):
            value = row[position] if position < len(row) else None
            if value is None or not str(value).strip():
                raise DocumentError(f"第 {row_number} 行的「{label}」不能为空")
            value = str(value).strip()
            if _ILLEGAL.search(value):
                raise DocumentError(f"第 {row_number} 行含有不支持的控制字符")
            values.append(value)
        if len(values[0]) > 300 or any(len(value) > 12000 for value in values[1:]):
            raise DocumentError(f"第 {row_number} 行内容过长，请拆分操作步骤或用例")
        preferred = ""
        if id_position is not None and id_position < len(row) and row[id_position] is not None:
            preferred = str(row[id_position]).strip()
        case_id = unique_id(preferred)
        characters += len(case_id) + sum(map(len, values))
        if len(cases) >= MAX_CASES or characters > MAX_CASE_CHARACTERS:
            raise DocumentError("单次最多导入 1000 条用例，内容合计不超过 80 万字")
        precondition = ""
        if labels.count("前置条件") == 1:
            position = labels.index("前置条件")
            if position < len(row) and row[position] is not None and str(row[position]).strip():
                precondition = str(row[position]).strip()
        name, steps, expected = values
        case = {"id": case_id, "name": name, "precondition": precondition, "steps": steps, "expected": expected,
                "origin": "original", "method": "", "scenario": "", "needs_confirmation": False}
        for label, field in [("优先级", "priority"), ("测试数据", "test_data")]:
            if label in labels:
                position = labels.index(label)
                value = str(row[position] or "").strip() if position < len(row) else ""
                if label == "优先级" and value and value not in {"P0", "P1", "P2", "P3"}:
                    raise DocumentError(f"第 {row_number} 行的优先级应为 P0、P1、P2 或 P3")
                if value:
                    case[field] = value
        cases.append(case)
    if not cases:
        raise DocumentError("文件中没有用例，请在表头下填写数据")
    return cases


def import_cases(filename: str, content: bytes):
    name = PurePosixPath(filename.replace("\\", "/")).name[:255]
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in CASE_EXTENSIONS:
        raise DocumentError("用例文件仅支持 XLSX、XLS、CSV")
    if not content or len(content) > MAX_FILE_BYTES:
        raise DocumentError("用例文件不能为空且不能超过 10 MB")
    sources = []
    try:
        if suffix == ".csv":
            try:
                text = content.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = content.decode("gb18030")
            cases = _read_rows(csv.reader(io.StringIO(text)))
        elif suffix == ".xlsx":
            with _office_archive(content):
                book = load_workbook(io.BytesIO(content), read_only=True, data_only=False, keep_links=False)
            try:
                sheet = book["用例"] if "用例" in book.sheetnames else book.worksheets[0]
                if sheet.max_row > MAX_CASES + 100 or sheet.max_column > 64:
                    raise DocumentError("用例表格过大，请拆分文件")
                def rows():
                    for row in sheet.iter_rows():
                        if any(cell.data_type == "f" for cell in row):
                            raise DocumentError("用例中不能包含公式，请先粘贴为纯文本")
                        yield tuple(cell.value for cell in row)
                cases = _read_rows(rows())
                if "需求依据" in book.sheetnames:
                    source_sheet = book["需求依据"]
                    if source_sheet.max_row > 200 or source_sheet.max_column > 8:
                        raise DocumentError("需求依据表格过大")
                    total = 0
                    for index, row in enumerate(source_sheet.iter_rows(min_row=2), 1):
                        if any(cell.data_type == "f" for cell in row):
                            raise DocumentError("需求依据不能包含公式")
                        values = [str(cell.value or "") for cell in row]
                        if not any(values):
                            continue
                        if len(values) < 4:
                            raise DocumentError("需求依据表格式不完整")
                        total += len(values[3])
                        if total > MAX_TEXT_CHARS:
                            raise DocumentError("需求依据超过 6 万字，请拆分文件")
                        source = {"id": f"import-{index}", "file_id": "import", "filename": values[1][:255], "location": values[2][:255], "text": values[3]}
                        if len(values) > 4 and values[4] == "历史缺陷":
                            source["kind"] = "historical_defect"
                        sources.append(source)
            finally:
                book.close()
        else:
            import xlrd
            book = xlrd.open_workbook(file_contents=content, on_demand=True)
            try:
                sheet = book.sheet_by_name("用例") if "用例" in book.sheet_names() else book.sheet_by_index(0)
                if sheet.nrows > MAX_CASES + 100 or sheet.ncols > 64:
                    raise DocumentError("用例表格过大，请拆分文件")
                cases = _read_rows(sheet.row_values(index) for index in range(sheet.nrows))
            finally:
                book.release_resources()
        return {"name": name, "size": len(content), "case_count": len(cases), "kind": "cases", "warnings": []}, cases, sources
    except DocumentError:
        raise
    except Exception:
        raise DocumentError("用例文件解析失败，请检查文件格式、编码及是否损坏") from None


def output_precondition(case):
    stored = str(case.get("precondition") or "").strip()
    if stored:
        return stored
    blob = " ".join((str(case.get("name") or ""), str(case.get("scenario") or ""), case_text(case.get("steps") or "")))
    _, _, value = apply_precondition([], [], "", skip=mentions_login_or_permission(blob))
    return value


def bare_rule_title(value):
    """True when a title is only an internal rule id or the leftover word 规则."""
    text = re.sub(r"\s*[-–—:：/／]*\s*(?:规则)?R-\d+", "", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip(" -–—:：/／")
    return text in {"", "规则"}


def name_from_body(steps, expected):
    """Title stand-in when the model left only a rule id or the word 规则."""
    def first_line(value):
        lines = value if isinstance(value, list) else str(value or "").splitlines()
        return next((step_body(line) for line in lines if str(line).strip()), "")
    parts = (first_line(steps), first_line(expected))
    return "；".join(part for part in parts if part)[:300]


def output_case_name(case, original_name="", *, revision_in_business=None):
    name = str(case.get("name") or "")
    allow_bare = (revision_in_business is False and case.get("origin") in {"revised", "generated", "supplement"}
                  and not str(original_name).strip().startswith(("修订", "已修订")))
    cleaned = without_revision_label(name, allow_bare_prefix=allow_bare)
    if cleaned.strip() and not bare_rule_title(cleaned):
        return cleaned
    original = without_revision_label(original_name)
    if original.strip() and not bare_rule_title(original):
        return original
    # A title that is only R-0049 or 规则, or a historical generic title, has no
    # business name to retain. Reuse the operation and expected result without changing either body field.
    return name_from_body(case.get("steps"), case.get("expected")) or ("" if bare_rule_title(name) else name)


def export_cases(cases, result=None, sources=None, *, sequential_ids=False, original_cases=None):
    del result
    original_names = {case["id"]: case.get("name", "") for case in original_cases or []}
    revision_in_business = any("修订" in source.get("text", "") for source in sources) if sources is not None else None
    ids = {case["id"]: index for index, case in enumerate(cases, 1)} if sequential_ids else {}
    def case_id(value):
        return ids.get(value, value)
    book = Workbook()
    sheet = book.active; sheet.title = "用例"
    def append(target, values):
        # Explicit string cells keep leading zeroes and prevent spreadsheet formulas.
        target.append([_ILLEGAL.sub("", case_text(value)) for value in values])
        for cell in target[target.max_row]:
            cell.data_type = "s"
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        if sequential_ids and target.max_row > 1 and isinstance(values[0], int):
            target.cell(target.max_row, 1).value = values[0]
    append(sheet, HEADERS)
    for case in cases:
        append(sheet, [case_id(case["id"]), output_case_name(case, original_names.get(case["id"], ""), revision_in_business=revision_in_business), output_precondition(case), case.get("steps", ""), case.get("expected", "")])
    sheet.freeze_panes = "A2"; sheet.auto_filter.ref = sheet.dimensions
    for column, width in zip("ABCDE", (20, 38, 24, 75, 65)):
        sheet.column_dimensions[column].width = width
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="12364A")
    output = io.BytesIO(); book.save(output); book.close()
    return output.getvalue()
