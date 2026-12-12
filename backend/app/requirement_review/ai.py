from __future__ import annotations

import json
import logging
import os
import re
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.business_prompts import requirement_prompt
from app.functional_testing.language import chinese_text
from app.services.platform_runtime_settings import get_model_config
from app.services.model_providers import inference_options


# Local 7B models can need >10 minutes to stream a full JSON review report.
# Keep this generous so slow local inference is not reported as a failure.
REVIEW_HTTP_TIMEOUT = max(60, int(os.getenv("REQUIREMENT_REVIEW_TIMEOUT_SECONDS", "900")))
logger = logging.getLogger(__name__)


class ReviewError(ValueError):
    pass


class ReviewLanguageError(ReviewError):
    pass


class Evidence(BaseModel):
    source_id: str = Field(max_length=80)
    quote: str = Field(min_length=1, max_length=500)


class Issue(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    severity: Literal["high", "medium", "low"]
    category: str = Field(min_length=1, max_length=80)
    needs_confirmation: bool = False
    evidence: list[Evidence] = Field(default_factory=list, max_length=5)
    problem: str = Field(min_length=1, max_length=2000)
    impact: str = Field(min_length=1, max_length=1200)
    suggestion: str = Field(min_length=1, max_length=2000)
    questions: list[str] = Field(default_factory=list, max_length=6)
    acceptance_examples: list[str] = Field(default_factory=list, max_length=6)


class ReviewReport(BaseModel):
    issues: list[Issue] = Field(max_length=40)
    open_questions: list[str] = Field(default_factory=list, max_length=15)


def model_configuration(*, requires_vision: bool = False):
    try:
        config, key = get_model_config(requires_vision=requires_vision)
    except RuntimeError:
        raise ReviewError("无法读取模型配置，请联系管理员检查基础设置") from None
    if not config or not str(config.get("base_url") or "").strip() or not str(config.get("model") or "").strip():
        if requires_vision:
            raise ReviewError("此任务需要识别图片，请先在基础设置中配置多模态模型")
        raise ReviewError("请先在基础设置中配置 AI 模型")
    return config, key


def normalize_report(content: str, segments: list[dict]) -> dict:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        report = ReviewReport.model_validate(json.loads(text)).model_dump()
    except (ValueError, ValidationError):
        raise ReviewError("AI 返回的评审内容格式不完整，请重新评审") from None
    if any(not chinese_text(issue[field]) for issue in report["issues"]
           for field in ("title", "problem", "impact", "suggestion", "acceptance_examples")):
        raise ReviewLanguageError("AI 未按要求返回完整简体中文评审内容，请重新评审")
    sources = {item["id"]: item for item in segments}
    report["open_questions"] = []
    seen, issues = set(), []
    for item in report["issues"]:
        item["questions"] = []
        if item["title"].strip() in seen:
            continue
        seen.add(item["title"].strip())
        evidence = []
        for citation in item["evidence"]:
            source = sources.get(citation["source_id"])
            quote = citation["quote"].strip()
            if quote and source and " ".join(quote.split()) in " ".join(source["text"].split()):
                evidence.append({**citation, "quote": quote, "filename": source["filename"], "location": source["location"]})
        item["evidence"] = evidence
        item["evidence_verified"] = bool(evidence)
        if not evidence:
            item["needs_confirmation"] = True
        item["id"] = f"issue-{len(issues) + 1}"
        issues.append(item)
    report["issues"] = sorted(issues, key=lambda item: {"high": 0, "medium": 1, "low": 2}[item["severity"]])
    report["counts"] = {level: sum(item["severity"] == level for item in issues) for level in ("high", "medium", "low")}
    report["confirmation_count"] = sum(item["needs_confirmation"] for item in issues)
    return report


def review_requirements(description: str, segments: list[dict], config: dict, key: str, images: list[dict] | None = None, *, _language_retry=True) -> dict:
    base = str(config["base_url"]).rstrip("/")
    endpoint = base if base.endswith("/chat/completions") else base + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    system_prompt = requirement_prompt()
    user_text = json.dumps({"需求描述": description, "资料片段": [{"source_id": item["id"], "文件": item["filename"], "位置": item["location"], "正文": item["text"]} for item in segments]}, ensure_ascii=False)
    user_content = user_text
    if images:
        system_prompt += "\n资料中还包含需求文档里的流程图、原型图或界面截图。请结合图片中的节点、连线、页面元素和标注理解需求；图片与文字冲突时以文字为准，并在问题中说明图片依据。"
        user_content = [{"type": "text", "text": "需求文字资料：\n" + user_text}]
        user_content.extend({"type": "image_url", "image_url": {"url": image["url"]}} for image in images)
    payload = {"model": config["model"], "messages": [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ], "response_format": {"type": "json_object"}, "max_tokens": min(8192, int(config.get("max_tokens", 8192))), "temperature": .2, "stream": False}
    if not _language_retry:
        payload["messages"][0]["content"] += "\n上次响应含英文描述，请重新用简体中文编写所有问题标题、问题、影响、修改建议及每条验收示例；原文引文保持真实。"
    # DeepSeek V4 defaults to high-effort thinking, which can exhaust the JSON
    # response budget or exceed the review timeout. Use its documented JSON mode
    # without thinking; leave other OpenAI-compatible providers' payloads alone.
    payload.update(inference_options(config))
    try:
        with httpx.Client(timeout=httpx.Timeout(REVIEW_HTTP_TIMEOUT, connect=10), follow_redirects=False) as client:
            response = client.post(endpoint, headers=headers, json=payload)
            # LM Studio accepts json_schema rather than the older json_object
            # format. Retry only an explicit format rejection, before inference.
            if response.status_code == 400 and "response_format" in response.text and "json_schema" in response.text:
                payload["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": "requirement_review", "strict": True, "schema": ReviewReport.model_json_schema(),
                }}
                response = client.post(endpoint, headers=headers, json=payload)
        if response.status_code in {401, 403}:
            raise ReviewError("AI 模型认证失败，请联系管理员检查模型密钥")
        if response.status_code == 429:
            raise ReviewError("AI 模型请求过于频繁或额度不足，请稍后重新评审")
        if response.status_code >= 400:
            logger.warning("AI model HTTP %s: %s", response.status_code, response.text[:500])
            raise ReviewError(f"AI 模型服务返回错误（HTTP {response.status_code}），请检查模型配置或稍后重试")
        data = response.json()
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ReviewError("AI 评审结果超过输出限制，请拆分资料后重新评审")
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ReviewError("AI 未返回有效评审内容，请重新评审")
        try:
            return normalize_report(content, segments)
        except ReviewLanguageError:
            if not _language_retry:
                raise
            return review_requirements(description, segments, config, key, images, _language_retry=False)
    except ReviewError:
        raise
    except httpx.TimeoutException:
        raise ReviewError("AI 评审超时，请稍后重新评审或精简资料") from None
    except httpx.HTTPError:
        raise ReviewError("无法连接 AI 模型服务，请联系管理员检查模型地址") from None
    except (KeyError, IndexError, TypeError, ValueError):
        raise ReviewError("AI 模型返回内容无法解析，请检查模型配置后重试") from None
