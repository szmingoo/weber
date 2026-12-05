import re


def chinese_text(value):
    if isinstance(value, list):
        return all(chinese_text(item) for item in value)
    text = str(value)
    return bool(re.search(r"[\u3400-\u9fff]", text)) and not re.search(
        r"\b(?:verify|ensure|input|click|enter|select|submit|displays?|shows?|succeeds?|fails?)\s+[A-Za-z]", text, re.I)


def contains_english_sentence(value):
    if isinstance(value, list):
        return any(contains_english_sentence(item) for item in value)
    text = str(value or "")
    # Preserve literal test inputs, error messages, code and technical references.
    text = re.sub(r"`[^`]*`|\"[^\"]*\"|'[^'\n]*'|“[^”]*”|‘[^’]*’", " ", text)
    text = re.sub(r"https?://[^\s\u3400-\u9fff]+|\b[\w.+-]+@[\w.-]+\b", " ", text)
    text = re.sub(r"\b[\w]+(?:[_./\\-][\w]+)+\b|\b\w*\d\w*\b", " ", text)
    # A sentence needs whitespace-separated words. PPG+ACC and similar compound
    # identifiers are not prose, regardless of which acronyms a document uses.
    for phrase in re.findall(r"\b[A-Za-z]+(?:'[A-Za-z]+)?(?:[ \t]+[A-Za-z]+(?:'[A-Za-z]+)?)+\b", text):
        words = phrase.split()
        prose = [word for word in words if not (len(word) > 1 and word.isupper())]
        if len(prose) >= 2:
            return True
        # Keep uppercase English actions detectable while preserving acronym lists.
        if any(word.lower() in {"verify", "ensure", "check", "input", "click", "enter", "select", "submit", "display", "displays", "show", "shows", "succeed", "succeeds", "fail", "fails", "reject", "confirm", "is", "are", "must", "should"} for word in words):
            return True
    return False


def case_needs_chinese(case):
    return any(contains_english_sentence(case.get(field)) for field in ("name", "precondition", "steps", "expected"))


def mentions_login_or_permission(text: str) -> bool:
    cleaned = str(text or "").replace("已登录成功", "")
    return any(word in cleaned for word in ("登录", "注册", "鉴权", "角色权限", "页面权限", "按钮权限", "数据权限", "数据可见", "操作权限", "访问控制"))


def apply_precondition(steps, expected, precondition, *, skip: bool):
    """Put 已登录成功 in the precondition column, never in the step list, except for login and permission cases."""
    steps, expected = list(steps or []), list(expected or [])
    if steps and expected and str(steps[0]).strip() == "已登录成功" and str(expected[0]).strip() == "已登录成功":
        steps, expected = steps[1:], expected[1:]
    extra = str(precondition or "").replace("已登录成功", "").strip("；;，, \n")
    if skip:
        value = extra or "无"
    elif not extra or extra == "无":
        value = "已登录成功"
    else:
        value = f"已登录成功；{extra}"
    return steps, expected, value


def align_pairs(steps, expected):
    """Keep one expected result for each step without failing the job."""
    steps, expected = list(steps), list(expected)
    if not steps and not expected:
        return ["按需求执行操作"], ["需求未明确"]
    if len(steps) < len(expected):
        steps.extend(["继续核对此前操作的结果"] * (len(expected) - len(steps)))
    elif len(expected) < len(steps):
        expected.extend(["需求未明确"] * (len(steps) - len(expected)))
    return steps, expected
