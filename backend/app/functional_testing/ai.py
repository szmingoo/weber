from __future__ import annotations

import json
import logging
import os
from typing import Annotated, Literal, TypeVar

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.business_prompts import prompt_section
from app.requirement_review.ai import ReviewError
from app.functional_testing.files import clean_step_lines
from app.functional_testing.language import align_pairs, contains_english_sentence
from app.functional_testing.names import validate_business_case_name
from app.services.model_providers import inference_options, uses_json_object

Method = Literal["等价类划分法", "边界值分析法", "场景法", "判定表法", "状态迁移图法", "正交试验法", "因果图法", "错误推测法", "精度专项"]
RuleId = Annotated[str, Field(min_length=1, max_length=40)]
BusinessCaseName = Annotated[str, AfterValidator(validate_business_case_name)]
METHODS = list(Method.__args__)
T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger(__name__)

# A local 7B model needs several minutes for the structured planning/case JSON.
FUNCTIONAL_TESTING_TIMEOUT = max(60, int(os.getenv("FUNCTIONAL_TESTING_TIMEOUT_SECONDS", "900")))


class Structured(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Scenario(Structured):
    name: str = Field(min_length=1, max_length=200, description="简体中文业务链路名称，用本次资料中的对象和可观察结果命名；禁止英文标题")
    focus: list[str] = Field(min_length=1, max_length=12)
    methods: list[Method] = Field(min_length=1, max_length=9)
    source_ids: list[str] = Field(max_length=30)
    needs_confirmation: bool
    rule_ids: list[RuleId] = Field(min_length=1, max_length=16)
    flow_type: Literal["主流程", "分支流程", "异常流程", "逆向流程", "规则校验"]
    flow: list[str] = Field(min_length=1, max_length=12)


class BusinessRule(Structured):
    id: RuleId
    name: str = Field(min_length=1, max_length=200)
    source_ids: list[str] = Field(min_length=1, max_length=20)
    trigger: str = Field(min_length=1, max_length=500)
    threshold: str = Field(min_length=1, max_length=300)
    expected: str = Field(min_length=1, max_length=700)
    needs_confirmation: bool


class DimensionCheck(Structured):
    dimension: Literal["角色权限", "数据一致性", "时序时效", "并发幂等", "异常补偿", "批量规模", "上下游联动", "可审计性"]
    applicable: bool
    checks: list[str] = Field(max_length=8)
    reason: str = Field(min_length=1, max_length=500)


class MethodCheck(Structured):
    method: Method
    applicable: bool
    reason: str = Field(min_length=1, max_length=500, description="需求里有哪条规则所以适用，或写明需求未涉及")


class Plan(Structured):
    summary: str = Field(min_length=1, max_length=1800)
    # Emit rules before scenarios so constrained local models can reference known IDs.
    rules: list[BusinessRule] = Field(min_length=1, max_length=16)
    dimension_checks: list[DimensionCheck] = Field(default_factory=list, max_length=16)
    method_checks: list[MethodCheck] = Field(min_length=9, max_length=9)
    scenarios: list[Scenario] = Field(max_length=10)
    questions: list[str] = Field(max_length=15)


class CaseDesign(Structured):
    priority: Literal["P0", "P1", "P2", "P3"]
    test_data: list[str] = Field(max_length=16, description="具体测试数据列表；没有补充数据时返回 []，不要返回空字符串占位")
    defect_source_ids: list[str] = Field(max_length=16, description="仅填写 kind=historical_defect 资料的 source_id，如 d1-1；不得填写 BUG-42 等缺陷编号，不引用时填空列表")

    @field_validator("test_data", mode="before")
    @classmethod
    def remove_empty_data_placeholders(cls, value):
        # Optional metadata may be omitted. Never discard blank steps or results.
        if isinstance(value, list):
            return [item for item in value if not isinstance(item, str) or item.strip()]
        return value


class DraftCase(CaseDesign):
    name: BusinessCaseName = Field(min_length=1, max_length=300, description="简体中文用例名称，只写业务条件、动作和期望，不加修订等处理标记")
    precondition: str = Field(default="无", max_length=500, description="前置条件，单独填写，不要写入操作步骤。不是登录、注册、鉴权，也不是角色权限时写已登录成功。这两类功能不写已登录成功；没有其他准备状态时写无")
    steps: list[str] = Field(min_length=1, max_length=20, description="简体中文操作步骤。不要把前置条件写进步骤。需求没写登录、注册、鉴权时，不要在步骤里写账号、密码或登录态。需求没写角色权限时，不要写权限步骤。不要写序号")
    expected: list[str] = Field(min_length=1, max_length=20, description="简体中文预期结果，与操作步骤等长并逐条对应。只写需求文档里已经写明的可观察结果。不要写序号")
    method: Method
    needs_confirmation: bool

    @field_validator("precondition", mode="before")
    @classmethod
    def blank_precondition(cls, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return "无"
        return value

    @field_validator("steps", "expected")
    @classmethod
    def strip_line_numbers(cls, value):
        return clean_step_lines(value)


class CaseBatch(Structured):
    cases: list[DraftCase] = Field(min_length=1, max_length=24)


class AuditedCase(DraftCase):
    case_id: str = Field(min_length=1, max_length=128)


class CaseAuditBatch(Structured):
    cases: list[AuditedCase] = Field(min_length=1, max_length=4)
    questions: list[str] = Field(max_length=12)


class CaseTrace(CaseDesign):
    case_id: str = Field(min_length=1, max_length=128)


class CaseTraceBatch(Structured):
    cases: list[CaseTrace] = Field(min_length=1, max_length=8)


class Revision(Structured):
    case_id: str = Field(min_length=1, max_length=128)
    name: BusinessCaseName = Field(min_length=1, max_length=300, description="修正后的业务用例名称，不添加修订、已修订等处理标记，不写修订用例等泛称")
    steps: list[str] = Field(min_length=1, max_length=20)
    expected: list[str] = Field(min_length=1, max_length=20)
    reason: str = Field(min_length=1, max_length=1500)
    needs_confirmation: bool

    @field_validator("steps", "expected")
    @classmethod
    def strip_line_numbers(cls, value):
        return clean_step_lines(value)


class Finding(Structured):
    case_id: str = Field(min_length=1, max_length=128)
    problem: str = Field(min_length=1, max_length=1500)
    suggestion: str = Field(min_length=1, max_length=1500)


class CaseMerge(Structured):
    keep_id: str = Field(min_length=1, max_length=128, description="保留的用例编号，必须是本批 case_id")
    drop_id: str = Field(min_length=1, max_length=128, description="去掉的重复用例编号，必须是本批另一个 case_id")
    reason: str = Field(min_length=1, max_length=500, description="为什么这两条判定点相同")


class CaseDelete(Structured):
    case_id: str = Field(min_length=1, max_length=128, description="从全量结果去掉的本批用例编号")
    reason: str = Field(min_length=1, max_length=500, description="为什么这条用例没有可保留的独立测试点")


class SplitCase(Structured):
    name: BusinessCaseName = Field(min_length=1, max_length=300)
    steps: list[str] = Field(min_length=1, max_length=20)
    expected: list[str] = Field(min_length=1, max_length=20)

    @field_validator("steps", "expected")
    @classmethod
    def strip_line_numbers(cls, value):
        return clean_step_lines(value)


class CaseSplit(Structured):
    case_id: str = Field(min_length=1, max_length=128, description="要拆开的本批原用例编号")
    name: BusinessCaseName = Field(min_length=1, max_length=300, description="原用例改写后的业务名称，只保留一个无效条件，不添加修订标记")
    steps: list[str] = Field(min_length=1, max_length=20)
    expected: list[str] = Field(min_length=1, max_length=20)
    extras: list[SplitCase] = Field(min_length=1, max_length=6, description="其余无效条件，每条一个新用例")
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("steps", "expected")
    @classmethod
    def strip_line_numbers(cls, value):
        return clean_step_lines(value)


class CaseReview(Structured):
    coverage: str = Field(min_length=1, max_length=2000)
    findings: list[Finding] = Field(max_length=30)
    revisions: list[Revision] = Field(max_length=12)
    merges: list[CaseMerge] = Field(default_factory=list, max_length=8)
    deletes: list[CaseDelete] = Field(default_factory=list, max_length=8)
    splits: list[CaseSplit] = Field(default_factory=list, max_length=8)
    questions: list[str] = Field(max_length=12)


class CaseErrorReview(Structured):
    coverage: str = Field(min_length=1, max_length=2000)
    findings: list[Finding] = Field(max_length=30)
    revisions: list[Revision] = Field(max_length=12)
    deletes: list[CaseDelete] = Field(default_factory=list, max_length=8)
    splits: list[CaseSplit] = Field(default_factory=list, max_length=8)
    questions: list[str] = Field(max_length=12)


class CaseDedupeReview(Structured):
    merges: list[CaseMerge] = Field(default_factory=list, max_length=8)
    revisions: list[Revision] = Field(default_factory=list, max_length=8, description="只补本次合并所保留用例缺少的输入或校验点")
    deletes: list[CaseDelete] = Field(default_factory=list, max_length=8, description="只能删除本次合并去掉的那条用例")


class Coverage(Structured):
    coverage: str = Field(min_length=1, max_length=3000)


class TranslatedText(Structured):
    model_config = ConfigDict(str_strip_whitespace=False)
    key: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=12000, description="仅将英文句子译为简体中文，保留中文、格式和字面数据")


class CaseTranslation(Structured):
    items: list[TranslatedText] = Field(min_length=1, max_length=50)


def schema_example(schema, root=None):
    root = root or schema.model_json_schema()
    def example(node):
        if "$ref" in node:
            return example(root["$defs"][node["$ref"].split("/")[-1]])
        if "enum" in node:
            return node["enum"][0]
        if "anyOf" in node:
            return example(next(item for item in node["anyOf"] if item.get("type") != "null"))
        if node.get("type") == "object":
            return {key: example(value) for key, value in node.get("properties", {}).items()}
        if node.get("type") == "array":
            if node.get("maxItems") == 0:
                return []
            return [example(node["items"])]
        if node.get("type") == "boolean":
            return False
        if node.get("type") in {"integer", "number"}:
            return node.get("minimum", 1)
        return "示例文字"
    return example(root)


BASE_PROMPT = prompt_section("common", "base")


def _unpaired(result):
    if isinstance(result, (CaseBatch, CaseAuditBatch)):
        rows = list(result.cases)
    elif isinstance(result, (CaseReview, CaseErrorReview, CaseDedupeReview)):
        splits = getattr(result, "splits", [])
        rows = [*result.revisions, *splits, *[part for item in splits for part in item.extras]]
    else:
        rows = []
    return [row for row in rows if len(row.steps) != len(row.expected)]


def _repair_pairs(result):
    rows = []
    for name in ("cases", "revisions"):
        rows.extend(getattr(result, name, []) or [])
    for item in getattr(result, "splits", []) or []:
        rows.append(item)
        rows.extend(item.extras)
    for row in rows:
        if hasattr(row, "steps") and hasattr(row, "expected"):
            row.steps, row.expected = align_pairs(row.steps, row.expected)


def _retry_material(schema, material, previous):
    """Keep ID and method constraints when asking the model to correct a previous result."""
    payload = {"上次结果": previous}
    if schema not in (CaseBatch, CaseTraceBatch, CaseAuditBatch):
        return payload
    payload["rules"] = [{"id": rule["id"]} for rule in material.get("rules", []) if isinstance(rule, dict) and rule.get("id")]
    payload["sources"] = [{"source_id": source["source_id"], "kind": "historical_defect"}
        for source in material.get("sources", [])
        if isinstance(source, dict) and source.get("kind") == "historical_defect" and source.get("source_id")]
    payload["historical_defects"] = [{"id": source["id"]} for source in material.get("historical_defects", []) if isinstance(source, dict) and source.get("id")]
    if material.get("methods"):
        payload["methods"] = material["methods"]
    if schema is CaseAuditBatch:
        payload["cases"] = [{"id": case["id"], "method": case.get("method") or "场景法"}
            for case in material.get("cases", []) if isinstance(case, dict) and case.get("id")]
    return payload


class OutputError(ValueError):
    def __init__(self, path, error_type):
        super().__init__(error_type)
        self.path = path
        self.error_type = error_type


def ask_json(config: dict, key: str, schema: type[T], instruction: str, material: dict, images: list[dict] | None = None, *, _plan_retry=True, _pair_retry=True, _format_retry=True) -> T:
    base = str(config["base_url"]).rstrip("/")
    endpoint = base if base.endswith("/chat/completions") else base + "/chat/completions"
    system = BASE_PROMPT + "\n" + instruction
    system += "\n" + prompt_section("common", "case_scope_policy")
    system += "\n" + prompt_section("common", "output_policy")
    if schema is CaseTranslation:
        system = prompt_section("common", "case_translation")
    if not _format_retry and "response_repair" in material:
        system += "\n" + prompt_section("common", "response_repair")
    output_schema = schema.model_json_schema()
    if schema is Plan and not _plan_retry:
        rule_ids = [rule["id"] for rule in material["previous_plan"]["rules"]]
        output_schema["$defs"]["Scenario"]["properties"]["rule_ids"]["items"]["enum"] = rule_ids
        output_schema["$defs"]["BusinessRule"]["properties"]["id"]["enum"] = rule_ids
    if schema in (CaseBatch, CaseTraceBatch, CaseAuditBatch):
        definition = output_schema["$defs"][{CaseBatch: "DraftCase", CaseTraceBatch: "CaseTrace", CaseAuditBatch: "AuditedCase"}[schema]]["properties"]
        defect_ids = list(dict.fromkeys([source["source_id"] for source in material.get("sources", []) if source.get("kind") == "historical_defect"] + [source["id"] for source in material.get("historical_defects", [])]))
        if defect_ids:
            definition["defect_source_ids"]["items"]["enum"] = defect_ids
        else:
            definition["defect_source_ids"]["maxItems"] = 0
        audit_cases = [case for case in material.get("cases", []) if isinstance(case, dict) and case.get("id")]
        if schema is CaseAuditBatch and audit_cases:
            definition["case_id"]["enum"] = [case["id"] for case in audit_cases]
            output_schema["properties"]["cases"]["minItems"] = len(audit_cases)
            output_schema["properties"]["cases"]["maxItems"] = len(audit_cases)
        if schema is CaseBatch:
            allowed_methods = material.get("methods")
        elif schema is CaseAuditBatch:
            allowed_methods = [case.get("method") or "场景法" for case in audit_cases]
        else:
            allowed_methods = []
        if allowed_methods:
            definition["method"]["enum"] = list(dict.fromkeys(allowed_methods))
    if schema is CaseTranslation:
        keys = [item["key"] for item in material["items"]]
        output_schema["$defs"]["TranslatedText"]["properties"]["key"]["enum"] = keys
        output_schema["properties"]["items"].update(minItems=len(keys), maxItems=len(keys))
    if schema in (CaseReview, CaseErrorReview, CaseDedupeReview):
        case_ids = [case["id"] for case in material.get("cases", []) if isinstance(case, dict) and case.get("id")]
        case_ids.extend(case_id for case_id in material.get("case_ids", []) if case_id not in case_ids)
        if case_ids:
            definitions = output_schema["$defs"]
            for definition in ("Finding", "Revision", "CaseDelete", "CaseSplit"):
                if definition in definitions and "case_id" in definitions[definition]["properties"]:
                    definitions[definition]["properties"]["case_id"]["enum"] = case_ids
            if "CaseMerge" in definitions:
                definitions["CaseMerge"]["properties"]["keep_id"]["enum"] = case_ids
                definitions["CaseMerge"]["properties"]["drop_id"]["enum"] = case_ids
    user_content = json.dumps(material, ensure_ascii=False)
    if images:
        system += "\n资料中还包含需求文档里的流程图、原型图或界面截图。请结合图片中的节点、连线、页面元素和标注理解业务规则与可观察结果；图片与文字冲突时以文字为准，并在提问中说明图片依据。"
        user_content = [{"type": "text", "text": "文字资料：\n" + user_content}]
        user_content.extend({"type": "image_url", "image_url": {"url": image["url"]}} for image in images)
    payload = {"model": config["model"], "messages": [
        {"role": "system", "content": system},
        {"role": "user", "content": user_content},
    ], "response_format": {"type": "json_schema", "json_schema": {
        "name": schema.__name__, "strict": True, "schema": output_schema,
    }}, "max_tokens": min(8192, int(config.get("max_tokens", 8192))), "temperature": .2, "stream": False}
    if uses_json_object(config):
        payload["response_format"] = {"type": "json_object"}
        payload["messages"][0]["content"] += "\nJSON Schema：" + json.dumps(output_schema, ensure_ascii=False)
        payload["messages"][0]["content"] += "\nJSON 结构示例（示例文字不是业务数据）：" + json.dumps(schema_example(schema, output_schema), ensure_ascii=False)
    payload.update(inference_options(config))
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        with httpx.Client(timeout=httpx.Timeout(FUNCTIONAL_TESTING_TIMEOUT, connect=10), follow_redirects=False) as client:
            response = client.post(endpoint, headers=headers, json=payload)
            # Older compatible gateways can explicitly request json_object instead.
            if response.status_code == 400 and payload["response_format"]["type"] == "json_schema" and "response_format" in response.text and "json_object" in response.text:
                payload["response_format"] = {"type": "json_object"}
                payload["messages"][0]["content"] += "\nJSON Schema：" + json.dumps(output_schema, ensure_ascii=False)
                response = client.post(endpoint, headers=headers, json=payload)
        if response.status_code in {401, 403}:
            raise ReviewError("AI 模型认证失败，请检查基础设置中的模型密钥")
        if response.status_code == 429:
            raise ReviewError("AI 模型请求过于频繁或额度不足，请稍后重试")
        if response.status_code >= 400:
            logger.warning("AI model HTTP %s: %s", response.status_code, response.text[:500])
            raise ReviewError(f"AI 模型返回 HTTP {response.status_code}，请检查模型配置；资料较大时可拆分后重试")
        choice = response.json()["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ReviewError("AI 输出被截断，本次未完成；请拆分需求或用例后重试")
        content = choice["message"]["content"]
        result = schema.model_validate_json(content)
        if hasattr(result, "questions"):
            result.questions = []
        # Reject blank list entries rather than exporting apparently complete cases.
        def check(value, path=()):
            if isinstance(value, str) and not value.strip():
                raise OutputError(path, "blank_output")
            if isinstance(value, list):
                for index, child in enumerate(value):
                    check(child, (*path, index))
            if isinstance(value, dict):
                for name, child in value.items():
                    check(child, (*path, name))
        check(result.model_dump())
        if isinstance(result, Plan):
            rule_ids = {rule.id for rule in result.rules}
            unknown = {rule_id for scenario in result.scenarios for rule_id in scenario.rule_ids if rule_id not in rule_ids}
            if unknown:
                if _plan_retry:
                    logger.warning("Plan contains unknown rule references; requesting one constrained correction")
                    return ask_json(config, key, Plan, instruction + "\n上次规划引用了未定义的规则编号。请依据相同资料重新核对规划，只使用 previous_plan.rules 中已定义且与场景相关的规则，不虚构或强行挂接编号。完整返回本次规划。",
                        {**material, "previous_plan": result.model_dump()}, images, _plan_retry=False, _pair_retry=_pair_retry, _format_retry=_format_retry)
                for scenario in result.scenarios:
                    scenario.rule_ids = [rule_id for rule_id in scenario.rule_ids if rule_id in rule_ids] or list(rule_ids)[:16]
        if isinstance(result, CaseTranslation):
            keys = {item["key"] for item in material["items"]}
            if len(result.items) != len(keys) or {item.key for item in result.items} != keys:
                raise OutputError(("items",), "translation_key_mismatch")
            for index, item in enumerate(result.items):
                if contains_english_sentence(item.text):
                    raise OutputError(("items", index, "text"), "english_sentence_remaining")
        if _unpaired(result):
            if not _pair_retry:
                _repair_pairs(result)
                return result
            return ask_json(config, key, schema, instruction + "\n上次结果中有用例的操作步骤与预期结果条数不一致。每个操作步骤必须对应一个预期结果，两个列表等长并按顺序一一对应；不要在文字中编写序号。请完整返回修正后的结果。",
                            _retry_material(schema, material, result.model_dump()), images, _plan_retry=_plan_retry, _pair_retry=False, _format_retry=_format_retry)
        return result
    except ReviewError:
        raise
    except httpx.TimeoutException:
        raise ReviewError("AI 处理超时，请稍后重试或拆分资料") from None
    except httpx.HTTPError:
        raise ReviewError("无法连接 AI 模型，请确认 LM Studio 已加载模型并开启 API 服务") from None
    except (ValidationError, OutputError) as exc:
        errors = ([{"path": error["loc"], "type": error["type"]} for error in exc.errors(include_input=False, include_url=False)[:8]]
                  if isinstance(exc, ValidationError) else [{"path": exc.path, "type": exc.error_type}])
        logger.warning("AI response validation failed: schema=%s errors=%s", schema.__name__, errors)
        if _format_retry:
            return ask_json(config, key, schema, instruction,
                {**material, "response_repair": {"previous_response": content, "errors": errors}}, images,
                _plan_retry=_plan_retry, _pair_retry=_pair_retry, _format_retry=False)
        if schema is CaseTranslation:
            if any(error["type"] == "english_sentence_remaining" for error in errors):
                raise ReviewError("用例翻译仍含英文句子，请重试") from None
            raise ReviewError("用例翻译返回的文本项不完整，请重试") from None
        raise ReviewError("AI 返回内容格式不完整，本次未完成，请重试") from None
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        logger.warning("AI response format failed: schema=%s error_type=%s error=%s", schema.__name__, type(exc).__name__, exc)
        raise ReviewError("AI 返回内容格式不完整，本次未完成，请重试") from None
