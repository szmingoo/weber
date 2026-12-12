"""Verify document extraction, grounded AI reports, owner isolation and job lifecycle.

Uses temporary database fixtures and a mocked AI/queue; never calls the live model.
"""
import asyncio
import copy
import io
import json
import secrets
import sys
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
from openpyxl import Workbook
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
from sqlalchemy import delete

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import SyncSessionLocal
from app.main import app
from app.models import PlatformUser, RequirementReview
from app.requirement_review.ai import ReviewError, normalize_report, review_requirements
from app.requirement_review.documents import DocumentError, extract_document
from app.requirement_review.runner import execute_review
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import BUSINESS_AI_QUEUE

TEXT = "用户可以提交申请。\n同一申请只能提交一次。\n网络异常时用户可以重试。"
CONFIG = ({"base_url": "https://model.invalid/v1", "model": "qa-model"}, "qa-only-secret")
SOURCES = [{"id": "f1-s1", "file_id": "f1", "filename": "qa.txt", "location": "第 1–3 行", "text": TEXT}]
ISSUE = {"title": "重复提交的判定条件缺失", "severity": "medium", "category": "规则歧义", "needs_confirmation": False,
         "evidence": [{"source_id": "f1-s1", "quote": "同一申请只能提交一次。"}], "problem": "重试是否算重复提交没有明确", "impact": "可能导致处理不一致", "suggestion": "补充申请唯一标识及重试规则", "questions": ["以什么标识去重？"], "acceptance_examples": ["同一个标识重试返回原处理结果"]}
REPORT = {"issues": [ISSUE], "open_questions": []}


def rejected(name, content, expected):
    try:
        extract_document(name, content, "f1")
    except DocumentError as exc:
        assert expected in str(exc), str(exc)
    else:
        raise AssertionError(f"Accepted invalid document: {name}")


