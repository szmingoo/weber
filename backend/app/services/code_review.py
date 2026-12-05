"""GitLab targets for the isolated code review runner."""
import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx

from app.config import settings

GITLAB_KEY = "code_review_gitlab"
REVIEW_MODULE = "/code-reviews"
EXECUTING_STATES = ("queued", "pulling", "reviewing")
ACTIVE_STATES = (*EXECUTING_STATES, "stopping")
SHA = re.compile(r"[0-9a-f]{40}")
PATH_PART = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*")


class CodeReviewError(Exception):
    def __init__(self, message: str, status: int = 503):
        super().__init__(message)
        self.status = status


class ReviewStopRequested(Exception):
    pass


class ReviewCleanupError(CodeReviewError):
    pass


@dataclass(frozen=True)
class ReviewTarget:
    project: str
    iid: int | None
    title: str
    url: str
    clone_url: str
    base_sha: str
    head_sha: str


@dataclass(frozen=True)
class GitLabTarget:
    base_url: str
    projects: list[str] | None


def https_url(value: str):
    try:
        raw = value.strip()
        if any(ord(c) < 33 for c in raw) or "\\" in raw:
            raise ValueError
        url = urlsplit(raw)
        if url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None:
            raise ValueError
        return url, (url.hostname.lower(), url.port or 443)
    except ValueError:
        raise CodeReviewError("请输入有效的 HTTPS GitLab 地址", 422) from None


def normalize_base_url(base_url: str) -> str:
    if not base_url.strip():
        return ""
    url, _ = https_url(base_url)
    path = url.path.rstrip("/")
    if url.query or url.fragment or (path and not valid_namespace(path[1:])):
        raise CodeReviewError("GitLab 实例地址应填写站点首页，例如 https://gitlab.example.com", 422)
    netloc = url.netloc.lower().removesuffix(":443")
    return urlunsplit(("https", netloc, path, "", ""))


def normalize_projects(projects: list[str]) -> list[str]:
    rules = list(dict.fromkeys(item.strip().lower() for item in projects if item.strip()))
    if any(not valid_namespace(item.removesuffix("/*"), group=item.endswith("/*")) for item in rules):
        raise CodeReviewError("请填写项目路径 group/project 或群组范围 group/*", 422)
    return rules


def gitlab_defaults() -> GitLabTarget:
    return GitLabTarget(
        normalize_base_url(settings.code_review_gitlab_default_url),
        normalize_projects(re.split(r"[,\r\n]+", settings.code_review_gitlab_default_projects)),
    )


def effective_gitlab_target(value: dict, *, defaults: GitLabTarget | None = None) -> GitLabTarget:
    default = defaults if defaults is not None else gitlab_defaults()
    base_url = normalize_base_url(value.get("base_url") or "") or default.base_url
    projects = value.get("projects") or []
    if value.get("allow_token_projects") is True:
        return GitLabTarget(base_url, None)
    return GitLabTarget(base_url, projects or (default.projects if base_url == default.base_url else []))


def bound_gitlab_token(value: dict, base_url: str) -> str:
    if not base_url:
        raise CodeReviewError("请先配置 GitLab 实例地址或平台默认地址")
    encrypted = value.get("token_encrypted")
    if not encrypted:
        raise CodeReviewError("请先在项目配置中设置 GitLab 访问令牌")
    bound_url = normalize_base_url(value.get("token_base_url") or value.get("base_url") or "")
    if bound_url != base_url:
        raise CodeReviewError("GitLab 实例地址已变更，请重新填写访问令牌")
    return encrypted


def gitlab_review_config(value: dict) -> tuple[GitLabTarget, str]:
    target = effective_gitlab_target(value)
    encrypted = bound_gitlab_token(value, target.base_url)
    if target.projects == []:
        raise CodeReviewError("当前 GitLab 实例没有默认项目范围，请在项目配置中设置审查范围")
    return target, encrypted


