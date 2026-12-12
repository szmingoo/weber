from __future__ import annotations

import copy
import io
import json
import logging
import re
import threading

from sqlalchemy import update
from openpyxl import load_workbook

from app.business_prompts import PromptError, case_prompt_bundle
from app.functional_testing.audit import audit_with_id_recovery
from app.database import SyncSessionLocal
from app.functional_testing.ai import METHODS, CaseAuditBatch, CaseBatch, CaseDedupeReview, CaseErrorReview, CaseTraceBatch, CaseTranslation, Coverage, Plan, Scenario, ask_json
from app.functional_testing.design import check_design, register_plan
from app.functional_testing.files import MAX_CASES, bare_rule_title, case_text, export_cases, name_from_body, step_body
from app.functional_testing.language import align_pairs, apply_precondition, contains_english_sentence, mentions_login_or_permission
from app.functional_testing.names import without_revision_label
from app.models import FunctionalTestJob
from app.requirement_review.ai import ReviewError, model_configuration
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)


class Cancelled(Exception):
    pass


def batches(items, max_characters=10000, max_items=8):
    batch, size = [], 0
    for item in items:
        item_size = len(json.dumps(item, ensure_ascii=False))
        if batch and (size + item_size > max_characters or len(batch) >= max_items):
            yield batch
            batch, size = [], 0
        batch.append(item); size += item_size
    if batch:
        yield batch


def source_packs(sources):
    fragments = []
    for source in sources:
        for offset in range(0, len(source["text"]), 3500):
            fragments.append({"source_id": source["id"], "file": source["filename"], "location": source["location"],
                              "kind": source.get("kind", "requirement"),
                              "text": source["text"][offset:offset + 3500]})
    return list(batches(fragments, max_characters=8500, max_items=4)) or [[]]


def document_translation_targets(document, cases):
    """Inspect finished XLSX cells; retain references only to English text leaves."""
    targets = {}
    book = load_workbook(io.BytesIO(document), read_only=True)
    try:
        rows = book["用例"].iter_rows(min_row=2, min_col=2, max_col=5, values_only=True)
        for case, cells in zip(cases, rows, strict=True):
            for field, cell in zip(("name", "precondition", "steps", "expected"), cells):
                if not contains_english_sentence(cell):
                    continue
                value = case.get(field)
                entries = enumerate(value) if isinstance(value, list) else [(field, value)]
                container = value if isinstance(value, list) else case
                for target, text in entries:
                    if isinstance(text, str) and contains_english_sentence(text):
                        targets[str(len(targets))] = (container, target, text)
    finally:
        book.close()
    return targets


def fingerprint(case):
    return tuple(re.sub(r"\s+", "", case_text(case.get(key, ""))) for key in ("name", "precondition", "steps", "expected"))


_RULE_ID_IN_NAME = re.compile(r"\s*[-–—:：]*\s*(?:规则)?R-\d+")
_METHOD_LABEL = re.compile(
    r"\s*[-–—:：/／]*\s*[（(\[【]?\s*(?:"
    + "|".join(re.escape(name) for name in sorted(METHODS, key=len, reverse=True))
    + r")\s*[）)\]】]?")


def without_internal_labels(text: str) -> str:
    """Drop planner rule ids and test-method names from text shown in a case."""
    cleaned = _RULE_ID_IN_NAME.sub("", str(text or ""))
    cleaned = _METHOD_LABEL.sub("", cleaned)
    cleaned = re.sub(r"[（(\[【]\s*[）)\]】]", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" -–—:：/／")


def visible_case_name(name: str) -> str:
    cleaned = without_internal_labels(without_revision_label(name)).strip()
    if cleaned and not bare_rule_title(cleaned):
        return cleaned
    raw = str(name or "")
    if bare_rule_title(raw) or bare_rule_title(cleaned):
        return ""
    return raw


def restore_case_name(name, steps, expected) -> str:
    visible = visible_case_name(name)
    if visible:
        return visible
    return name_from_body(steps, expected) or ("" if bare_rule_title(name) else str(name or ""))


