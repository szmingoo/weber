"""Project GitLab settings and user-owned review history."""
import asyncio
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import settings
from app.database import get_db
from app.models import CodeReview, PlatformAppSetting, PlatformRoleModuleVisibility, PlatformUser
from app.routers.settings import require_admin
from app.services.code_review import (
    ACTIVE_STATES, GITLAB_KEY, REVIEW_MODULE, CodeReviewError, GitLabTarget, bound_gitlab_token,
    effective_gitlab_target, gitlab_defaults, gitlab_get, gitlab_review_config, normalize_base_url,
    normalize_projects, parse_mr_link, resolve_merge_request,
)
from app.services.platform_modules import has_module
from app.services.code_review_commits import normalize_branch, parse_commit_draft, resolve_commit
from app.services.platform_runtime_settings import decrypt_secret, encrypt_secret, read_review_model, read_setting, write_setting
from app.services.schedule_timing import shanghai_now


router = APIRouter(prefix="/api/code-reviews", tags=["code-reviews"])
settings_router = APIRouter(prefix="/api/project-config/gitlab", tags=["project-config"],
                            dependencies=[Depends(require_admin)])


class GitLabConfigIn(BaseModel):
    base_url: str = Field(default="", max_length=500)
    projects: list[str] = Field(default_factory=list, max_length=50)
    allow_token_projects: bool = False
    access_token: SecretStr | None = None
    clear_token: bool = False


class MergeRequestIn(BaseModel):
    mode: Literal["mr"] = "mr"
    mr_url: str = Field(min_length=1, max_length=1024)


class CommitIn(BaseModel):
    mode: Literal["commit"]
    repository_url: str = Field(min_length=1, max_length=1024)
    branch: str = Field(min_length=1, max_length=255)
    sha: str = Field(min_length=1, max_length=40)


async def module_owner(request: Request, db: AsyncSession, module: str, label: str) -> str:
    if not settings.auth_enabled:
        raise HTTPException(403, f"{label}需要启用平台登录")
    session = current_user(request)
    if session is None:
        raise HTTPException(401, "未登录或登录已过期")
    account = await db.scalar(select(PlatformUser).where(
        func.lower(PlatformUser.username) == str(session["sub"]).lower(),
        PlatformUser.auth_version == session["ver"],
    ))
    if account is None:
        raise HTTPException(401, "未登录或登录已过期")
    if account.role != "admin":
        visibility = await db.get(PlatformRoleModuleVisibility, account.role)
        if visibility is None or not has_module(visibility.modules, module):
            raise HTTPException(403, f"没有{label}模块的访问权限")
    return f"user:{account.id}"


async def require_reviewer(request: Request, db: AsyncSession = Depends(get_db)) -> str:
    return await module_owner(request, db, REVIEW_MODULE, "代码审查")


def public_gitlab(value: dict) -> dict:
    try:
        defaults = gitlab_defaults()
        target = effective_gitlab_target(value, defaults=defaults)
    except CodeReviewError as exc:
        raise HTTPException(503, str(exc)) from None
    return {
        "base_url": value.get("base_url", ""),
        "projects": value.get("projects", []),
        "allow_token_projects": value.get("allow_token_projects") is True,
        "default_base_url": defaults.base_url,
        "default_projects": defaults.projects,
        "effective_base_url": target.base_url,
        "effective_projects": target.projects,
        "token_configured": bool(value.get("token_encrypted")),
    }


def validated_config(payload: GitLabConfigIn) -> tuple[dict, str]:
    try:
        base_url = normalize_base_url(payload.base_url)
        projects = normalize_projects(payload.projects)
    except CodeReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    if projects and payload.allow_token_projects:
        raise HTTPException(422, "请清空项目范围后再允许令牌可访问的所有项目")
    token = payload.access_token.get_secret_value().strip() if payload.access_token else ""
    if len(token) > 512 or any(ord(char) < 33 or ord(char) > 126 for char in token):
        raise HTTPException(422, "GitLab 访问令牌格式无效")
    if token and payload.clear_token:
        raise HTTPException(422, "请勿同时填写和清除访问令牌")
    return {"base_url": base_url, "projects": projects, "allow_token_projects": payload.allow_token_projects}, token


async def read_token(encrypted: str) -> str:
    try:
        return await asyncio.to_thread(decrypt_secret, encrypted)
    except (RuntimeError, SQLAlchemyError):
        raise HTTPException(503, "无法读取 GitLab 令牌，请联系管理员检查加密配置") from None


