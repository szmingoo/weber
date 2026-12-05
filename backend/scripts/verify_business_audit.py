"""Audit ID recovery regression checks; no database or model requests."""
import copy
import io
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.functional_testing.ai import CaseAuditBatch
from app.functional_testing.audit import audit_with_id_recovery
from app.functional_testing.files import export_cases
from openpyxl import load_workbook

BASE = dict(priority="P1", test_data=["空编号"], defect_source_ids=[],
    name="编号为空时拒绝提交", steps=["清空编号并提交"], expected=["拒绝且不新增记录"], method="等价类划分法", needs_confirmation=False)
material = {"cases": [{"id": "TC-0007"}, {"id": "TC-0013"}], "rules": [{"id": "R-0001"}]}
original = copy.deepcopy(material)
for fault in ("duplicate", "missing", "unknown"):
    calls = []
    def request(value):
        ids = [case["id"] for case in value["cases"]]; calls.append(ids)
        if len(calls) == 1:
            ids = [ids[0], ids[0]] if fault == "duplicate" else ids[:1] if fault == "missing" else [ids[0], "foreign"]
        return CaseAuditBatch(cases=[{**BASE, "case_id": case_id, "name": "可靠单例结果" if len(value["cases"]) == 1 else "不可用批次结果"} for case_id in ids], questions=[])
    result = audit_with_id_recovery(material, request)
    assert [case.case_id for case in result.cases] == ["TC-0007", "TC-0013"]
    assert all(case.name == "可靠单例结果" for case in result.cases)
    assert calls == [["TC-0007", "TC-0013"], ["TC-0007"], ["TC-0013"]]
    assert material == original
calls = []
def valid(value):
    calls.append(1)
    return CaseAuditBatch(cases=[{**BASE, "case_id": case["id"]} for case in reversed(value["cases"])], questions=[])
assert len(audit_with_id_recovery(material, valid).cases) == 2 and len(calls) == 1
assert audit_with_id_recovery(material, lambda value: CaseAuditBatch(cases=[{**BASE, "case_id": "foreign"}], questions=[])) is None
book = load_workbook(io.BytesIO(export_cases([{**BASE, "id": "TC-0007"}], {"findings": [], "questions": ["不应导出的待确认事项"]})))
assert book.sheetnames == ["用例"]
assert not any("不应导出" in str(value) for row in book["用例"].values for value in row)
book.close()
cases = [{**BASE, "id": "TC-0007"}, {**BASE, "id": "SUP-0042", "direction": "正向"}]
result = {"cases": cases, "rules": [{"id": "R-0001", "name": "提交规则", "sources": [], "source_ids": [], "trigger": "提交", "threshold": "编号非空", "expected": "合法才提交", "needs_confirmation": False}],
    "findings": [{"case_id": "SUP-0042", "problem": "问题", "suggestion": "建议"}]}
result["coverage_summary"] = {"covered_rules": 1, "total_rules": 1, "gaps": [], "untraced_cases": []}
before = copy.deepcopy(result)
book = load_workbook(io.BytesIO(export_cases(cases, result, sequential_ids=True)))
assert book.sheetnames == ["用例"]
assert [row[0] for row in list(book["用例"].values)[1:]] == [1, 2]
assert book["用例"].max_column == 5 and book["用例"]["C2"].value == "已登录成功"
assert not {"规则覆盖对照表", "覆盖自检"}.intersection(book.sheetnames)
assert result == before
book.close()
print("PASS duplicate, missing and unknown ID recovery; no renumbering, data loss or unbounded retry")
