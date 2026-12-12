"""Verify case fidelity, model failures, multi-stage jobs and granular visibility.

Uses temporary owners and a fake model/queue. Never modifies real users' records.
"""
import asyncio
import copy
import io
import json
import secrets
import sys
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from openpyxl import Workbook, load_workbook
from sqlalchemy import delete

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import SyncSessionLocal
from app.functional_testing.ai import CaseAuditBatch, CaseBatch, CaseDedupeReview, CaseErrorReview, CaseReview, CaseTraceBatch, CaseTranslation, Coverage, METHODS, Plan, ask_json
from app.functional_testing.design import DIMENSIONS, check_design, register_plan
from app.functional_testing.language import case_needs_chinese
from app.functional_testing.files import HEADERS, case_text, export_cases, import_cases
from app.functional_testing.runner import collapse_identical_cases, document_translation_targets, execute_job, merge_review, narrow_dedupe, visible_case_name
from app.main import app
from app.models import FunctionalTestJob, PlatformRoleModuleVisibility, PlatformUser
from app.requirement_review.ai import ReviewError
from app.requirement_review.documents import DocumentError
from app.services.platform_modules import normalize_modules, has_module
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import BUSINESS_AI_QUEUE

CONFIG = ({"base_url": "https://model.invalid/v1", "model": "qa-local"}, "qa-model-only")
CASES = [
    {"id": "001", "name": "正常登录", "steps": "1. 准备有效账号\n2. 输入正确密码并登录", "expected": "进入首页", "origin": "original"},
    {"id": "SUP-0001", "name": "错误密码", "steps": "输入错误密码并登录", "expected": "提示密码错误，保持未登录", "origin": "original"},
]
SOURCES = [{"id": "f1", "file_id": "f1", "filename": "需求.txt", "location": "正文", "text": "登录要求：手机号为11位，密码不能为空，错误密码禁止登录。"}]
DESIGN = {"priority": "P1", "test_data": ["有效密码，手机号留空"], "defect_source_ids": []}
DRAFT = {**DESIGN, "name": "手机号为空", "steps": ["打开登录页", "不输入手机号，输入有效密码并提交"], "expected": ["登录页已打开", "提示手机号不能为空，保持未登录"], "method": "等价类划分法", "needs_confirmation": False}
RULE = {"id": "login", "name": "登录手机号校验", "source_ids": ["f1"], "trigger": "提交手机号登录", "threshold": "十一位数字", "expected": "有效手机号可登录，无效手机号拒绝登录", "needs_confirmation": False}
DIMENSION_CHECKS = [{"dimension": name, "applicable": False, "checks": [], "reason": "需求未明确，需确认"} for name in DIMENSIONS]


def method_checks_for(*applicable):
    return [{"method": name, "applicable": name in applicable, "reason": "需求写明了对应规则" if name in applicable else "需求未涉及该规则"} for name in METHODS]
FLOW = {"flow_type": "规则校验", "flow": ["输入手机号", "校验登录规则"]}


def rejects(callback, error, message):
    try:
        callback()
    except error as exc:
        assert message in str(exc), str(exc)
    else:
        raise AssertionError("Invalid input was accepted")


def file_checks():
    document_cases = [{"id":"TC-1", "name":"中文用例", "precondition":"无", "steps":["核对 PPG+ACC 传感方案", "Verify that no record is created"], "expected":["采用 PPG+ACC", "不创建记录"], "test_data":["Metadata must never enter translation"]}]
    before = copy.deepcopy(document_cases)
    targets = document_translation_targets(export_cases(document_cases), document_cases)
    assert len(targets) == 1 and next(iter(targets.values())) == (document_cases[0]["steps"],1,"Verify that no record is created")
    assert document_cases == before
    document_cases[0]["steps"][1] = "核对没有新增记录"
    assert not document_translation_targets(export_cases(document_cases), document_cases)
    data = export_cases(CASES, {"findings": [], "questions": []}, SOURCES)
    info, imported, sources = import_cases("../../cases.xlsx", data)
    assert info["name"] == "cases.xlsx" and len(imported) == 2
    assert [row["id"] for row in imported] == ["001", "SUP-0001"]
    assert imported[0]["steps"] == CASES[0]["steps"] and sources == []
    unsafe = [{**CASES[0], "id": "=1+1", "name": "+危险名称", "steps": "@内容", "expected": "-结果"}]
    raw = export_cases(unsafe)
    book = load_workbook(io.BytesIO(raw), data_only=False)
    assert all(cell.data_type == "s" for cell in book.active[2])
    assert book.active["A2"].value == "=1+1"; book.close()
    assert import_cases("cases.xlsx", raw)[1][0]["id"] == "=1+1"
    rejects(lambda: import_cases("cases.xlsx", export_cases([])), DocumentError, "没有用例")
    rejects(lambda: import_cases("cases.csv", "编号,用例名称,操作步骤\n001,a,b".encode()), DocumentError, "必须包含")
    without_id = import_cases("cases.csv", "用例名称,操作步骤,预期结果\n登录,打开登录页,进入首页".encode())[1]
    assert without_id[0]["id"] == "1" and [without_id[0][field] for field in ("name", "steps", "expected")] == ["登录", "打开登录页", "进入首页"]
    assert case_text(["1. 登录", "4. 4. 提交", "/step2: 核对"]) == "1. 登录\n2. 提交\n3. 核对"
    from app.functional_testing.language import apply_precondition
    steps, expected, precondition = apply_precondition(["提交申请"], ["申请已提交"], "", skip=False)
    assert (steps, expected, precondition) == (["提交申请"], ["申请已提交"], "已登录成功")
    steps, expected, precondition = apply_precondition(["已登录成功", "提交申请"], ["已登录成功", "申请已提交"], "", skip=False)
    assert steps == ["提交申请"] and precondition == "已登录成功"
    _, _, precondition = apply_precondition(["输入密码并登录"], ["进入首页"], "已登录成功", skip=True)
    assert precondition == "无"
    duplicated = import_cases("cases.csv", "编号,用例名称,操作步骤,预期结果\n001,a,b,c\n001,d,e,f".encode())[1]
    assert [row["id"] for row in duplicated] == ["001", "1"] and [row["name"] for row in duplicated] == ["a", "d"]
    rejects(lambda: import_cases("cases.csv", "编号,用例名称,操作步骤,预期结果\n001,a,,c".encode()), DocumentError, "操作步骤")
    rejects(lambda: import_cases("cases.xlsx", b"broken zip"), DocumentError, "解析失败")
    book = Workbook(); book.active.append(HEADERS); book.active.append(["001", "a", "=1+1", "c"])
    buffer = io.BytesIO(); book.save(buffer); book.close()
    rejects(lambda: import_cases("cases.xlsx", buffer.getvalue()), DocumentError, "公式")
    assert normalize_modules(["/business-tests/generation"]) == ["/business-tests", "/business-tests/generation"]
    assert has_module(["/business-tests"], "/business-tests/review")
    assert not has_module(["/business-tests", "/business-tests/generation"], "/business-tests/review")
    for removed in ("rule_ids", "direction"):
        rejects(lambda: CaseBatch(cases=[{**DRAFT, removed: [] if removed == "rule_ids" else "正向"}]), ValueError, "extra_forbidden")
    cited = {**DESIGN, "defect_source_ids": ["f1"]}
    check_design(cited, {"R-0001": RULE}, {"f1": SOURCES[0]})
    assert cited["defect_source_ids"] == [] and cited["needs_confirmation"] is True
    print("PASS required name/steps/expected, optional IDs, leading zeroes and formula-safe XLSX")