def visible_case_lines(steps, expected):
    if not isinstance(steps, list) or not isinstance(expected, list) or len(steps) != len(expected):
        return steps, expected
    kept_steps, kept_expected = [], []
    for step, result in zip(steps, expected):
        cleaned_step, cleaned_result = without_internal_labels(step), without_internal_labels(result)
        if not cleaned_step and not cleaned_result:
            continue
        kept_steps.append(cleaned_step or str(step))
        kept_expected.append(cleaned_result or str(result))
    return (kept_steps, kept_expected) if kept_steps else (steps, expected)


def _new_case_id(used_ids):
    number = 1
    while f"SPL-{number:04d}" in used_ids:
        number += 1
    new_id = f"SPL-{number:04d}"
    used_ids.add(new_id)
    return new_id


def expected_only_unspecified(case) -> bool:
    """Cases whose every expected line is 需求未明确 stay in the review result."""
    value = case.get("expected")
    lines = [line.strip() for line in value.splitlines() if line.strip()] if isinstance(value, str) else list(value or [])
    bodies = [step_body(line) for line in lines]
    return bool(bodies) and all(body in {"需求未明确", "需求不明确"} for body in bodies)


def _kept_origin(case):
    return "supplement" if case.get("origin") == "supplement" else "revised"


def narrow_dedupe(review, cases):
    """Keep only merges, fold-ins for the kept case, and deletes of the dropped case."""
    by_id = {case["id"]: case for case in cases}
    review.merges = [item for item in review.merges if item.keep_id in by_id and item.drop_id in by_id and item.keep_id != item.drop_id and not expected_only_unspecified(by_id[item.drop_id])]
    keep_ids = {item.keep_id for item in review.merges}
    drop_ids = {item.drop_id for item in review.merges}
    review.revisions = [item for item in review.revisions if item.case_id in keep_ids]
    review.deletes = [item for item in review.deletes if item.case_id in drop_ids]
    return review


def merge_review(cases, review, *, apply_merges=True, apply_splits=True):
    """Apply revisions, merges, deletes and splits to the original cases."""
    by_id = {case["id"]: case for case in cases}
    revised = set()
    findings = []
    for item in getattr(review, "revisions", []):
        if item.case_id not in by_id or item.case_id in revised:
            continue
        revised.add(item.case_id)
        original = by_id[item.case_id]
        steps, expected, precondition = apply_precondition(item.steps, item.expected, getattr(item, "precondition", ""), skip=mentions_login_or_permission(item.name + "".join(item.steps)))
        steps, expected = visible_case_lines(*align_pairs(steps, expected))
        original.update(name=restore_case_name(item.name, steps, expected), steps=steps, expected=expected, precondition=precondition, origin=_kept_origin(original),
                        needs_confirmation=item.needs_confirmation)
        findings.append({"case_id": item.case_id, "problem": item.reason, "suggestion": "已将修订内容合入全量用例"})
    dropped = []
    applied_merges = []
    for item in getattr(review, "merges", []) if apply_merges else []:
        if item.keep_id not in by_id or item.drop_id not in by_id or item.keep_id == item.drop_id or item.drop_id in dropped or item.keep_id in dropped:
            continue
        if expected_only_unspecified(by_id[item.drop_id]):
            continue
        dropped.append(item.drop_id)
        applied_merges.append(item)
    applied_deletes = []
    for item in getattr(review, "deletes", []):
        if item.case_id not in by_id or item.case_id in dropped:
            continue
        if any(item.case_id == merge.keep_id for merge in applied_merges) or any(item.case_id == split.case_id for split in getattr(review, "splits", [])):
            continue
        if expected_only_unspecified(by_id[item.case_id]):
            continue
        dropped.append(item.case_id)
        applied_deletes.append(item)
    dropped_ids = set(dropped)
    created = []
    seen_splits = set()
    for item in getattr(review, "splits", []) if apply_splits else []:
        if item.case_id not in by_id or item.case_id in seen_splits or item.case_id in dropped_ids:
            continue
        seen_splits.add(item.case_id)
        steps, expected, precondition = apply_precondition(item.steps, item.expected, getattr(item, "precondition", ""), skip=mentions_login_or_permission(item.name + "".join(item.steps)))
        steps, expected = visible_case_lines(*align_pairs(steps, expected))
        original = by_id[item.case_id]
        original.update(name=restore_case_name(item.name, steps, expected), steps=steps, expected=expected, precondition=precondition, origin=_kept_origin(original), needs_confirmation=original.get("needs_confirmation", False))
        for part in item.extras:
            extra_steps, extra_expected, extra_precondition = apply_precondition(part.steps, part.expected, getattr(part, "precondition", ""), skip=mentions_login_or_permission(part.name + "".join(part.steps)))
            extra_steps, extra_expected = visible_case_lines(*align_pairs(extra_steps, extra_expected))
            created.append({"name": restore_case_name(part.name, extra_steps, extra_expected), "precondition": extra_precondition, "steps": extra_steps, "expected": extra_expected, "origin": "supplement",
                            "needs_confirmation": original.get("needs_confirmation", False), "priority": original.get("priority", "P2"),
                            "test_data": [], "defect_source_ids": [], "defect_sources": [], "method": original.get("method", "场景法"),
                            "methods": list(original.get("methods") or [original.get("method", "场景法")])})
        findings.append({"case_id": item.case_id, "problem": item.reason, "suggestion": "已把原用例拆成多条，并写入全量用例"})
    for item in getattr(review, "findings", []):
        if item.case_id not in by_id or item.case_id in dropped_ids:
            continue
        findings.append(item.model_dump())
    for item in applied_merges:
        findings.append({"case_id": item.keep_id, "problem": item.reason, "suggestion": "已并入本用例，并去掉重复的那一条"})
    for item in applied_deletes:
        findings.append({"case_id": item.case_id, "problem": item.reason, "suggestion": "已从全量用例删除"})
    return findings, dropped, created


