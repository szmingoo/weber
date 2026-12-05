from typing import Literal
from urllib.parse import quote, urlunsplit

from app.services.code_review import CodeReviewError, GitLabTarget, check_project, https_url, instance_path
from app.services.code_review_commits import repository_project

ScanKind = Literal["security", "performance"]
SCAN_LABELS = {"security": "安全检查", "performance": "性能检查"}
ACTIVE = ("queued", "pulling", "scanning", "cleaning")


def repository_draft(url: str) -> str:
    parsed, _ = https_url(url)
    if parsed.query or parsed.fragment:
        raise CodeReviewError("请输入 GitLab 仓库首页或 HTTPS 克隆地址", 422)
    path = repository_project(parsed.path.removeprefix("/"))
    return urlunsplit(("https", parsed.netloc.lower().removesuffix(":443"), "/" + quote(path, safe="/"), "", ""))


def scan_repository(url: str, target: GitLabTarget) -> tuple[str, str]:
    project = repository_project(instance_path(url, target.base_url))
    check_project(project, target.projects)
    return project, f"{target.base_url}/{quote(project, safe='/')}"