def parser_checks():
    for name, data in [("qa.txt", TEXT.encode()), ("qa.md", TEXT.encode("utf-8-sig")), ("qa.csv", TEXT.encode("gb18030"))]:
        metadata, segments = extract_document(name, data, "f1")
        assert metadata["characters"] > 0 and TEXT in segments[0]["text"]
        assert segments[0]["location"] == "第 1–3 行"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>用户可提交申请</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>重试规则</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>')
        archive.writestr("word/media/qa.png", b"not-an-executed-image")
    metadata, segments = extract_document("../qa.docx", buffer.getvalue(), "f2")
    assert metadata["name"] == "qa.docx" and metadata["warnings"] and "重试规则" in segments[0]["text"]
    workbook = Workbook(); sheet = workbook.active; sheet.title = "规则"
    sheet.append(["功能", "约束"]); sheet.append(["申请", "只能提交一次"])
    buffer = io.BytesIO(); workbook.save(buffer); workbook.close()
    _, segments = extract_document("qa.xlsx", buffer.getvalue(), "f3")
    assert "工作表 规则" in segments[0]["location"] and "B=只能提交一次" in segments[0]["text"]
    writer = PdfWriter(); page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject(); stream.set_data(b"BT /F1 12 Tf 20 260 Td (Users may submit a request.) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = io.BytesIO(); writer.write(buffer)
    _, segments = extract_document("qa.pdf", buffer.getvalue(), "f4")
    assert "Users may submit" in segments[0]["text"] and segments[0]["location"] == "第 1 页"
    blank = PdfWriter(); blank.add_blank_page(width=100, height=100); buffer = io.BytesIO(); blank.write(buffer)
    metadata, segments = extract_document("scan.pdf", buffer.getvalue(), "scan")
    assert not segments and metadata["characters"] == 0 and metadata["warnings"]
    blank.encrypt("qa"); buffer = io.BytesIO(); blank.write(buffer)
    rejected("encrypted.pdf", buffer.getvalue(), "加密")
    rejected("qa.exe", b"anything", "不支持")
    rejected("empty.txt", b"", "文件为空")
    rejected("oversize.txt", b"a" * (10 * 1024 * 1024 + 1), "10 MB")
    rejected("long.txt", ("长" * 60001).encode(), "6 万字")
    rejected("broken.docx", b"not-a-zip", "解析失败")
    rejected("binary.txt", b"a\x00b", "不是可读取")
    print("PASS document formats, source locations, unsupported/empty/encrypted/oversize documents")


def ai_checks():
    report = normalize_report("```json\n" + json.dumps(REPORT) + "\n```", SOURCES)
    assert report["counts"] == {"high": 0, "medium": 1, "low": 0} and report["issues"][0]["evidence_verified"]
    assert "summary" not in report and "strengths" not in report
    legacy = normalize_report(json.dumps({**REPORT, "summary": "旧摘要", "strengths": ["旧明确内容"]}), SOURCES)
    assert "summary" not in legacy and "strengths" not in legacy
    for invalid in ("{}", '{"summary":"旧摘要"}'):
        try:
            normalize_report(invalid, SOURCES)
        except ReviewError:
            pass
        else:
            raise AssertionError("Accepted missing issues")
    forged = copy.deepcopy(REPORT)
    for quote in ["原文没有这段话", "   "]:
        forged["issues"][0]["evidence"][0]["quote"] = quote
        issue = normalize_report(json.dumps(forged), SOURCES)["issues"][0]
        assert issue["needs_confirmation"] and not issue["evidence"]
    forged["issues"][0]["evidence"][0] = {"source_id": "not-found", "quote": "同一申请只能提交一次。"}
    assert normalize_report(json.dumps(forged), SOURCES)["confirmation_count"] == 1
    other = copy.deepcopy(REPORT); other["issues"][0]["category"] = "数据口径"
    assert normalize_report(json.dumps(other), SOURCES)["issues"][0]["category"] == "数据口径"
    try:
        normalize_report("invalid-json", SOURCES)
        raise AssertionError("Accepted invalid AI content")
    except ReviewError:
        pass
    original_client = httpx.Client
    english = copy.deepcopy(REPORT)
    english["issues"][0]["acceptance_examples"] = ["相同编号重试返回原结果", "Submit twice and check the result"]
    language_calls = []
    def language_response(request):
        language_calls.append(json.loads(request.content))
        result = english if len(language_calls) == 1 else REPORT
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}]})
    with patch("app.requirement_review.ai.httpx.Client", side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(language_response), **kwargs)):
        assert review_requirements(TEXT, SOURCES, *CONFIG)["issues"][0]["acceptance_examples"] == REPORT["issues"][0]["acceptance_examples"]
    assert len(language_calls) == 2 and "上次响应含英文描述" in language_calls[1]["messages"][0]["content"]
    language_calls.clear()
    def still_english(request):
        language_calls.append(request)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(english)}}]})
    with patch("app.requirement_review.ai.httpx.Client", side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(still_english), **kwargs)):
        try:
            review_requirements(TEXT, SOURCES, *CONFIG)
        except ReviewError as exc:
            assert "简体中文" in str(exc)
        else:
            raise AssertionError("Accepted English review content")
    assert len(language_calls) == 2
    def mocked_response(request):
        payload = json.loads(request.content)
        assert payload["response_format"]["type"] == "json_object"
        if payload["model"].startswith("deepseek-v4"):
            assert payload["thinking"] == {"type": "disabled"}
        else:
            assert "thinking" not in payload
        assert request.headers["authorization"] == "Bearer qa-only-secret"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(REPORT)}}]})
    with patch("app.requirement_review.ai.httpx.Client", side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(mocked_response), **kwargs)):
        assert review_requirements(TEXT, SOURCES, *CONFIG)["issues"][0]["evidence_verified"]
        assert review_requirements(TEXT, SOURCES, {**CONFIG[0], "model": "deepseek-v4-flash"}, CONFIG[1])["issues"][0]["evidence_verified"]
    formats = []
    def schema_response(request):
        payload = json.loads(request.content)
        formats.append(payload["response_format"]["type"])
        if len(formats) == 1:
            return httpx.Response(400, json={"error": "'response_format.type' must be 'json_schema' or 'text'"})
        contract = payload["response_format"]["json_schema"]
        assert contract["strict"] is True and set(contract["schema"]["properties"]) == {"issues", "open_questions"}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(REPORT)}}]})
    with patch("app.requirement_review.ai.httpx.Client", side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(schema_response), **kwargs)):
        assert review_requirements(TEXT, SOURCES, *CONFIG)["issues"][0]["evidence_verified"]
    assert formats == ["json_object", "json_schema"]
    errors = []
    def unrelated_error(request):
        errors.append(request)
        return httpx.Response(400, json={"error": "Context limit exceeded"})
    with patch("app.requirement_review.ai.httpx.Client", side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(unrelated_error), **kwargs)):
        try:
            review_requirements(TEXT, SOURCES, *CONFIG)
            raise AssertionError("Accepted an unrelated model failure")
        except ReviewError:
            pass
    assert len(errors) == 1
    for code, expected in [(401, "认证失败"), (429, "额度不足"), (500, "HTTP 500")]:
        with patch("app.requirement_review.ai.httpx.Client", side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(lambda request: httpx.Response(code)), **kwargs)):
            try:
                review_requirements(TEXT, SOURCES, *CONFIG)
                raise AssertionError("Accepted model service failure")
            except ReviewError as exc:
                assert expected in str(exc) and CONFIG[1] not in str(exc)
    print("PASS AI JSON contract, real-quote validation, uncertainty, safe provider errors")


