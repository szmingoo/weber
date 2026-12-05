"""Check file-backed instruction routing and unchanged JSON wire contracts, offline."""
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app.business_prompts as prompts
from app.business_prompts import PromptError, case_prompt, case_prompt_bundle, prompt_section, requirement_prompt
from app.functional_testing.ai import CaseBatch, CaseDedupeReview, CaseErrorReview, CaseReview, METHODS, ask_json
from app.requirement_review.ai import review_requirements


CONFIG = {"base_url": "https://model.invalid/v1", "model": "qa-prompt-contract"}
CASE = {"priority": "P1", "test_data": ["空申请编号"],
    "defect_source_ids": ["d1-s1"], "name": "申请编号为空时应拒绝提交", "precondition": "已登录成功",
    "steps": ["准备空申请编号并提交申请"],
    "expected": ["拒绝提交且不创建申请"], "method": "错误推测法", "needs_confirmation": False}


def prompt_checks():
    original_cwd = Path.cwd()
    try:
        with TemporaryDirectory() as directory:
            os.chdir(directory)
            for kind, stages in [("generate", ["plan", "generate", "audit", "translate"]),
                                 ("review", ["review", "plan", "trace", "coverage", "generate", "audit", "dedupe", "translate"])]:
                for stage in stages:
                    value = case_prompt(kind, stage)
                    assert value and "D:/" not in value
            generated = case_prompt("generate", "generate")
            assert all(method in generated for method in METHODS)
            for kind in ("generate", "review"):
                for stage in ("generate", "audit"):
                    value = case_prompt(kind, stage)
                    assert "每个步骤对应一个预期结果" in value and "多个校验点" in value
                    assert "一条用例验证一个清晰判定点" not in value and "每例只保留一个判定点" not in value
            reviewed = case_prompt("review", "review")
            assert all(method in reviewed for method in METHODS)
            assert "与用例生成相同" in reviewed and "每个步骤对应一个预期结果" in reviewed
            assert "case_id" in case_prompt("review", "trace")
            assert "每个 case_id 恰好一次" in case_prompt("generate", "audit")
            assert "判定点相同的重复用例必须合并" in case_prompt("review", "dedupe")
            assert "不读需求" in case_prompt("review", "dedupe")
            assert "通读全文" in case_prompt("generate", "plan") and "通读全文" in case_prompt("review", "plan")
            assert "这段外面的步骤" in case_prompt("generate", "plan") and "这段外面的步骤" in case_prompt("review", "plan")
            assert "举一反三" in case_prompt("generate", "plan") and "举一反三" in case_prompt("review", "plan")
            assert "通读全文" not in case_prompt("review", "dedupe") and "这段外面的步骤" not in case_prompt("review", "dedupe") and "举一反三" not in case_prompt("review", "dedupe")
            assert "通读全文" in requirement_prompt()
            assert "判定点相同的重复用例必须合并" not in case_prompt("review", "review")
            assert "判定点相同的重复用例必须合并" not in case_prompt("review", "generate")
            assert "merges" not in CaseErrorReview.model_fields and "splits" not in CaseDedupeReview.model_fields
            req = requirement_prompt()
            assert all(name in req for name in ["A 层", "B 层", "C 层", "D 层", "八项对账", "第 2 步：疑点探针"])
            assert "十项对账" not in req and "不新增分层报告" in req
            assert "流程图必须写成文字" in req
            assert "推理过程" not in prompt_section("common", "case_translation")
    finally:
        os.chdir(original_cwd)
    print("PASS stage-specific prompts, eight-item requirements review and cwd-independent loading")


def reload_checks():
    with TemporaryDirectory() as directory, patch.object(prompts, "_ROOT", Path(directory)):
        root = Path(directory)
        writing = root / "用例编写.md"
        reviewing = root / "用例评审.md"
        requirements = root / "需求评审.md"
        # Arbitrary Markdown, repeated headings and UTF-8 BOM need no section keys.
        v1 = "# 任意标题\n\n## 我维护的规则\n业务规范甲\n\n## 我维护的规则\n继续补充"
        writing.write_text(v1, encoding="utf-8-sig")
        reviewing.write_text("评审规范甲", encoding="utf-8")
        requirements.write_text("需求规范甲", encoding="utf-8")
        generated = case_prompt_bundle("generate")
        reviewed = case_prompt_bundle("review")
        for bundle in (generated, reviewed):
            for stage, value in bundle.items():
                if stage in {"translate", "dedupe"}:
                    assert v1 not in value
                else:
                    assert v1 in value
        assert "评审规范甲" not in reviewed["dedupe"] and "不读需求" in reviewed["dedupe"]
        assert "评审规范甲" not in generated["generate"]
        assert "评审规范甲" in reviewed["review"]
        assert "需求规范甲" in requirement_prompt()
        writing.write_text("业务规范乙", encoding="utf-8")
        reviewing.write_text("评审规范乙", encoding="utf-8")
        requirements.write_text("需求规范乙", encoding="utf-8")
        assert v1 in generated["audit"] and "评审规范甲" in reviewed["review"]
        assert "业务规范乙" in case_prompt("generate", "generate")
        fresh = case_prompt_bundle("review")
        assert all("业务规范乙" in fresh[stage] and "评审规范乙" in fresh[stage]
                   for stage in ("review", "generate", "audit"))
        assert "需求规范乙" in requirement_prompt() and "需求规范甲" not in requirement_prompt()
        for bad_content in (b"", b" \r\n\t", b"\xff\xfe"):
            writing.write_bytes(bad_content)
            try:
                case_prompt_bundle("generate")
            except PromptError as exc:
                assert "用例编写.md" in str(exc)
            else:
                raise AssertionError("Invalid editable prompt was accepted")
        writing.unlink()
        try:
            case_prompt_bundle("generate")
        except PromptError as exc:
            assert "用例编写.md" in str(exc)
        else:
            raise AssertionError("Missing editable prompt was accepted")
        assert case_prompt("generate", "translate") == prompt_section("common", "case_translation")
    print("PASS whole-document replacement, live reload, workflow isolation and immutable job snapshots")


