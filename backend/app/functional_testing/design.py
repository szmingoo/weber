"""Validate planning sources and historical-defect references."""
from app.functional_testing.ai import DimensionCheck, Method, MethodCheck, Scenario

DIMENSIONS = ("角色权限", "数据一致性", "时序时效", "并发幂等", "异常补偿", "批量规模", "上下游联动", "可审计性")
METHODS = Method.__args__


def register_plan(plan, pack, result):
    # Business prompts only ask for dimensions the source actually wrote.
    # Missing or repeated names are completed here and do not fail the job.
    seen = {}
    for item in plan.dimension_checks:
        seen.setdefault(item.dimension, item)
    plan.dimension_checks = [seen.get(name) or DimensionCheck(dimension=name, applicable=False, checks=[], reason="需求未涉及该维度") for name in DIMENSIONS]
    seen_methods = {}
    for item in plan.method_checks:
        seen_methods.setdefault(item.method, item)
    plan.method_checks = [seen_methods.get(name) or MethodCheck(method=name, applicable=False, reason="需求未涉及该规则") for name in METHODS]
    has_defect = any(item.get("kind") == "historical_defect" for item in pack)
    for item in plan.method_checks:
        if item.method != "错误推测法":
            continue
        if has_defect:
            item.applicable = True
            item.reason = "资料含历史缺陷，使用错误推测法做回归"
        elif item.applicable:
            item.applicable = False
            item.reason = "未提供历史缺陷资料，不使用错误推测法"
    applicable = {item.method for item in plan.method_checks if item.applicable}
    kept = []
    for scenario in plan.scenarios:
        if not has_defect:
            scenario.methods = [method for method in scenario.methods if method != "错误推测法"]
        scenario.methods = [method for method in scenario.methods if method in applicable]
        if scenario.methods:
            kept.append(scenario)
    plan.scenarios = kept
    if not plan.scenarios and plan.rules:
        # Rules were extracted but no scenario survived. Keep those written rules testable.
        known_sources = {item["source_id"] for item in pack}
        for rule in plan.rules:
            plan.scenarios.append(Scenario(name=rule.name, focus=[rule.trigger, rule.expected], methods=["场景法"],
                source_ids=[source_id for source_id in rule.source_ids if source_id in known_sources][:30],
                needs_confirmation=rule.needs_confirmation, rule_ids=[rule.id], flow_type="规则校验", flow=[rule.trigger, rule.expected]))
        for item in plan.method_checks:
            if item.method == "场景法":
                item.applicable = True
                item.reason = "已抽出规则，按场景法生成用例"
    used = {method for scenario in plan.scenarios for method in scenario.methods}
    for item in plan.method_checks:
        if item.applicable and item.method not in used:
            item.applicable = False
            item.reason = "未写入场景，不因此中断"
    sources = {item["source_id"]: item for item in pack}
    mapping = {}
    for rule in plan.rules:
        if rule.id in mapping:
            continue
        new_id = f"R-{len(result['rules']) + 1:04d}"
        mapping[rule.id] = new_id
        value = rule.model_dump()
        value["id"] = new_id
        valid = [source_id for source_id in rule.source_ids if source_id in sources]
        value["needs_confirmation"] |= len(valid) != len(rule.source_ids) or not valid or all(sources[source_id].get("kind") == "historical_defect" for source_id in valid)
        value["source_ids"] = valid
        value["sources"] = [f"{sources[source_id]['file']} · {sources[source_id]['location']}" for source_id in valid]
        result["rules"].append(value)
    for scenario in plan.scenarios:
        scenario.rule_ids = [mapping[value] for value in scenario.rule_ids if value in mapping] or list(mapping.values())
        result["workflows"].append({"name": scenario.name, "flow_type": scenario.flow_type, "flow": scenario.flow, "focus": scenario.focus, "rule_ids": scenario.rule_ids})
    result["dimension_checks"].extend(item.model_dump() for item in plan.dimension_checks)
    result.setdefault("method_checks", []).extend(item.model_dump() for item in plan.method_checks)


def check_design(case, rules, sources):
    defect_ids = [source_id for source_id in case.get("defect_source_ids", []) if source_id in sources and sources[source_id].get("kind") == "historical_defect"]
    if defect_ids != case.get("defect_source_ids", []):
        case["needs_confirmation"] = True
    case["defect_source_ids"] = defect_ids
    case["defect_sources"] = [f"{sources[source_id]['filename']} · {sources[source_id]['location']}" for source_id in defect_ids]
    if any(rule["needs_confirmation"] for rule in rules.values()):
        case["needs_confirmation"] = True
    if case.get("method") == "错误推测法" and not defect_ids:
        case["needs_confirmation"] = True
        case["defect_sources"] = ["经验推测，未引用历史缺陷记录"]