def collapse_identical_cases(cases):
    """Keep the first case when name, steps and expected match."""
    seen = {}
    kept, findings = [], []
    for case in cases:
        previous = seen.get(fingerprint(case))
        if previous is None:
            seen[fingerprint(case)] = case
            kept.append(case)
            continue
        for field in ("defect_source_ids", "defect_sources"):
            previous[field] = list(dict.fromkeys([*previous.get(field, []), *case.get(field, [])]))
        previous["needs_confirmation"] = previous.get("needs_confirmation", False) or case.get("needs_confirmation", False)
        methods = [*previous.get("methods", [previous.get("method", "")]), *case.get("methods", [case.get("method", "")])]
        previous["methods"] = list(dict.fromkeys(method for method in methods if method))
        findings.append({"case_id": previous["id"], "problem": "与另一条用例的名称、步骤和预期相同", "suggestion": "已并入本用例，并去掉重复的那一条"})
    return kept, findings


def execute_job(job_id: int):
    with SyncSessionLocal() as db:
        claimed = db.execute(update(FunctionalTestJob).where(FunctionalTestJob.id == job_id,
            FunctionalTestJob.status == "queued", FunctionalTestJob.cancel_requested.is_(False))
            .values(status="running", started_at=shanghai_now(), heartbeat_at=shanghai_now())).rowcount
        db.commit()
        if not claimed:
            return
        row = db.get(FunctionalTestJob, job_id)
        kind, description = row.kind, row.description
        sources, original = copy.deepcopy(row.sources), copy.deepcopy(row.input_cases)
        images = copy.deepcopy(row.images or [])
    result = {"cases": copy.deepcopy(original), "findings": [], "coverage": [], "questions": [], "summary": "", "rules": [], "workflows": [], "dimension_checks": []}
    sources_by_id = {source["id"]: source for source in sources}
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(10):
            try:
                with SyncSessionLocal() as db:
                    db.execute(update(FunctionalTestJob).where(FunctionalTestJob.id == job_id, FunctionalTestJob.status == "running")
                               .values(heartbeat_at=shanghai_now()))
                    db.commit()
            except Exception:
                logger.exception("business test heartbeat failed")

    def check_cancelled():
        with SyncSessionLocal() as db:
            current = db.get(FunctionalTestJob, job_id)
            if current is None or current.status != "running" or current.cancel_requested:
                raise Cancelled()

    def save(stage, completed=0, total=0):
        check_cancelled()
        with SyncSessionLocal() as db:
            db.execute(update(FunctionalTestJob).where(FunctionalTestJob.id == job_id, FunctionalTestJob.status == "running")
                       .values(result=copy.deepcopy(result), progress={"stage": stage, "completed": completed, "total": total}, heartbeat_at=shanghai_now()))
            db.commit()

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        prompts = case_prompt_bundle(kind)
        config, key = model_configuration(requires_vision=bool(images))
        with SyncSessionLocal() as db:
            db.execute(update(FunctionalTestJob).where(FunctionalTestJob.id == job_id).values(model_name=config["model"]))
            db.commit()

        def ask(schema, stage, material):
            check_cancelled()
            value = ask_json(config, key, schema, prompts[stage], material, images)
            check_cancelled()
            return value

        packs = source_packs(sources)
        source_fragments = [fragment for pack in packs for fragment in pack]
        summaries = []
        error_split_ids = set()
        if kind == "review":
            review_batches = list(batches(original, max_characters=10000, max_items=8))
            for position, batch in enumerate(review_batches, 1):
                save("逐条评审用例", position - 1, len(review_batches))
                targets = [case for case in result["cases"] if case["id"] in {item["id"] for item in batch}]
                text = " ".join(case["name"] + " " + case_text(case["steps"]) for case in targets)
                terms = {text[index:index + 2] for index in range(len(text) - 1)}
                # Supply the most relevant requirement fragment for quality edits;
                # every fragment is independently checked in the coverage pass below.
                references = sorted(source_fragments, key=lambda item: sum(term in item["text"] for term in terms), reverse=True)[:1]
                review = ask(CaseErrorReview, "review",
                    {"description": description, "sources": references, "cases": targets})
                findings, dropped, created = merge_review(targets, review, apply_merges=False)
                result["findings"].extend(findings)
                dropped_ids = set(dropped)
                if dropped_ids:
                    result["cases"] = [case for case in result["cases"] if case["id"] not in dropped_ids]
                used_ids = {case["id"] for case in result["cases"]}
                for case in created:
                    case["id"] = _new_case_id(used_ids)
                    error_split_ids.add(case["id"])
                    result["cases"].append(case)
                summaries.append(review.coverage)
            retained = "；".join(f"{case['id']} {case['name']}" for case in result["cases"]) or "无"
            summaries.append("删改后仍保留的用例：" + retained)

        def coverage_digest():
            entries = summaries or [json.dumps({"name": case["name"], "scenario": case.get("scenario"), "method": case.get("method")}, ensure_ascii=False)
                                    for case in result["cases"]]
            # Hierarchical reduction keeps every input batch represented within the local model's context.
            while len("\n".join(entries)) > 11000:
                reduced = []
                for batch in batches(entries, max_characters=11000, max_items=50):
                    reduced.append(ask(Coverage, "coverage",
                                       {"covered": batch}).coverage)
                if len("\n".join(reduced)) >= len("\n".join(entries)):
                    break
                entries = reduced
            return "\n".join(entries)

        covered = coverage_digest() if kind == "review" else ""
        plans = []
        for position, pack in enumerate(packs, 1):
            save("提取业务规则并检查覆盖" if kind == "review" else "梳理业务链路和规则清单", position - 1, len(packs))
            plan_material = {"description": description, "sources": pack, "covered": covered}
            if kind == "review":
                plan_material["cases"] = [{"id": case["id"], "name": case["name"], "precondition": case.get("precondition") or "无", "steps": case.get("steps"), "expected": case.get("expected")} for case in result["cases"]]
            plan = ask(Plan, "plan", plan_material)
            historical = [fragment for fragment in pack if fragment.get("kind") == "historical_defect"]
            if historical:
                defect_ids = {fragment["source_id"] for fragment in historical}
                related = [rule for rule in plan.rules if defect_ids.intersection(rule.source_ids)] or plan.rules
                plan.scenarios.append(Scenario(name="历史缺陷回归", focus=[f"依据 {fragment['file']} · {fragment['location']} 复现历史失败模式，逐个检查当前规则下的预期行为并标注真实来源" for fragment in historical],
                    methods=["错误推测法"], source_ids=list(defect_ids), rule_ids=[rule.id for rule in related],
                    needs_confirmation=all(fragment.get("kind") == "historical_defect" for fragment in pack),
                    flow_type="异常流程", flow=["准备历史缺陷的复现数据", "执行复现操作", "对照当前规则核对结果与副作用"]))
            register_plan(plan, pack, result)
            valid_ids = {item["source_id"] for item in pack}
            for scenario in plan.scenarios:
                # Unsupported references never become trusted business rules.
                if not scenario.source_ids or not set(scenario.source_ids).issubset(valid_ids):
                    scenario.needs_confirmation = True
                if not sources and kind == "review":
                    scenario.needs_confirmation = True
                plans.append((scenario, pack))
            result["summary"] = plan.summary

        rules_by_id = {rule["id"]: rule for rule in result["rules"]}
        if kind == "review":
            for batch in batches(result["cases"], max_characters=6000, max_items=4):
                save("补充原始用例的设计信息")
                text = " ".join(case["name"] + case_text(case["steps"]) for case in batch)
                terms = {text[index:index + 2] for index in range(len(text) - 1)}
                relevant = sorted(result["rules"], key=lambda rule: sum(term in rule["name"] + rule["trigger"] + rule["expected"] for term in terms), reverse=True)[:8]
                traces = ask(CaseTraceBatch, "trace",
                    {"description": description, "rules": relevant, "cases": batch,
                     "historical_defects": [{key: source[key] for key in ("id", "filename", "location")} for source in sources if source.get("kind") == "historical_defect"]})
                traced = {item.case_id: item for item in traces.cases}
                for case in batch:
                    item = traced.get(case["id"])
                    if item is None:
                        continue
                    target = case
                    design = item.model_dump(exclude={"case_id"})
                    check_design(design, {rule["id"]: rule for rule in relevant}, sources_by_id)
                    target.update(design)

        seen = {fingerprint(case): case for case in result["cases"]}
        used_ids = {case["id"] for case in result["cases"]}
        counter = 1
        # Keep generation context for self-checks, outside the case output schema.
        generation_contexts = {}

        def append_generated(generated, scenario_name, rule_ids, needs_confirmation):
            nonlocal counter
            count = 0
            for draft in generated.cases:
                case = {**draft.model_dump(), "methods": [draft.method], "scenario": scenario_name, "origin": "supplement" if kind == "review" else "generated"}
                case["needs_confirmation"] |= needs_confirmation
                rule_text = " ".join(f"{rules_by_id[rule_id].get('name', '')}{rules_by_id[rule_id].get('trigger', '')}{rules_by_id[rule_id].get('expected', '')}" for rule_id in rule_ids if rule_id in rules_by_id)
                case["steps"], case["expected"], case["precondition"] = apply_precondition(
                    case["steps"], case["expected"], case.get("precondition"), skip=mentions_login_or_permission(rule_text))
                case["steps"], case["expected"] = visible_case_lines(*align_pairs(case["steps"], case["expected"]))
                case["name"] = restore_case_name(case["name"], case["steps"], case["expected"])
                check_design(case, {rule_id: rules_by_id[rule_id] for rule_id in rule_ids if rule_id in rules_by_id}, sources_by_id)
                if len(case_text(case["steps"])) > 12000 or len(case_text(case["expected"])) > 12000:
                    continue
                signature = fingerprint(case)
                if signature in seen:
                    previous = seen[signature]
                    for field in ("defect_source_ids", "defect_sources"):
                        previous[field] = list(dict.fromkeys([*previous.get(field, []), *case[field]]))
                    previous["needs_confirmation"] = previous.get("needs_confirmation", False) or case["needs_confirmation"]
                    previous["methods"] = list(dict.fromkeys([*previous.get("methods", [previous.get("method", "")]), case["method"]]))
                    if case["method"] == "错误推测法" and case["defect_source_ids"]:
                        previous["method"] = "错误推测法"
                    generation_contexts.setdefault(previous["id"], set()).update(rule_ids)
                    continue
                if len(result["cases"]) >= MAX_CASES:
                    return count
                prefix = "SUP" if kind == "review" else "TC"
                while f"{prefix}-{counter:04d}" in used_ids:
                    counter += 1
                case["id"] = f"{prefix}-{counter:04d}"; counter += 1
                generation_contexts[case["id"]] = set(rule_ids)
                seen[signature] = case; used_ids.add(case["id"])
                result["cases"].append(case); count += 1
            return count
        # Splitting large scenario focus lists prevents one broad case replacing many atomic checks.
        generation_batches = [(scenario, pack, scenario.focus[offset:offset + 4])
                              for scenario, pack in plans
                              for offset in range(0, len(scenario.focus), 4)]
        for position, (scenario, pack, focus) in enumerate(generation_batches, 1):
            save(f"{'补充' if kind == 'review' else '生成'}用例：{scenario.name}", position - 1, len(generation_batches))
            generated = ask(CaseBatch, "generate",
                {"description": description, "sources": pack, "scenario": scenario.name, "focus": focus,
                 "rules": [rules_by_id[rule_id] for rule_id in scenario.rule_ids if rule_id in rules_by_id],
                 "methods": scenario.methods, "needs_confirmation": scenario.needs_confirmation})
            count = append_generated(generated, scenario.name, scenario.rule_ids, scenario.needs_confirmation)
            result["coverage"].append({"scenario": scenario.name, "focus": focus, "methods": scenario.methods, "case_count": count})
            save(f"已处理 {position}/{len(generation_batches)} 批用例", position, len(generation_batches))
        def audit_generated(targets):
            for batch in batches(targets, max_characters=6000, max_items=4):
                save("自检用例数据、预期与规则一致性")
                rule_ids = {rule_id for case in batch for rule_id in generation_contexts[case["id"]]}
                source_ids = {source_id for rule_id in rule_ids for source_id in rules_by_id[rule_id]["source_ids"]}
                source_ids.update(source_id for case in batch for source_id in case["defect_source_ids"])
                references = [fragment for fragment in source_fragments if fragment["source_id"] in source_ids][:4]
                checked = audit_with_id_recovery(
                    {"description": description, "rules": [rules_by_id[value] for value in rule_ids if value in rules_by_id], "sources": references, "cases": batch,
                     "historical_defects": [{"id": source_id} for source_id in source_ids if sources_by_id[source_id].get("kind") == "historical_defect"]},
                    lambda material: ask(CaseAuditBatch, "audit", material))
                if checked is None:
                    continue
                for item in checked.cases:
                    target = next((case for case in batch if case["id"] == item.case_id), None)
                    if target is None:
                        continue
                    values = item.model_dump(exclude={"case_id"})
                    values["method"] = target["method"]
                    rule_text = " ".join(f"{rules_by_id[rule_id].get('name', '')}{rules_by_id[rule_id].get('trigger', '')}{rules_by_id[rule_id].get('expected', '')}" for rule_id in generation_contexts.get(target["id"], ()) if rule_id in rules_by_id)
                    values["steps"], values["expected"], values["precondition"] = apply_precondition(
                        values["steps"], values["expected"], values.get("precondition"), skip=mentions_login_or_permission(rule_text or target.get("name", "")))
                    values["steps"], values["expected"] = visible_case_lines(*align_pairs(values["steps"], values["expected"]))
                    values["name"] = restore_case_name(values["name"], values["steps"], values["expected"])
                    values["needs_confirmation"] |= target.get("needs_confirmation", False)
                    check_design(values, {value: rules_by_id[value] for value in rule_ids if value in rules_by_id}, sources_by_id)
                    target.update(values)

        audit_generated([case for case in result["cases"] if case["origin"] in {"generated", "supplement"} and case["id"] not in error_split_ids])
        if kind == "review" and result["cases"]:
            catalog_ids = [case["id"] for case in result["cases"]]
            def case_view(case):
                return {"id": case["id"], "name": case["name"], "precondition": case.get("precondition") or "无", "steps": case.get("steps"), "expected": case.get("expected")}
            dedupe_batches = list(batches(result["cases"], max_characters=10000, max_items=8))
            for position, batch in enumerate(dedupe_batches, 1):
                save("排除冗余", position - 1, len(dedupe_batches))
                batch_ids = {case["id"] for case in batch}
                review = narrow_dedupe(ask(CaseDedupeReview, "dedupe", {
                    "cases": [case_view(case) for case in batch],
                    "case_ids": catalog_ids,
                    "all_cases": [case_view(case) for case in result["cases"] if case["id"] not in batch_ids],
                }), result["cases"])
                findings, dropped, created = merge_review(result["cases"], review, apply_splits=False)
                result["findings"].extend(findings)
                dropped_ids = set(dropped)
                if dropped_ids:
                    result["cases"] = [case for case in result["cases"] if case["id"] not in dropped_ids]
                used_ids = {case["id"] for case in result["cases"]}
                for case in created:
                    case["id"] = _new_case_id(used_ids)
                    result["cases"].append(case)
            result["cases"], duplicate_findings = collapse_identical_cases(result["cases"])
            result["findings"].extend(duplicate_findings)
        # Both workflows finish all content edits before creating the case document.
        save("生成测试用例文档")
        document = export_cases(result["cases"], sources=sources, original_cases=original, sequential_ids=True)
        save("测试用例文档已生成，检查英文句子")
        translation_targets = document_translation_targets(document, result["cases"])
        translation_batches = list(batches([{"key":key,"text":text} for key, (_container, _target, text) in translation_targets.items()], max_characters=6000, max_items=20))
        for position, batch in enumerate(translation_batches, 1):
            save("用例已生成，按需转换英文句子", position - 1, len(translation_batches))
            translated = ask(CaseTranslation, "translate", {"items": batch})
            if len(translated.items) != len(batch) or {item.key for item in translated.items} != {item["key"] for item in batch}:
                raise ReviewError("用例翻译返回的文本项不完整，请重试")
            for item in translated.items:
                if contains_english_sentence(item.text):
                    raise ReviewError("用例中文转换仍含英文句子，请重试")
                container, target, _text = translation_targets[item.key]
                container[target] = item.text
        result["questions"] = []
        result["summary"] = (f"已评审 {len(original)} 条原始用例，补充 {sum(case['origin'] == 'supplement' for case in result['cases'])} 条用例。" if kind == "review" else
                             f"已生成 {len(result['cases'])} 条测试用例，请下载全量用例，人工复核下是否有遗漏的测试点，也可以重新生成用例。")
        check_cancelled()
        with SyncSessionLocal() as db:
            db.execute(update(FunctionalTestJob).where(FunctionalTestJob.id == job_id, FunctionalTestJob.status == "running")
                .values(status="completed", result=result, progress={"stage": "已完成", "completed": len(generation_batches), "total": len(generation_batches)},
                        finished_at=shanghai_now(), heartbeat_at=shanghai_now()))
            db.commit()
    except Cancelled:
        with SyncSessionLocal() as db:
            db.execute(update(FunctionalTestJob).where(FunctionalTestJob.id == job_id, FunctionalTestJob.status == "running")
                .values(status="cancelled", finished_at=shanghai_now()))
            db.commit()
    except Exception as exc:
        if not isinstance(exc, (ReviewError, PromptError)):
            logger.exception("business test job failed: %s", job_id)
        with SyncSessionLocal() as db:
            row = db.get(FunctionalTestJob, job_id)
            if row is not None and row.status == "running":
                row.status = "cancelled" if row.cancel_requested else "failed"
                row.error = None if row.cancel_requested else str(exc) if isinstance(exc, (ReviewError, PromptError)) else "处理失败，请稍后重试"
                row.finished_at = shanghai_now(); db.commit()
    finally:
        stop.set(); thread.join(timeout=1)
