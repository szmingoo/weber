"""Prepare a single-commit draft and verify it in its repository at review start."""
import re
from urllib.parse import quote, unquote, urlunsplit

from app.services.code_review import (
    SHA, CodeReviewError, GitLabTarget, ReviewTarget, check_project, gitlab_get, https_url,
    instance_path, valid_namespace,
)

SHA_PREFIX = re.compile(r"[0-9a-fA-F]{7,40}")
INVALID_BRANCH_CHAR = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


def normalize_branch(value: str) -> str:
    branch = value.strip()
    if not branch:
        raise CodeReviewError("请输入 GitLab 分支名", 422)
    if (branch.startswith("-") or branch.endswith(".") or branch == "HEAD"
            or ".." in branch or "@{" in branch or INVALID_BRANCH_CHAR.search(branch)
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in branch.split("/"))):
        raise CodeReviewError("GitLab 分支名格式无效，请填写分支名称，例如 main 或 feature/login", 422)
    return branch


def repository_project(path: str) -> str:
    project = unquote(path).rstrip("/").removesuffix(".git")
    if not valid_namespace(project, group=False):
        raise CodeReviewError("请输入 GitLab 仓库首页链接或 HTTPS 克隆地址", 422)
    return project


def parse_commit_draft(repository_url: str, sha: str) -> tuple[str, str, str]:
    repo, _ = https_url(repository_url)
    project = repository_project(repo.path.removeprefix("/"))
    sha = sha.strip().lower()
    if not SHA_PREFIX.fullmatch(sha):
        raise CodeReviewError("请输入 7 至 40 位十六进制提交 SHA", 422)
    path = f"/{quote(project, safe='/')}/-/commit/{sha}"
    return project, sha, urlunsplit(("https", repo.netloc.lower(), path, "", ""))


def commit_from_url(value: str, target: GitLabTarget) -> tuple[str, str]:
    path = unquote(instance_path(value, target.base_url)).rstrip("/")
    project, marker, sha = path.rpartition("/-/commit/")
    if not marker or not valid_namespace(project, group=False) or not SHA_PREFIX.fullmatch(sha):
        raise CodeReviewError("审查记录中的仓库或提交 SHA 无效", 422)
    check_project(project, target.projects)
    return project, sha.lower()


async def branch_head(repository: str, target: GitLabTarget, token: str, branch: str) -> str:
    data = await gitlab_get(
        target.base_url, token, f"{repository}/branches/{quote(branch, safe='')}",
        not_found=f"无法找到分支 {branch}，请核对分支名称和仓库读取权限",
    )
    commit = data.get("commit")
    sha = commit.get("id") if isinstance(commit, dict) else None
    if data.get("name") != branch or not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise CodeReviewError("GitLab 返回的分支信息不完整", 424)
    return sha


async def resolve_commit(value: str, target: GitLabTarget, token: str, *, branch: str | None = None) -> ReviewTarget:
    project, requested = commit_from_url(value, target)
    repository = f"projects/{quote(project, safe='')}/repository"
    tip = await branch_head(repository, target, token, branch) if branch is not None else None
    missing = f"无法在仓库 {project} 中确认提交 {requested}，请核对仓库地址、完整 SHA 和读取权限"
    data = await gitlab_get(
        target.base_url, token, f"{repository}/commits/{requested}", params={"stats": "false"}, not_found=missing,
    )
    sha = data.get("id")
    parents = data.get("parent_ids")
    if (not isinstance(sha, str) or not SHA.fullmatch(sha) or not isinstance(parents, list)
            or not all(isinstance(p, str) and SHA.fullmatch(p) for p in parents)):
        raise CodeReviewError("GitLab 返回的提交信息不完整", 424)
    # GitLab's endpoint accepts branch and tag names as well as commit IDs.
    if not sha.startswith(requested):
        raise CodeReviewError(missing, 404)
    if tip is not None and sha != tip:
        outside_branch = f"提交 {requested} 不在分支 {branch} 的历史中"
        common = await gitlab_get(
            target.base_url, token, f"{repository}/merge_base",
            params={"refs[]": [sha, tip]}, not_found=outside_branch,
        )
        if common.get("id") != sha:
            raise CodeReviewError(outside_branch, 404)
    repo = f"{target.base_url}/{quote(project, safe='/')}"
    return ReviewTarget(project, None, str(data.get("title") or sha[:8])[:255], f"{repo}/-/commit/{sha}",
                        f"{repo}.git", parents[0] if parents else "", sha)