def valid_namespace(path: str, *, group: bool = True) -> bool:
    parts = path.split("/")
    return len(path) <= 255 and (group or len(parts) > 1) and all(PATH_PART.fullmatch(part) for part in parts)


def parse_mr_path(path: str) -> tuple[str, int]:
    path = unquote(path).rstrip("/")
    match = re.fullmatch(r"(.+)/-/merge_requests/([1-9][0-9]{0,9})(?:/(?:diffs|commits|pipelines|changes))?", path)
    if not match or not valid_namespace(match[1], group=False) or int(match[2]) > 2147483647:
        raise CodeReviewError("请输入 GitLab Merge Request 链接", 422)
    return match[1], int(match[2])


def parse_mr_link(value: str) -> tuple[str, int, str]:
    target, _ = https_url(value)
    project, iid = parse_mr_path(target.path.removeprefix("/"))
    path = f"/{quote(project, safe='/')}/-/merge_requests/{iid}"
    return project, iid, urlunsplit(("https", target.netloc.lower(), path, "", ""))


def instance_path(value: str, base_url: str) -> str:
    target, origin = https_url(value)
    base, base_origin = https_url(base_url)
    prefix = base.path.rstrip("/") + "/"
    if origin != base_origin or not target.path.startswith(prefix):
        raise CodeReviewError("链接必须属于已配置的 GitLab 实例", 422)
    return target.path[len(prefix):]


def project_allowed(project: str, rules: list[str] | None) -> bool:
    return rules is None or any(
        project.lower().startswith(rule[:-1]) if rule.endswith("/*") else project.lower() == rule
        for rule in rules
    )


def check_project(project: str, rules: list[str] | None) -> None:
    if not project_allowed(project, rules):
        raise CodeReviewError("该 GitLab 项目尚未开放代码审查，请联系管理员", 403)


def target_from_url(value: str, base_url: str, rules: list[str] | None) -> tuple[str, int]:
    project, iid = parse_mr_path(instance_path(value, base_url))
    check_project(project, rules)
    return project, iid


async def gitlab_get(base_url: str, token: str, path: str, *, params: dict | None = None,
                     not_found: str = "") -> dict:
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.get(f"{base_url}/api/v4/{path}", headers={"PRIVATE-TOKEN": token}, params=params)
        if response.status_code in (401, 403):
            raise CodeReviewError("GitLab 拒绝访问，请检查令牌、读取权限和有效期", 424)
        if response.status_code == 404:
            if not_found:
                raise CodeReviewError(not_found, 404)
            raise CodeReviewError("GitLab 未找到项目或 MR，请检查路径和访问权限", 424)
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            raise CodeReviewError("GitLab 返回的数据格式无效", 424)
        return result
    except (httpx.HTTPError, ValueError):
        raise CodeReviewError("无法读取 GitLab API，请检查实例地址和网络连接", 424) from None


async def resolve_merge_request(value: str, base_url: str, rules: list[str] | None, token: str) -> ReviewTarget:
    project, iid = target_from_url(value, base_url, rules)
    data = await gitlab_get(base_url, token, f"projects/{quote(project, safe='')}/merge_requests/{iid}")
    refs = data.get("diff_refs") or {}
    base_sha = refs.get("base_sha") if isinstance(refs, dict) else None
    head_sha = refs.get("head_sha") if isinstance(refs, dict) else None
    if not all(isinstance(sha, str) and SHA.fullmatch(sha) for sha in (base_sha, head_sha)):
        raise CodeReviewError("GitLab 尚未准备好该 MR 的差异，请稍后重试", 409)
    project_url = f"{base_url}/{quote(project, safe='/')}"
    title = str(data.get("title") or f"MR !{iid}")[:255]
    return ReviewTarget(project, iid, title, f"{project_url}/-/merge_requests/{iid}", f"{project_url}.git", base_sha, head_sha)
