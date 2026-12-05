"""Reload editable business documents per job; keep stage protocols separate."""
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

_ROOT = Path(__file__).resolve().parent
_SYSTEM_ROOT = _ROOT / "system"
_FILES = {
    "common": "common.md",
    "case_generation": "case_generation.md",
    "case_review": "case_review.md",
    "requirement_review": "requirement_review.md",
}
_BUSINESS_FILES = {
    "case_generation": "用例编写.md",
    "case_review": "用例评审.md",
    "requirement_review": "需求评审.md",
}
_STAGES = {
    "generate": ("plan", "generate", "audit", "translate"),
    "review": ("plan", "review", "trace", "coverage", "generate", "audit", "dedupe", "translate"),
}


class PromptError(ValueError):
    """An editable prompt is missing, empty or cannot be decoded."""


def _business_document(document: str) -> str:
    filename = _BUSINESS_FILES[document]
    try:
        content = (_ROOT / filename).read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError) as exc:
        raise PromptError(f"无法读取业务提示词 {filename}，请检查文件是否存在并使用 UTF-8 编码") from exc
    if not content:
        raise PromptError(f"业务提示词 {filename} 不能为空，请保存完整内容后重新提交任务")
    return content


@lru_cache(maxsize=len(_FILES))
def _sections(document: str) -> Mapping[str, str]:
    # Names come from application code; uploads cannot select files or paths.
    filename = _FILES[document]
    content = (_SYSTEM_ROOT / filename).read_text(encoding="utf-8-sig")
    sections, current, lines = {}, None, []
    for line in content.splitlines():
        if line.startswith("## "):
            if current is not None:
                sections[current] = "\n".join(lines).strip()
            current, lines = line[3:].strip(), []
            if not current or current in sections:
                raise ValueError(f"Duplicate or empty prompt section: {filename}")
        elif current is not None:
            lines.append(line)
    if current is not None:
        sections[current] = "\n".join(lines).strip()
    if not sections or any(not value for value in sections.values()):
        raise ValueError(f"Empty business prompt: {filename}")
    return MappingProxyType(sections)


def prompt_section(document: str, section: str) -> str:
    return _sections(document)[section]


def case_prompt_bundle(kind: str) -> Mapping[str, str]:
    """Read each business file once, keeping one prompt version for a whole job."""
    if kind not in _STAGES:
        raise ValueError(f"Unknown business workflow: {kind}")
    writing = _business_document("case_generation")
    reviewing = _business_document("case_review") if kind == "review" else None
    return MappingProxyType({stage: _case_prompt(kind, stage, writing, reviewing) for stage in _STAGES[kind]})


def _headed_sections(text: str) -> dict[str, str]:
    sections, name, lines = {}, None, []
    for line in text.splitlines():
        if line.startswith("# ") and not line.startswith("## "):
            if name is not None:
                sections[name] = "\n".join(lines).strip()
            name, lines = line[2:].strip(), [line]
        elif name is not None:
            lines.append(line)
    if name is not None:
        sections[name] = "\n".join(lines).strip()
    return sections


def _review_excerpt(text: str | None, headings: tuple[str, ...], *, whole_without_headings: bool) -> str:
    if not text:
        return ""
    sections = _headed_sections(text)
    if not sections:
        return text if whole_without_headings else ""
    picked = [sections[name] for name in headings if name in sections]
    if picked:
        return "\n\n".join(picked)
    return text if whole_without_headings else ""


_REVIEW_HEADINGS = {
    "review": ("角色", "怎么读需求", "怎么读用例", "错误"),
    "plan": ("怎么读需求", "缺失"),
    "generate": ("缺失",),
    "audit": ("缺失",),
    "dedupe": ("冗余",),
}


def _case_prompt(kind: str, stage: str, writing: str, reviewing: str | None) -> str:
    if stage == "translate":
        return prompt_section("common", "case_translation")
    parts = ["# 用例编写业务规范\n" + writing]
    if stage == "dedupe":
        excerpt = _review_excerpt(reviewing, _REVIEW_HEADINGS["dedupe"], whole_without_headings=False)
        parts = [part for part in (excerpt, prompt_section("case_review", "contract"), prompt_section("common", "case_contract"), prompt_section("case_review", "dedupe")) if part]
        return "\n\n".join(parts)
    document = "case_review" if kind == "review" and stage in {"plan", "review", "trace", "coverage"} else "case_generation"
    if kind == "review" and stage in _REVIEW_HEADINGS:
        excerpt = _review_excerpt(reviewing, _REVIEW_HEADINGS[stage], whole_without_headings=True)
        if excerpt:
            parts.append("# 用例评审业务规范\n" + excerpt)
        parts.append(prompt_section("case_review", "contract"))
    elif reviewing is not None:
        parts.append(prompt_section("case_review", "contract"))
    parts.append(prompt_section("common", "case_contract"))
    parts.append(prompt_section(document, stage))
    if kind == "review" and stage == "review":
        parts.append(prompt_section("case_generation", "revise"))
    return "\n\n".join(parts)


def case_prompt(kind: str, stage: str) -> str:
    if kind not in _STAGES:
        raise ValueError(f"Unknown business workflow: {kind}")
    if stage not in _STAGES[kind]:
        raise ValueError(f"Unknown business prompt stage: {stage}")
    if stage == "translate":
        return prompt_section("common", "case_translation")
    return case_prompt_bundle(kind)[stage]


def requirement_prompt() -> str:
    return "\n\n".join((prompt_section("common", "base"),
        _business_document("requirement_review"), prompt_section("requirement_review", "output"),
        prompt_section("common", "output_policy")))