@settings_router.get("")
async def get_gitlab(response: Response, db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return public_gitlab(await read_setting(db, GITLAB_KEY))


@settings_router.get("/secret")
async def reveal_gitlab_token(response: Response, db: AsyncSession = Depends(get_db)):
    value = await read_setting(db, GITLAB_KEY)
    await db.rollback()
    encrypted = value.get("token_encrypted")
    if not encrypted:
        raise HTTPException(404, "未配置 GitLab 访问令牌")
    response.headers["Cache-Control"] = "no-store"
    return {"secret": await read_token(encrypted)}


@settings_router.put("")
async def save_gitlab(payload: GitLabConfigIn, response: Response, db: AsyncSession = Depends(get_db)):
    value, token = validated_config(payload)
    try:
        target = effective_gitlab_target(value)
        if token and not target.base_url:
            raise CodeReviewError("请先配置 GitLab 实例地址或平台默认地址", 422)
        new_secret = await asyncio.to_thread(encrypt_secret, token) if token else None
        row = await db.get(PlatformAppSetting, GITLAB_KEY, with_for_update=True)
        previous = row.value if row else {}
        encrypted = None if payload.clear_token else new_secret or previous.get("token_encrypted")
        if encrypted and not new_secret:
            bound_gitlab_token(previous, target.base_url)
        value.update(token_encrypted=encrypted, token_base_url=target.base_url if encrypted else "")
        await write_setting(db, GITLAB_KEY, value)
        await db.commit()
    except CodeReviewError as exc:
        raise HTTPException(422, str(exc)) from None
    except IntegrityError:
        raise HTTPException(409, "GitLab 配置已被更新，请刷新后重试") from None
    except (RuntimeError, SQLAlchemyError):
        raise HTTPException(503, "无法加密保存 GitLab 配置") from None
    response.headers["Cache-Control"] = "no-store"
    return public_gitlab(value)


@settings_router.post("/test")
async def test_gitlab(payload: GitLabConfigIn, db: AsyncSession = Depends(get_db)):
    value, token = validated_config(payload)
    existing = await read_setting(db, GITLAB_KEY)
    await db.rollback()
    try:
        target = effective_gitlab_target(value)
        if not target.base_url:
            raise CodeReviewError("请先配置 GitLab 实例地址或平台默认地址", 422)
        if not token:
            if payload.clear_token:
                raise CodeReviewError("请填写要验证的 GitLab 访问令牌", 422)
            token = await read_token(bound_gitlab_token(existing, target.base_url))
        await gitlab_get(target.base_url, token, "user")
    except CodeReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"ok": True}


async def review_configuration(db: AsyncSession, value: dict) -> tuple[GitLabTarget, str]:
    config = gitlab_review_config(value)
    if not settings.code_review_image.strip():
        raise CodeReviewError("代码审查执行镜像尚未配置，请联系管理员")
    model = await read_review_model(db)
    if not model.get("model") or not model.get("base_url"):
        raise CodeReviewError("请联系管理员在基础设置中配置支持工具调用的 AI 模型")
    return config


@router.get("/capabilities")
async def capabilities(_owner: str = Depends(require_reviewer), db: AsyncSession = Depends(get_db)):
    try:
        await review_configuration(db, await read_setting(db, GITLAB_KEY))
    except CodeReviewError as exc:
        return {"ready": False, "error": str(exc)}
    return {"ready": True, "error": None}


def summary(review: CodeReview) -> dict:
    return {
        "id": review.id, "project": review.project, "mr_iid": review.mr_iid, "mr_url": review.mr_url,
        "mode": "commit" if review.mr_iid is None else "mr",
        "title": review.title, "branch": review.branch, "base_sha": review.base_sha, "head_sha": review.head_sha,
        "status": review.status, "error": review.error, "created_at": review.created_at.isoformat(),
        "finding_count": len((review.result or {}).get("findings", [])),
    }


async def expire_stale(db: AsyncSession, owner: str) -> None:
    now = shanghai_now()
    await db.execute(update(CodeReview).where(CodeReview.owner_key == owner, or_(
        (CodeReview.status == "queued") & (
            func.coalesce(CodeReview.started_at, CodeReview.created_at) < now - timedelta(minutes=30)
        ),
        CodeReview.status.in_(("pulling", "reviewing")) & (
            CodeReview.started_at < now - timedelta(seconds=settings.code_review_timeout_seconds + 180)
        ),
    )).values(status="failed", error="审查任务超时，请新建审查后重试", finished_at=now))
    await db.commit()


@router.get("")
async def list_reviews(page: int = Query(default=1, ge=1), owner: str = Depends(require_reviewer),
                       db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner)
    query = select(CodeReview).where(CodeReview.owner_key == owner)
    total = await db.scalar(select(func.count()).select_from(CodeReview).where(CodeReview.owner_key == owner))
    items = (await db.scalars(query.order_by(CodeReview.id.desc()).offset((page - 1) * 20).limit(20))).all()
    return {"items": [summary(item) for item in items], "total": total}


