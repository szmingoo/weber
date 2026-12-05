"""Keep review processing labels out of business case titles."""
import re

_MARKER = r"(?:已)?修订(?:用例)?"
_PREFIX = re.compile(r"^(?:[（(\[【]\s*" + _MARKER + r"\s*[）)\]】]\s*[-–—:：|]?\s*|" + _MARKER + r"\s*[-–—:：|]\s*)")
_SUFFIX = re.compile(r"\s*[（(\[【]\s*" + _MARKER + r"\s*[）)\]】]$")
_GENERIC = re.compile(r"^" + _MARKER + r"$")


def without_revision_label(value, *, allow_bare_prefix=False):
    raw = str(value or "")
    cleaned = raw.strip()
    if _GENERIC.fullmatch(cleaned):
        return ""
    changed = False
    while True:
        next_value = _SUFFIX.sub("", _PREFIX.sub("", cleaned)).strip()
        if next_value == cleaned:
            break
        changed, cleaned = True, next_value
    if allow_bare_prefix and cleaned.startswith(("修订", "已修订")):
        cleaned = re.sub(r"^(?:已)?修订\s*", "", cleaned)
        changed = True
    if _GENERIC.fullmatch(cleaned):
        return ""
    return cleaned if changed else raw


def validate_business_case_name(value):
    cleaned = without_revision_label(value)
    if not cleaned.strip():
        raise ValueError("用例名称必须描述业务测试点，不能只写修订或修订用例")
    return cleaned