def provider_checks():
    client = httpx.Client
    calls = []
    def handler(request):
        body = json.loads(request.content); calls.append(body)
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer qa-model-only"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"cases": [DRAFT]})}}]})
    with patch("app.functional_testing.ai.httpx.Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(handler), **kw)):
        value = ask_json(*CONFIG, CaseBatch, "生成用例", {"text": "需求资料"})
        assert value.cases[0].method in METHODS and calls[0]["response_format"]["type"] == "json_schema"
    english = {**DRAFT, "name": "Validate empty phone", "steps": ["Submit without phone"], "expected": ["Reject login"]}
    language_calls = []
    def language_handler(request):
        body = json.loads(request.content); language_calls.append(body)
        properties = body["response_format"]["json_schema"]["schema"]["$defs"]["DraftCase"]["properties"]
        assert "rule_ids" not in properties and "direction" not in properties
        assert properties["defect_source_ids"]["items"]["enum"] == ["d1-1"]
        assert len(language_calls) == 1, "Generation must not start translation"
        draft = {**english, "defect_source_ids": ["d1-1"]}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"cases": [draft]})}}]})
    with patch("app.functional_testing.ai.httpx.Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(language_handler), **kw)):
        translated = ask_json(*CONFIG, CaseBatch, "生成", {"rules": [{"id": "R-0001"}], "sources": [{"source_id": "d1-1", "kind": "historical_defect"}]})
        assert translated.cases[0].name == english["name"] and translated.cases[0].defect_source_ids == ["d1-1"]
    assert len(language_calls) == 1
    plan = Plan(summary="核对登录规则", rules=[RULE], scenarios=[{**FLOW, "name": "Positive Login", "focus": ["登录成功"], "methods": ["场景法"], "source_ids": ["f1"], "rule_ids": ["login"], "needs_confirmation": False}], questions=[], dimension_checks=DIMENSION_CHECKS, method_checks=method_checks_for("场景法"))
    planning_calls = []
    def translate_plan(request):
        body = json.loads(request.content); planning_calls.append(body)
        assert len(planning_calls) == 1, "Planning must not start translation"
        content = plan.model_dump()
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}]})
    with patch("app.functional_testing.ai.httpx.Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(translate_plan), **kw)):
        translated_plan = ask_json(*CONFIG, Plan, "提取规则并规划用例", {})
        assert translated_plan.scenarios[0].name == "Positive Login"
        assert translated_plan.rules[0].id == "login" and translated_plan.scenarios[0].rule_ids == ["login"]
        assert len(planning_calls) == 1
    for config, expected_options in [
        ({"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-flash"}, {"thinking": {"type": "disabled"}}),
        ({"provider": "qwen", "base_url": "https://workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"}, {"enable_thinking": False}),
    ]:
        cloud_calls = []
        def cloud_handler(request):
            body = json.loads(request.content); cloud_calls.append(body)
            assert body["response_format"] == {"type": "json_object"}
            assert all(body.get(key) == value for key, value in expected_options.items())
            assert "JSON 结构示例" in body["messages"][0]["content"]
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"cases": [DRAFT]})}}]})
        with patch("app.functional_testing.ai.httpx.Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(cloud_handler), **kw)):
            assert ask_json(config, "qa-cloud-key", CaseBatch, "生成", {}).cases
        assert len(cloud_calls) == 1
    for response, message in [
        (httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}), "截断"),
        (httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]}), "格式不完整"),
        (httpx.Response(401, text="private diagnostic"), "认证失败"),
        (httpx.Response(400, text="context length exceeded"), "HTTP 400"),
    ]:
        count = []
        def reject(request):
            count.append(1); return response
        with patch("app.functional_testing.ai.httpx.Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(reject), **kw)):
            rejects(lambda: ask_json(*CONFIG, CaseBatch, "生成", {}), ReviewError, message)
        assert len(count) == (2 if message == "格式不完整" else 1)
    print("PASS local structured-output contract, truncated output and safe provider failures")


async def lifecycle_checks():
    users, owners, roles, calls = [], [], [], []
    suffix = secrets.token_hex(4)
    with SyncSessionLocal() as db:
        for index, role in enumerate(["admin", "admin", f"qa{suffix}"]):
            account = PlatformUser(username=f"BusinessQa{chr(65+index)}{suffix}", phone="138" + f"{secrets.randbelow(100_000_000):08d}", password_hash="unused-test", role=role, created_at=shanghai_now())
            db.add(account); db.flush(); users.append((account.id, account.username)); owners.append(f"user:{account.id}")
        db.add(PlatformRoleModuleVisibility(role=users and f"qa{suffix}", modules=[])); roles.append(f"qa{suffix}"); db.commit()
    headers = [{"Cookie": f"{settings.auth_cookie_name}={issue_session(name)}"} for _, name in users]
    def fake(config, key, schema, instruction, material, images=None):
        calls.append(schema.__name__)
        if schema is Plan:
            source_ids = [source["source_id"] for source in material["sources"]]
            return Plan(summary="覆盖登录业务", rules=[{**RULE, "source_ids": source_ids}], scenarios=[{**FLOW, "name": "登录输入校验", "focus": ["手机号为空", "手机号长度"], "methods": ["等价类划分法", "边界值分析法"], "source_ids": source_ids, "rule_ids": ["login"], "needs_confirmation": False}], questions=[], dimension_checks=DIMENSION_CHECKS, method_checks=method_checks_for("等价类划分法", "边界值分析法"))
        if schema is CaseBatch:
            return CaseBatch(cases=[{**DRAFT}, {**DRAFT, "name": "十一位有效手机号登录成功", "steps": ["输入十一位已注册手机号和正确密码并提交"], "expected": ["进入首页并建立登录态"], "method": "边界值分析法"}])
        if schema is CaseAuditBatch:
            checked = []
            for case in material["cases"]:
                value = {**{field: case[field] for field in DRAFT}, "case_id": case["id"]}
                if value["expected"] == ["非法输入却建立登录态（自检前）"]:
                    value.update(expected=["拒绝登录且不建立登录态"], test_data=["手机号留空，正确密码"])
                checked.append(value)
            return CaseAuditBatch(cases=checked, questions=[])
        if schema is CaseTraceBatch:
            return CaseTraceBatch(cases=[{**DESIGN, "case_id": case["id"]} for case in material["cases"]])
        if schema is CaseDedupeReview:
            return CaseDedupeReview(merges=[], revisions=[], deletes=[])
        if schema in (CaseReview, CaseErrorReview):
            case_id = material["cases"][0]["id"]
            revision = {"case_id": case_id, "name": "正确账号密码登录", "steps": ["准备有效账号", "输入正确账号密码并提交"], "expected": ["已准备有效账号", "进入首页并显示登录账号"], "reason": "补充可核验的登录态结果", "needs_confirmation": False}
            if schema is CaseErrorReview:
                return CaseErrorReview(coverage="已覆盖正常登录和错误密码，未覆盖空手机号与长度边界", findings=[], revisions=[revision], questions=[])
            return CaseReview(coverage="已覆盖正常登录和错误密码，未覆盖空手机号与长度边界", findings=[], revisions=[revision], merges=[], questions=[])
        if schema is Coverage:
            return Coverage(coverage="登录校验")
        if schema is CaseTranslation:
            assert set(material) == {"items"}
            return CaseTranslation(items=[{"key":item["key"], "text":"中文登录用例"} for item in material["items"]])
        raise AssertionError(schema)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local", headers=headers[0]) as client:
            root = "/api/business-tests"
            assert (await client.get(root + "/capabilities", headers=headers[2])).status_code == 403
            assert (await client.get(root + "/template")).status_code == 200
            invalid = await client.post(root + "/imports/preview", files={"case_file": ("bad.csv", b"bad")})
            assert invalid.status_code == 422
            with patch("app.routers.functional_testing.model_configuration", return_value=CONFIG), patch("app.workers.functional_testing.functional_test_job.apply_async") as dispatch, patch("app.functional_testing.runner.model_configuration", return_value=CONFIG), patch("app.functional_testing.runner.ask_json", side_effect=fake):
                for workflow in ("generate", "review"):
                    for field in ("files", "defect_files"):
                        uploads = [(field, (f"document-{index}.txt", SOURCES[0]["text"].encode())) for index in range(2)]
                        if field != "files":
                            uploads.append(("files", ("req.txt", SOURCES[0]["text"].encode())))
                        if workflow == "review":
                            uploads.append(("case_file", ("cases.xlsx", export_cases(CASES))))
                        invalid_multiple = await client.post(root + "/jobs", data={"kind": workflow, "title": "重复文件校验", "description": "验证单文件限制"}, files=uploads)
                        assert invalid_multiple.status_code == 422 and "一个文件" in invalid_multiple.json()["detail"]
                assert not dispatch.called
                for data, files in [
                    ({"kind": "review"}, {"case_file": ("cases.xlsx", export_cases(CASES))}),
                    ({"kind": "generate"}, {"files": ("req.txt", b"requirement")}),
                ]:
                    assert (await client.post(root + "/jobs", data=data, files=files)).status_code == 422
                async def create(kind="generate", input_cases=CASES):
                    data = {"kind": kind, "description": "验证登录功能", "title": "自定义业务测试名称"}
                    files = [("files", ("requirements.txt", SOURCES[0]["text"].encode()))]
                    if kind == "review": files.append(("case_file", ("cases.xlsx", export_cases(input_cases, {}, SOURCES))))
                    value = await client.post(root + "/jobs", data=data, files=files)
                    assert value.status_code == 202, value.text
                    assert value.json()["title"] == "自定义业务测试名称"
                    return value.json()["id"]
                generation = await create()
                assert dispatch.call_args.kwargs["queue"] == BUSINESS_AI_QUEUE
                # One account may submit more than the four execution slots, including mixed kinds.
                parallel_ids = await asyncio.gather(create(), create(), create("review"), create("review"), create())
                assert len(set(parallel_ids)) == 5
                assert all(call.kwargs["queue"] == BUSINESS_AI_QUEUE for call in dispatch.call_args_list)
                for parallel_id in parallel_ids:
                    assert (await client.post(f"{root}/jobs/{parallel_id}/cancel")).json()["status"] == "cancelled"
                duplicate = await client.post(root + "/jobs", data={"kind": "review", "description": "需求"}, files=[("case_file", ("cases.xlsx", export_cases(CASES))), ("files", ("req.txt", b"requirement"))])
                assert duplicate.status_code == 202
                await client.post(f"{root}/jobs/{duplicate.json()['id']}/cancel")
                assert (await client.get(f"{root}/jobs/{generation}/export")).status_code == 409
                assert (await client.delete(f"{root}/jobs/{generation}")).status_code == 409
                for method, path in [("GET", ""), ("GET", "/export"), ("POST", "/cancel"), ("POST", "/retry"), ("DELETE", "")]:
                    assert (await client.request(method, f"{root}/jobs/{generation}{path}", headers=headers[1])).status_code == 404
                with TemporaryDirectory() as directory, patch("app.business_prompts._ROOT", Path(directory)):
                    prompt_file = Path(directory) / "用例编写.md"
                    prompt_file.write_text("本任务提示词版本甲", encoding="utf-8")
                    instructions = []
                    def replace_during_job(config, key, schema, instruction, material, images=None):
                        instructions.append(instruction)
                        prompt_file.write_text("下一任务提示词版本乙", encoding="utf-8")
                        return fake(config, key, schema, instruction, material)
                    with patch("app.functional_testing.runner.ask_json", side_effect=replace_during_job):
                        await asyncio.to_thread(execute_job, generation)
                    assert len(instructions) > 1
                    assert all("本任务提示词版本甲" in value and "下一任务提示词版本乙" not in value for value in instructions)
                call_count = len(calls); await asyncio.to_thread(execute_job, generation); assert len(calls) == call_count
                done = (await client.get(f"{root}/jobs/{generation}")).json()
                assert done["status"] == "completed" and done["case_count"] == 2 and done["model_name"] == "qa-local"
                assert "CaseTranslation" not in calls
                exported = await client.get(f"{root}/jobs/{generation}/export")
                assert exported.headers["cache-control"] == "no-store"
                info, cases, sources = import_cases("generated.xlsx", exported.content)
                assert len(cases) == 2 and sources == [] and [case["id"] for case in cases] == [str(index) for index in range(1, 3)]
                # All generation and audits finish before any case-only translation.
                final_events = []
                before_translation = []
                sentinel = "Requirement document must never enter translation"
                def generated_document(*args, **kwargs):
                    final_events.append("CaseDocument")
                    assert "CaseAuditBatch" in final_events
                    return export_cases(*args, **kwargs)
                def english_generated(config, key, schema, instruction, material, images=None):
                    final_events.append(schema.__name__)
                    if schema is CaseTranslation:
                        assert set(material) == {"items"} and sentinel not in json.dumps(material)
                        assert all(set(item) == {"key","text"} for item in material["items"])
                        assert "CaseAuditBatch" in final_events and "CaseDocument" in final_events
                        with SyncSessionLocal() as db:
                            before_translation.extend(copy.deepcopy(db.get(FunctionalTestJob, final_id).result["cases"]))
                        return CaseTranslation(items=[{"key":item["key"], "text":"  3. 中文译文 - R-0099  "} for item in material["items"]])
                    value = fake(config, key, schema, instruction, material)
                    if schema is CaseBatch:
                        for index, case in enumerate(value.cases, 1):
                            case.name = f"Reject empty phone for account {index}"
                            case.steps = [f"Submit account {index} without phone"]
                            case.expected = ["Reject login without creating a session"]
                    return value
                final_id = await create()
                with SyncSessionLocal() as db:
                    row = db.get(FunctionalTestJob, final_id)
                    row.sources = [{**source, "text":source["text"] + "\n" + sentinel} for source in row.sources]
                    db.commit()
                with patch("app.functional_testing.runner.ask_json", side_effect=english_generated), patch("app.functional_testing.runner.export_cases", side_effect=generated_document):
                    await asyncio.to_thread(execute_job, final_id)
                final = (await client.get(f"{root}/jobs/{final_id}")).json()
                assert final["status"] == "completed", final.get("error")
                assert final_events[-1] == "CaseTranslation" and final_events.count("CaseTranslation") == 1
                assert all(case["origin"] == "generated" and not case_needs_chinese(case) for case in final["result"]["cases"])
                assert final["case_count"] == 2
                for before, after in zip(before_translation, final["result"]["cases"]):
                    assert {key:value for key,value in before.items() if key not in {"name","steps","expected"}} == {key:value for key,value in after.items() if key not in {"name","steps","expected"}}
                    assert after["name"] == "  3. 中文译文 - R-0099  "
                    assert after["steps"] == after["expected"] == ["  3. 中文译文 - R-0099  "]
                print("PASS Chinese cases skip translation; only final English text translates, without requirement text, metadata or postprocessing")
                def mixed_methods(config, key, schema, instruction, material, images=None):
                    if schema is Plan:
                        source_ids = [source["source_id"] for source in material["sources"]]
                        return Plan(summary="按适用方法设计登录测试", rules=[{**RULE, "source_ids": source_ids}], scenarios=[{"name": "登录流程", "focus": ["登录主流程", "异常分支"], "methods": METHODS, "source_ids": source_ids, "rule_ids": ["login"], "flow_type": "主流程", "flow": ["触发登录", "校验账号", "建立登录态"], "needs_confirmation": False}], questions=[], dimension_checks=DIMENSION_CHECKS, method_checks=method_checks_for(*METHODS))
                    if schema is CaseBatch:
                        return CaseBatch(cases=[{**DRAFT, "name": f"测试账号{index}正确登录", "steps": [f"准备已注册且启用的测试账号{index}", "打开登录页并输入正确账号密码", "提交登录请求并核对登录态"], "expected": ["已准备符合需求的账号", "登录页接受输入", f"进入首页并显示测试账号{index}，登录态有效"], "method": method} for index, method in enumerate(METHODS, 1)])
                    return fake(config, key, schema, instruction, material)
                mixed_id = await create()
                with patch("app.functional_testing.runner.ask_json", side_effect=mixed_methods):
                    await asyncio.to_thread(execute_job, mixed_id)
                mixed = (await client.get(f"{root}/jobs/{mixed_id}")).json()
                assert mixed["status"] == "completed" and mixed["case_count"] == len(METHODS)
                assert {case["method"] for case in mixed["result"]["cases"]} == set(METHODS)
                assert [case["id"] for case in mixed["result"]["cases"]] == [f"TC-{index:04d}" for index in range(1, len(METHODS) + 1)]
                assert "请下载全量用例，人工复核下是否有遗漏的测试点，也可以重新生成用例" in mixed["result"]["summary"] and "个场景" not in mixed["result"]["summary"]
                mixed_export = await client.get(f"{root}/jobs/{mixed_id}/export")
                workbook = load_workbook(io.BytesIO(mixed_export.content))
                assert workbook["用例"].max_row == len(METHODS) + 1
                assert [row[0] for row in list(workbook["用例"].values)[1:]] == list(range(1, len(METHODS) + 1))
                assert workbook.sheetnames == ["用例"]
                assert "coverage_summary" not in mixed["result"]
                assert all("rule_ids" not in case and "direction" not in case for case in mixed["result"]["cases"])
                assert tuple(next(workbook["用例"].values)) == HEADERS and workbook["用例"].max_column == 5
                assert not {"覆盖自检", "规则覆盖对照表"}.intersection(workbook.sheetnames)
                assert "P0" not in mixed["result"]["summary"]
                workbook.close()
                def inconsistent_draft(config, key, schema, instruction, material, images=None):
                    value = fake(config, key, schema, instruction, material)
                    if schema is CaseBatch:
                        value.cases[0].steps = ["不输入手机号，输入有效密码并提交"]
                        value.cases[0].expected = ["非法输入却建立登录态（自检前）"]
                    return value
                audit_id = await create()
                with patch("app.functional_testing.runner.ask_json", side_effect=inconsistent_draft):
                    await asyncio.to_thread(execute_job, audit_id)
                audited = (await client.get(f"{root}/jobs/{audit_id}")).json()
                assert audited["status"] == "completed", audited.get("error")
                assert audited["result"]["cases"][0]["expected"] == ["拒绝登录且不建立登录态"]
                assert audited["result"]["cases"][0]["test_data"] == ["手机号留空，正确密码"]
                assert len(audited["result"]["dimension_checks"]) == 8 and "CaseAuditBatch" in calls
                text_only = await client.post(root + "/jobs", data={"kind": "generate", "description": "只填写描述的登录需求"})
                assert text_only.status_code == 422 and "需求文档" in text_only.json()["detail"]
                no_requirement = await client.post(root + "/jobs", data={"kind": "review", "description": "评审登录功能"}, files={"case_file": ("cases.xlsx", export_cases(CASES, {}, SOURCES))})
                assert no_requirement.status_code == 422 and "需求文档" in no_requirement.json()["detail"]
                for missing_kind in ["generate", "review"]:
                    uploads = [("defect_files", ("bug.txt", b"historical defect"))]
                    if missing_kind == "review": uploads.append(("case_file", ("cases.xlsx", export_cases(CASES))))
                    response = await client.post(root + "/jobs", data={"kind": missing_kind, "description": "只有历史缺陷"}, files=uploads)
                    assert response.status_code == 422 and "需求文档" in response.json()["detail"]
                review = await create("review")
                translation_count = calls.count("CaseTranslation")
                await asyncio.to_thread(execute_job, review)
                completed = (await client.get(f"{root}/jobs/{review}")).json()
                assert completed["status"] == "completed" and completed["original_count"] == 2
                assert calls.count("CaseTranslation") == translation_count
                assert completed["case_count"] == 4 and completed["revised_count"] == 1 and completed["supplement_count"] == 2
                ids = [row["id"] for row in completed["result"]["cases"]]
                assert ids == ["001", "SUP-0001", "SUP-0002", "SUP-0003"]
                assert visible_case_name("幂等验证 - R-0002") == "幂等验证"
                assert visible_case_name("规则") == ""
                assert visible_case_name("R-0049") == ""
                full = import_cases("full.xlsx", (await client.get(f"{root}/jobs/{review}/export")).content)[1]
                assert [row["id"] for row in full] == [str(index) for index in range(1, len(ids) + 1)] and full[1]["expected"] == CASES[1]["expected"]
                cancelled = await create()
                assert (await client.post(f"{root}/jobs/{cancelled}/cancel")).json()["status"] == "cancelled"
                call_count = len(calls); await asyncio.to_thread(execute_job, cancelled); assert len(calls) == call_count
                retry = await client.post(f"{root}/jobs/{cancelled}/retry"); assert retry.status_code == 202
                stale_id = retry.json()["id"]
                with SyncSessionLocal() as db:
                    db.get(FunctionalTestJob, stale_id).created_at = shanghai_now() - timedelta(hours=1); db.commit()
                assert (await client.get(f"{root}/jobs/{stale_id}")).json()["status"] == "failed"
                malformed = CaseReview(coverage="覆盖", findings=[{"case_id": "unknown", "problem": "问题", "suggestion": "建议"}], revisions=[], merges=[], questions=[])
                assert merge_review(copy.deepcopy(CASES), malformed) == ([], [], [])
                duplicate_cases = [
                    {"id": "001", "name": "登录", "steps": ["打开登录页"], "expected": ["进入首页"]},
                    {"id": "002", "name": "再次登录", "steps": ["打开登录页"], "expected": ["进入首页"]},
                    {"id": "003", "name": "登录", "steps": ["打开登录页"], "expected": ["进入首页"]},
                ]
                merged = CaseReview(coverage="覆盖", findings=[{"case_id": "002", "problem": "与登录重复", "suggestion": "去掉"}], revisions=[], merges=[{"keep_id": "001", "drop_id": "002", "reason": "判定点相同"}], questions=[])
                findings, dropped, created = merge_review(duplicate_cases, merged)
                assert dropped == ["002"] and created == [] and findings[-1]["case_id"] == "001" and all(item["case_id"] != "002" for item in findings)
                editable = [
                    {"id": "010", "name": "一次提交多个错误", "steps": ["空手机号和错误密码一起提交"], "expected": ["拒绝登录"]},
                    {"id": "011", "name": "没有独立测试点", "steps": ["重复打开页面"], "expected": ["页面打开"]},
                ]
                changed = CaseReview(coverage="覆盖", findings=[], revisions=[], merges=[], deletes=[{"case_id": "011", "reason": "没有独立测试点"}],
                    splits=[{"case_id": "010", "name": "手机号为空时拒绝登录", "steps": ["手机号留空并提交"], "expected": ["拒绝登录且不建立登录态"],
                             "extras": [{"name": "密码错误时拒绝登录", "steps": ["输入错误密码并提交"], "expected": ["提示密码错误且不建立登录态"]}],
                             "reason": "两个无关无效条件需要拆开"}], questions=[])
                split_findings, split_dropped, split_created = merge_review(editable, changed)
                assert split_dropped == ["011"] and editable[0]["name"] == "手机号为空时拒绝登录" and editable[0]["origin"] == "revised"
                unspecified = [{"id": "012", "name": "阈值未写", "steps": ["1. 提交申请"], "expected": ["1. 需求未明确"]}]
                kept_review = CaseReview(coverage="覆盖", findings=[], revisions=[], merges=[], deletes=[{"case_id": "012", "reason": "预期不明确"}], questions=[])
                assert merge_review(unspecified, kept_review)[1] == []
                assert split_created[0]["name"] == "密码错误时拒绝登录" and any(item["case_id"] == "010" for item in split_findings)
                dedupe_cases = [
                    {"id": "001", "name": "登录", "steps": ["打开登录页"], "expected": ["进入首页"], "origin": "original"},
                    {"id": "002", "name": "再次登录", "steps": ["打开登录页"], "expected": ["进入首页"], "origin": "original"},
                    {"id": "003", "name": "补充登录", "steps": ["打开登录页"], "expected": ["进入首页"], "origin": "supplement"},
                ]
                dedupe_review = CaseDedupeReview(merges=[{"keep_id": "001", "drop_id": "002", "reason": "判定点相同"}], revisions=[{"case_id": "003", "name": "不该改", "steps": ["改掉补充用例"], "expected": ["不该出现"], "reason": "这不是保留用例", "needs_confirmation": False}], deletes=[{"case_id": "003", "reason": "不该删补充用例"}])
                narrowed = narrow_dedupe(dedupe_review, dedupe_cases)
                assert narrowed.revisions == [] and narrowed.deletes == [] and [item.drop_id for item in narrowed.merges] == ["002"]
                kept_revision = CaseDedupeReview(merges=[{"keep_id": "003", "drop_id": "002", "reason": "判定点相同"}], revisions=[{"case_id": "003", "name": "登录", "steps": ["打开登录页", "核对账号"], "expected": ["进入首页", "显示账号"], "reason": "补上独有校验点", "needs_confirmation": False}], deletes=[{"case_id": "002", "reason": "去掉重复用例"}])
                folded = narrow_dedupe(kept_revision, dedupe_cases)
                assert [item.case_id for item in folded.revisions] == ["003"] and [item.case_id for item in folded.deletes] == ["002"]
                merge_review(dedupe_cases, folded)
                assert dedupe_cases[2]["origin"] == "supplement" and dedupe_cases[2]["name"] == "登录"
                kept, identical_findings = collapse_identical_cases(duplicate_cases)
                assert [case["id"] for case in kept] == ["001", "002"] and identical_findings[0]["case_id"] == "001"
                interrupted = await create()
                with patch("app.functional_testing.runner.ask_json", side_effect=ReviewError("模拟模型中断")):
                    await asyncio.to_thread(execute_job, interrupted)
                assert (await client.get(f"{root}/jobs/{interrupted}")).json()["status"] == "failed"
                assert (await client.get(f"{root}/jobs/{interrupted}/export")).status_code == 409
                for defect_uploads in [[("defect_files", ("bad.exe", b"data"))], [("defect_files", ("empty.txt", b""))], [("defect_files", (f"bug-{index}.txt", b"defect")) for index in range(6)]]:
                    assert (await client.post(root + "/jobs", data={"kind": "generate", "description": "登录规则"}, files=[("files", ("req.txt", SOURCES[0]["text"].encode())), *defect_uploads])).status_code == 422
                with patch("app.routers.functional_testing.MAX_TOTAL_BYTES", 10):
                    assert (await client.post(root + "/jobs", data={"kind": "generate", "description": "登录规则"}, files=[("files", ("req.txt", b"12345678")), ("defect_files", ("bug.txt", b"12345678"))])).status_code == 422
                history_materials = []
                def historical_fake(config, key, schema, instruction, material, images=None):
                    if schema is Plan:
                        assert any(source["kind"] == "historical_defect" for source in material["sources"])
                        history_materials.append(material)
                    if schema is CaseBatch:
                        generated = fake(config, key, schema, instruction, material)
                        if "错误推测法" in material.get("methods", []):
                            defect_ids = [source["source_id"] for source in material["sources"] if source.get("kind") == "historical_defect"]
                            generated.cases[0].method = "错误推测法"
                            generated.cases[0].defect_source_ids = defect_ids
                            generated.cases[0].steps.insert(0, "来源：历史缺陷 BUG-42，核对空手机号登录回归")
                            generated.cases[0].expected.insert(0, "已按历史缺陷 BUG-42 的记录准备复现")
                        return generated
                    return fake(config, key, schema, instruction, material)
                for history_kind in ["generate", "review"]:
                    uploads = [("files", ("req.txt", SOURCES[0]["text"].encode())), ("defect_files", ("历史缺陷.csv", "缺陷编号,复现步骤,预期结果\nBUG-42,空手机号提交登录曾未拦截,禁止建立登录态".encode()))]
                    if history_kind == "review":
                        uploads.append(("case_file", ("cases.xlsx", export_cases(CASES, {}, SOURCES))))
                    history_job = await client.post(root + "/jobs", data={"kind": history_kind, "description": "验证登录规则与历史缺陷回归", "title": "历史缺陷验收"}, files=uploads)
                    assert history_job.status_code == 202, history_job.text
                    history_id = history_job.json()["id"]
                    assert any(item.get("kind") == "historical_defect" for item in history_job.json()["files"])
                    with patch("app.functional_testing.runner.ask_json", side_effect=historical_fake):
                        await asyncio.to_thread(execute_job, history_id)
                    detail = (await client.get(f"{root}/jobs/{history_id}")).json()
                    assert detail["status"] == "completed", detail.get("error")
                    regression = next(case for case in detail["result"]["cases"] if case.get("method") == "错误推测法")
                    assert regression["defect_source_ids"] and any("历史缺陷.csv" in value for value in regression["defect_sources"])
                    _, exported_cases, exported_sources = import_cases("all.xlsx", (await client.get(f"{root}/jobs/{history_id}/export")).content)
                    assert len(exported_cases) == detail["case_count"] and exported_sources == []
                    retried = await client.post(f"{root}/jobs/{history_id}/retry")
                    assert retried.status_code == 202
                    with SyncSessionLocal() as db:
                        assert db.get(FunctionalTestJob, retried.json()["id"]).sources == db.get(FunctionalTestJob, history_id).sources
                    await client.post(f"{root}/jobs/{retried.json()['id']}/cancel")
                assert len(history_materials) >= 2
                old_id = await create()
                await client.post(f"{root}/jobs/{old_id}/cancel")
                with SyncSessionLocal() as db:
                    db.get(FunctionalTestJob, old_id).sources = [{"id": "description", "file_id": "description", "filename": "需求描述", "location": "用户输入", "text": "旧任务无需求文档"}]
                    db.commit()
                old_retry = await client.post(f"{root}/jobs/{old_id}/retry")
                assert old_retry.status_code == 422 and "需求文档" in old_retry.json()["detail"]
                english_cases = [{**case, "name": "Login succeeds", "steps": "Enter account and password", "expected": "Show home page"} for case in CASES]
                translated_id = await create("review", english_cases)
                review_events, review_before_translation = [], []
                def reviewed_document(*args, **kwargs):
                    review_events.append("CaseDocument")
                    assert "CaseDedupeReview" in review_events
                    return export_cases(*args, **kwargs)
                with SyncSessionLocal() as db:
                    input_snapshot = copy.deepcopy(db.get(FunctionalTestJob, translated_id).input_cases)
                def reviewed_translation(config, key, schema, instruction, material, images=None):
                    review_events.append(schema.__name__)
                    if schema is CaseTranslation:
                        assert "CaseDedupeReview" in review_events and "CaseAuditBatch" in review_events and "CaseDocument" in review_events
                        assert set(material) == {"items"} and all(set(item) == {"key","text"} for item in material["items"])
                        with SyncSessionLocal() as db:
                            review_before_translation.extend(copy.deepcopy(db.get(FunctionalTestJob, translated_id).result["cases"]))
                        return CaseTranslation(items=[{"key":item["key"], "text":"  3. 仅翻译正文 - R-0099  "} for item in material["items"]])
                    value = fake(config, key, schema, instruction, material)
                    if schema is CaseErrorReview:
                        for revision in value.revisions:
                            revision.name = "Valid account can sign in"
                            revision.steps = ["Enter valid account and password"]
                            revision.expected = ["Home page is displayed"]
                    if schema is CaseBatch:
                        for index, case in enumerate(value.cases, 1):
                            case.name = f"Reject empty phone for account {index}"
                            case.steps = [f"Submit account {index} without phone"]
                            case.expected = ["Reject invalid login"]
                    return value
                with patch("app.functional_testing.runner.ask_json", side_effect=reviewed_translation), patch("app.functional_testing.runner.export_cases", side_effect=reviewed_document):
                    await asyncio.to_thread(execute_job, translated_id)
                translated = (await client.get(f"{root}/jobs/{translated_id}")).json()
                assert translated["status"] == "completed", translated
                assert all(not case_needs_chinese(case) for case in translated["result"]["cases"])
                assert [case["id"] for case in translated["result"]["cases"][:2]] == [case["id"] for case in CASES]
                boundary = review_events.index("CaseTranslation")
                assert {"CaseErrorReview","CaseBatch","CaseAuditBatch","CaseDedupeReview","CaseDocument"}.issubset(review_events[:boundary])
                assert all(event == "CaseTranslation" for event in review_events[boundary:])
                final_cases = translated["result"]["cases"]
                assert len(final_cases) == len(review_before_translation) == 4
                assert {case["origin"] for case in final_cases} == {"original","revised","supplement"}
                for before, after in zip(review_before_translation, final_cases):
                    assert after["name"] == "  3. 仅翻译正文 - R-0099  "
                    for field, value in before.items():
                        if field not in {"name","precondition","steps","expected"}:
                            assert after[field] == value
                        elif isinstance(value, list):
                            assert isinstance(after[field], list) and len(after[field]) == len(value)
                        else:
                            assert isinstance(after[field], type(value))
                with SyncSessionLocal() as db:
                    assert db.get(FunctionalTestJob, translated_id).input_cases == input_snapshot
                print("PASS review repairs, supplements, audits and deduplication precede optional translation; original snapshots and case structure stay unchanged")
                with patch("app.workers.functional_testing.functional_test_job.apply_async", side_effect=RuntimeError("broker offline")):
                    failed = await client.post(root + "/jobs", data={"kind": "generate", "description": "需求"}, files={"files": ("req.txt", b"requirement")})
                    assert failed.status_code == 503
                from kombu.exceptions import OperationalError
                attempts = {"count": 0}

                def reset_once(*_args, **_kwargs):
                    attempts["count"] += 1
                    if attempts["count"] == 1:
                        raise OperationalError("Connection reset by peer")

                with patch("app.workers.functional_testing.functional_test_job.apply_async", side_effect=reset_once):
                    recovered = await client.post(root + "/jobs", data={"kind": "generate", "description": "需求"}, files={"files": ("req.txt", b"requirement")})
                    assert recovered.status_code == 202, recovered.text
                    assert attempts["count"] == 2
                await client.post(f"{root}/jobs/{recovered.json()['id']}/cancel")
                closed = {"count": 0}

                def closed_once(*_args, **_kwargs):
                    closed["count"] += 1
                    if closed["count"] == 1:
                        raise RuntimeError("Acquire on closed pool")

                with patch("app.workers.functional_testing.functional_test_job.apply_async", side_effect=closed_once):
                    reopened = await client.post(root + "/jobs", data={"kind": "generate", "description": "需求"}, files={"files": ("req.txt", b"requirement")})
                    assert reopened.status_code == 202, reopened.text
                    assert closed["count"] == 2
                for deleted_id, deleted_kind in [(generation, "generate"), (review, "review")]:
                    assert (await client.delete(f"{root}/jobs/{deleted_id}")).status_code == 204
                    with SyncSessionLocal() as db:
                        assert db.get(FunctionalTestJob, deleted_id) is None
                    listing = (await client.get(f"{root}/jobs?kind={deleted_kind}&page_size=50")).json()
                    assert deleted_id not in [item["id"] for item in listing["items"]]
                    for method, path in [("GET", ""), ("GET", "/export"), ("POST", "/retry"), ("DELETE", "")]:
                        assert (await client.request(method, f"{root}/jobs/{deleted_id}{path}")).status_code == 404
            # A custom role can see generation while review and requirement review stay hidden/forbidden.
            with SyncSessionLocal() as db:
                db.get(PlatformRoleModuleVisibility, roles[0]).modules = normalize_modules(["/business-tests/generation"]); db.commit()
            assert (await client.get(root + "/jobs?kind=generate", headers=headers[2])).status_code == 200
            assert (await client.get(root + "/jobs?kind=review", headers=headers[2])).status_code == 403
            assert (await client.get(root + "/template", headers=headers[2])).status_code == 403
            assert (await client.get("/api/requirement-reviews", headers=headers[2])).status_code == 403
            tree = (await client.get("/api/settings/module-visibility")).json()["available_modules"]
            assert [child["label"] for child in next(node for node in tree if node["key"] == "/business-tests")["children"]] == [
                "需求评审", "用例生成", "用例评审",
            ]
            assert [node["label"] for node in tree if node["key"] in {
                "/business-tests/weak-network", "/business-tests/automation", "/design-comparison",
            }] == ["弱网测试", "UI对比测试", "UI自动化测试"]
            module_keys = [node["key"] for node in tree]
            assert module_keys[module_keys.index("/project-config") - 1] == "/business-tests/automation"
            assert normalize_modules(["/business-tests/automation"]) == ["/business-tests/automation"]
            assert (await client.put("/api/settings/module-visibility/user", json={"modules": ["/unknown"]})).status_code == 422
            assert (await client.put("/api/settings/module-visibility/user", json={"modules": ["/dashboard", "/dashboard"]})).status_code == 422
            assert (await client.put("/api/settings/module-visibility/user", headers=headers[2], json={"modules": []})).status_code == 403
        print("PASS multi-stage generation, full review merge, ID collisions, export, isolation, physical deletion, cancel/retry/stale and child visibility")
    finally:
        with SyncSessionLocal() as db:
            db.execute(delete(FunctionalTestJob).where(FunctionalTestJob.owner_key.in_(owners)))
            db.execute(delete(PlatformRoleModuleVisibility).where(PlatformRoleModuleVisibility.role.in_(roles)))
            db.execute(delete(PlatformUser).where(PlatformUser.id.in_([user[0] for user in users])))
            db.commit()


def incomplete_dimensions_do_not_fail():
    plan = Plan(summary="核对登录规则", rules=[RULE], scenarios=[{**FLOW, "name": "登录输入校验", "focus": ["手机号为空"], "methods": ["等价类划分法"], "source_ids": ["f1"], "rule_ids": ["login"], "needs_confirmation": False}], questions=[], dimension_checks=[DIMENSION_CHECKS[0], DIMENSION_CHECKS[0], DIMENSION_CHECKS[1]], method_checks=method_checks_for("等价类划分法"))
    result = {"rules": [], "workflows": [], "dimension_checks": []}
    register_plan(plan, [{"source_id": "f1", "file": "需求.txt", "location": "正文"}], result)
    assert [item["dimension"] for item in result["dimension_checks"]] == list(DIMENSIONS)
    assert result["dimension_checks"][0]["reason"] == "需求未明确，需确认"
    assert result["dimension_checks"][-1]["applicable"] is False and result["dimension_checks"][-1]["reason"] == "需求未涉及该维度"
    empty = Plan(summary="只有规则没有场景", rules=[RULE], scenarios=[], questions=[], dimension_checks=[], method_checks=method_checks_for())
    repaired = {"rules": [], "workflows": [], "dimension_checks": []}
    register_plan(empty, [{"source_id": "f1", "file": "需求.txt", "location": "正文"}], repaired)
    assert [item["name"] for item in repaired["workflows"]] == [RULE["name"]] and repaired["workflows"][0]["rule_ids"] == ["R-0001"]
    print("PASS incomplete dimension checklist is completed without failing the job")


if __name__ == "__main__":
    incomplete_dimensions_do_not_fail(); file_checks(); provider_checks(); asyncio.run(lifecycle_checks())
    print("All business-testing checks passed; fixtures cleaned")