async def owned_review(db: AsyncSession, owner: str, review_id: int, *, lock: bool = False) -> CodeReview:
    query = select(CodeReview).where(CodeReview.id == review_id, CodeReview.owner_key == owner)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "代码审查记录不存在")
    return row


@router.get("/{review_id}")
async def get_review(review_id: int, response: Response, owner: str = Depends(require_reviewer),
                     db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner)
    row = await owned_review(db, owner, review_id)
    response.headers["Cache-Control"] = "no-store"
    return {**summary(row), "result": row.result}


@router.post("", status_code=201)
async def create_review(payload: MergeRequestIn | CommitIn, owner: str = Depends(require_reviewer),
                        db: AsyncSession = Depends(get_db)):
    branch = None
    try:
        if isinstance(payload, CommitIn):
            branch = normalize_branch(payload.branch)
            project, head, url = parse_commit_draft(payload.repository_url, payload.sha)
            iid, title = None, f"提交 {head}"
        else:
            project, iid, url = parse_mr_link(payload.mr_url)
            title, head = f"MR !{iid}", ""
    except CodeReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    row = CodeReview(
        owner_key=owner, project=project, mr_iid=iid, mr_url=url, branch=branch, title=title,
        clone_url="", base_sha="", head_sha=head, status="draft", result={}, created_at=shanghai_now(),
    )
    db.add(row)
    await db.commit()
    return {**summary(row), "result": row.result}


@router.post("/{review_id}/start", status_code=202)
async def start_review(review_id: int, owner: str = Depends(require_reviewer), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner)
    row = await owned_review(db, owner, review_id)
    initial_status = row.status
    if initial_status not in ("draft", "partial", "failed", "completed", "stopped"):
        raise HTTPException(409, "仅待审查、部分完成、已完成、已停止或失败的记录可以发起审查")
    url, is_commit, branch = row.mr_url, row.mr_iid is None, row.branch
    try:
        target, encrypted = await review_configuration(db, await read_setting(db, GITLAB_KEY))
        await db.rollback()
        token = await read_token(encrypted)
        if is_commit:
            source = await resolve_commit(url, target, token, branch=branch)
        else:
            source = await resolve_merge_request(url, target.base_url, target.projects, token)
    except CodeReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    row = await owned_review(db, owner, review_id, lock=True)
    if row.status != initial_status:
        raise HTTPException(409, "审查状态已更新，请刷新列表")
    if initial_status != "draft":
        row = CodeReview(owner_key=owner, branch=branch, created_at=shanghai_now(), result={})
        db.add(row)
    row.project, row.mr_iid, row.mr_url = source.project, source.iid, source.url
    row.clone_url, row.title = source.clone_url, source.title
    row.base_sha, row.head_sha = source.base_sha, source.head_sha
    row.status, row.started_at = "queued", shanghai_now()
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "已有代码审查任务在运行，请等待完成") from None
    from app.workers.celery_app import CODE_REVIEW_QUEUE, publish_task
    from app.workers.code_reviews import review_gitlab_job

    try:
        await asyncio.to_thread(publish_task, review_gitlab_job, [row.id], CODE_REVIEW_QUEUE)
    except Exception:
        updated = await db.execute(update(CodeReview).where(CodeReview.id == row.id, CodeReview.status == "queued")
                                   .values(status="failed", error="无法提交代码审查任务", finished_at=shanghai_now()))
        await db.commit()
        if updated.rowcount:
            raise HTTPException(503, "无法提交代码审查任务，请检查执行服务") from None
        await db.refresh(row)
    return {**summary(row), "result": row.result}


@router.post("/{review_id}/stop")
async def stop_review(review_id: int, owner: str = Depends(require_reviewer), db: AsyncSession = Depends(get_db)):
    row = await owned_review(db, owner, review_id, lock=True)
    if row.status in ("stopping", "stopped"):
        return summary(row)
    if row.status not in ACTIVE_STATES:
        raise HTTPException(409, "仅排队中或运行中的审查可以停止")
    if row.status == "queued":
        row.status, row.finished_at = "stopped", shanghai_now()
    else:
        row.status = "stopping"
    await db.commit()
    return summary(row)


@router.delete("/{review_id}", status_code=204)
async def delete_review(review_id: int, owner: str = Depends(require_reviewer), db: AsyncSession = Depends(get_db)):
    await expire_stale(db, owner)
    row = await owned_review(db, owner, review_id, lock=True)
    if row.status in ACTIVE_STATES:
        raise HTTPException(409, "审查任务仍在运行，请等待完成后删除")
    await db.delete(row)
    await db.commit()