def wire_checks():
    client_type = httpx.Client
    responses, requests = [], []
    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(responses.pop(0), ensure_ascii=False)}}]})
    with patch("httpx.Client", side_effect=lambda **kw: client_type(transport=httpx.MockTransport(respond), **kw)):
        responses.append({"cases": [CASE]})
        result = ask_json(CONFIG, "qa-only", CaseBatch, case_prompt("generate", "generate"),
            {"rules": [{"id": "R-0001"}], "sources": [{"source_id": "d1-s1", "kind": "historical_defect"}], "methods": ["错误推测法"]})
        assert result.model_dump() == {"cases": [CASE]}
        wire = requests[-1]
        assert "业务链路" in wire["messages"][0]["content"] and "不能虚构缺陷编号" in wire["messages"][0]["content"]
        assert "需求没有涉及角色权限时" in wire["messages"][0]["content"]
        assert "不要作为专项补用例" in wire["messages"][0]["content"]
        assert "不输出待确认事项或追问" in wire["messages"][0]["content"]
        assert wire["response_format"]["json_schema"]["name"] == "CaseBatch"
        properties = wire["response_format"]["json_schema"]["schema"]["$defs"]["DraftCase"]["properties"]
        assert set(properties) == set(CASE) and properties["method"]["enum"] == ["错误推测法"]
        steps = ["输入有效账号密码登录", "清空申请编号后提交申请"]
        expected = ["登录成功并进入申请页面", "拒绝提交，显示编号不能为空，且不新增申请记录"]
        multi = {**CASE, "steps": steps, "expected": expected}
        responses.append({"cases": [multi]})
        multi_result = ask_json(CONFIG, "qa-only", CaseBatch, case_prompt("generate", "generate"),
            {"rules": [{"id": "R-0001"}], "sources": [{"source_id": "d1-s1", "kind": "historical_defect"}], "methods": ["错误推测法"]})
        assert multi_result.model_dump() == {"cases": [multi]}
        review = {"coverage": "缺少重复提交与空编号校验", "findings": [{"case_id": "001", "problem": "缺少拒绝后的数据校验", "suggestion": "核对无新增申请"}],
            "revisions": [{"case_id": "001", "name": CASE["name"], "steps": steps, "expected": expected, "reason": "补充逐步对应的可判定结果", "needs_confirmation": False}],
            "merges": [], "deletes": [], "splits": [], "questions": []}
        responses.append({**review, "questions": ["无待确认事项"]})
        result = ask_json(CONFIG, "qa-only", CaseReview, case_prompt("review", "review"), {"cases": [{"id": "001"}]})
        assert result.model_dump() == review and result.revisions[0].case_id == "001"
        review_schema = requests[-1]["response_format"]["json_schema"]["schema"]
        assert all(review_schema["$defs"][name]["properties"]["case_id"]["enum"] == ["001"] for name in ("Finding", "Revision"))
        assert "先查错误，再补缺失，最后排除冗余" in requests[-1]["messages"][0]["content"]
        assert "判定点相同的重复用例必须合并" not in requests[-1]["messages"][0]["content"]
        assert "判定点相同的重复用例必须合并" in case_prompt("review", "dedupe")
        assert "与用例生成相同" in requests[-1]["messages"][0]["content"]
        assert len(result.revisions[0].steps) == len(result.revisions[0].expected) == 2
        source = {"id": "f1-s1", "filename": "申请规则.txt", "location": "第一行", "text": "同一申请只能提交一次。"}
        report = {"issues": [{"title": "重复判定依据缺失", "severity": "medium", "category": "规则歧义",
            "needs_confirmation": True, "evidence": [{"source_id": "f1-s1", "quote": source["text"]}], "problem": "未说明如何识别同一申请", "impact": "重试可能被误拦截", "suggestion": "明确申请唯一标识", "questions": ["以什么标识去重？"], "acceptance_examples": ["相同标识重试返回原结果"]}], "open_questions": []}
        responses.append(report)
        result = review_requirements("核对申请提交规则", [source], CONFIG, "qa-only")
        assert requests[-1]["response_format"] == {"type": "json_object"}
        assert "完整性·八项对账" in requests[-1]["messages"][0]["content"]
        assert set(result) == {"issues", "open_questions", "counts", "confirmation_count"}
        assert result["issues"][0]["evidence_verified"] and result["issues"][0]["evidence"][0]["quote"] == source["text"]
        assert result["counts"] == {"high": 0, "medium": 1, "low": 0} and result["confirmation_count"] == 1
        assert result["open_questions"] == [] and all(not issue["questions"] for issue in result["issues"])
        with TemporaryDirectory() as directory, patch.object(prompts, "_ROOT", Path(directory)):
            target = Path(directory) / "需求评审.md"
            for version in ("需求业务版本甲", "需求业务版本乙"):
                target.write_text(version, encoding="utf-8")
                responses.append(report)
                result = review_requirements("核对申请提交规则", [source], CONFIG, "qa-only")
                assert version in requests[-1]["messages"][0]["content"]
                assert result["counts"] == {"high": 0, "medium": 1, "low": 0}
        assert not responses
    print("PASS actual request instruction routing, original case IDs, JSON fields and requirement evidence")


if __name__ == "__main__":
    prompt_checks()
    reload_checks()
    wire_checks()