async def api_checks():
    users, owners = [], []
    suffix = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz') for _ in range(10))
    try:
        with SyncSessionLocal() as db:
            for index, role in enumerate(["admin", "admin", "qa_hidden"]):
                account = PlatformUser(username=f"ReviewQa{chr(65 + index)}{suffix}", phone="139" + f"{secrets.randbelow(100_000_000):08d}", password_hash="unused-qa", role=role, created_at=shanghai_now())
                db.add(account); db.flush(); users.append((account.id, account.username)); owners.append(f"user:{account.id}")
            db.commit()
        headers = [{"Cookie": f"{settings.auth_cookie_name}={issue_session(name)}"} for _id, name in users]
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://local", headers=headers[0]) as client:
            capabilities = await client.get("/api/requirement-reviews/capabilities")
            assert capabilities.status_code == 200 and "api_key" not in capabilities.text
            assert (await client.get("/api/requirement-reviews", headers=headers[2])).status_code == 403
            async with httpx.AsyncClient(transport=transport, base_url="http://local") as anonymous:
                assert (await anonymous.get("/api/requirement-reviews")).status_code == 401
            with patch("app.routers.requirement_reviews.model_configuration", return_value=CONFIG) as select_model, patch("app.workers.requirement_reviews.review_requirements_job.apply_async") as dispatch:
                for description, files in [("需求", [("files", ("qa.exe", b"invalid"))]), ("需求", [("files", ("qa.txt", b""))]), ("需求", [("files", (f"{i}.txt", TEXT.encode())) for i in range(2)])]:
                    response = await client.post("/api/requirement-reviews", data={"description": description}, files=files)
                    assert response.status_code == 422, response.text
                assert not dispatch.called
                image = io.BytesIO()
                Image.new("RGB", (2, 2), "blue").save(image, "PNG")
                document = io.BytesIO()
                with zipfile.ZipFile(document, "w") as archive:
                    archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>提交申请流程</w:t></w:r></w:p></w:body></w:document>')
                    archive.writestr("word/media/flow.png", image.getvalue())
                select_model.side_effect = ReviewError("请配置多模态模型")
                image_job = await client.post(
                    "/api/requirement-reviews", data={"description": "包含图片的需求"},
                    files=[("files", ("qa.docx", document.getvalue()))],
                )
                assert image_job.status_code == 503 and "多模态模型" in image_job.json()["detail"]
                select_model.assert_called_once_with(requires_vision=True)
                select_model.side_effect = None
                assert (await client.post("/api/requirement-reviews", data={"title": "缺少需求文件"})).status_code == 422
                assert (await client.post("/api/requirement-reviews", data={"description": "字" * 201}, files=[("files", ("qa.txt", TEXT.encode()))])).status_code == 422
                assert (await client.post("/api/requirement-reviews", data={"description": "需求", "title": "名" * 21}, files=[("files", ("qa.txt", TEXT.encode()))])).status_code == 422
                for data in [{}, {"description": ""}, {"description": "   "}]:
                    response = await client.post("/api/requirement-reviews", data={"title": "缺少需求描述", **data}, files=[("files", ("qa.txt", TEXT.encode()))])
                    assert response.status_code == 422, response.text
                assert not dispatch.called
                async def create():
                    response = await client.post("/api/requirement-reviews", data={"description": "验证提交规则", "title": "需求评审自定义名称"}, files=[("files", ("qa.txt", TEXT.encode()))])
                    assert response.status_code == 202, response.text
                    assert response.json()["title"] == "需求评审自定义名称"
                    return response.json()["id"]
                first = await create()
                select_model.assert_called_with(requires_vision=False)
                assert dispatch.call_args.kwargs["queue"] == BUSINESS_AI_QUEUE
                parallel = await client.post("/api/requirement-reviews", data={"description": "并行评审"}, files=[("files", ("qa.txt", TEXT.encode()))])
                assert parallel.status_code == 202
                assert (await client.delete(f"/api/requirement-reviews/{parallel.json()['id']}")).status_code == 409
                await client.post(f"/api/requirement-reviews/{parallel.json()['id']}/cancel")
                await client.delete(f"/api/requirement-reviews/{parallel.json()['id']}")
                assert (await client.delete(f"/api/requirement-reviews/{first}")).status_code == 409
                assert (await client.post(f"/api/requirement-reviews/{first}/retry")).status_code == 409
                for method, url in [("GET", f"/{first}"), ("GET", f"/{first}/sources"), ("POST", f"/{first}/cancel"), ("POST", f"/{first}/retry"), ("DELETE", f"/{first}")]:
                    assert (await client.request(method, "/api/requirement-reviews" + url, headers=headers[1])).status_code == 404
                assert (await client.get("/api/requirement-reviews", headers=headers[1])).json()["total"] == 0
                assert (await client.post(f"/api/requirement-reviews/{first}/cancel")).json()["status"] == "cancelled"
                with patch("app.requirement_review.runner.review_requirements") as never:
                    await asyncio.to_thread(execute_review, first)
                    never.assert_not_called()
                second_response = await client.post(f"/api/requirement-reviews/{first}/retry")
                assert second_response.status_code == 202
                assert second_response.json()["title"] == "需求评审自定义名称"
                second = second_response.json()["id"]
                report = normalize_report(json.dumps(REPORT), SOURCES)
                with patch("app.requirement_review.runner.model_configuration", return_value=CONFIG), patch("app.requirement_review.runner.review_requirements", return_value=report) as model:
                    await asyncio.to_thread(execute_review, second)
                    await asyncio.to_thread(execute_review, second)
                    assert model.call_count == 1
                detail = await client.get(f"/api/requirement-reviews/{second}")
                assert detail.headers["cache-control"] == "no-store" and detail.json()["status"] == "completed"
                assert detail.json()["result"]["issues"][0]["evidence_verified"]
                assert (await client.get(f"/api/requirement-reviews/{second}/sources")).json()["items"][0]["id"] == "description"
                third = await create()
                def cancel_inflight(*args):
                    with SyncSessionLocal() as db:
                        db.get(RequirementReview, third).cancel_requested = True; db.commit()
                    return report
                with patch("app.requirement_review.runner.model_configuration", return_value=CONFIG), patch("app.requirement_review.runner.review_requirements", side_effect=cancel_inflight):
                    await asyncio.to_thread(execute_review, third)
                assert (await client.get(f"/api/requirement-reviews/{third}")).json()["status"] == "cancelled"
                fourth = await create()
                with patch("app.requirement_review.runner.model_configuration", return_value=CONFIG), patch("app.requirement_review.runner.review_requirements", side_effect=ReviewError("模型临时不可用")):
                    await asyncio.to_thread(execute_review, fourth)
                assert (await client.get(f"/api/requirement-reviews/{fourth}")).json()["error"] == "模型临时不可用"
                stale = await create()
                with SyncSessionLocal() as db:
                    db.get(RequirementReview, stale).created_at = shanghai_now() - timedelta(hours=1); db.commit()
                assert (await client.get(f"/api/requirement-reviews/{stale}")).json()["status"] == "failed"
                dispatch.side_effect = RuntimeError("broker unavailable")
                response = await client.post("/api/requirement-reviews", data={"description": "派发失败"}, files=[("files", ("qa.txt", TEXT.encode()))])
                assert response.status_code == 503
                rows = (await client.get("/api/requirement-reviews")).json()
                assert rows["items"][0]["status"] == "failed" and rows["total"] == 6
                assert (await client.delete(f"/api/requirement-reviews/{second}")).status_code == 204
                assert (await client.get(f"/api/requirement-reviews/{second}")).status_code == 404
                assert (await client.get(f"/api/requirement-reviews/{second}/sources")).status_code == 404
                with SyncSessionLocal() as db:
                    assert db.get(RequirementReview, second) is None
        print("PASS owner isolation, permission checks, upload validation, queue errors, cancellation, retry, duplicate delivery, stale recovery, deletion")
    finally:
        with SyncSessionLocal() as db:
            if owners:
                db.execute(delete(RequirementReview).where(RequirementReview.owner_key.in_(owners)))
            if users:
                db.execute(delete(PlatformUser).where(PlatformUser.id.in_([item[0] for item in users])))
            db.commit()


if __name__ == "__main__":
    parser_checks(); ai_checks(); asyncio.run(api_checks())
    print("All requirement-review checks passed; fixtures cleaned")
