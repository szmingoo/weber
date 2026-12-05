import logging

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.database import SyncSessionLocal
from app.models import CodeReview
from app.services.code_review import (
    ACTIVE_STATES, EXECUTING_STATES, GITLAB_KEY, CodeReviewError, ReviewCleanupError, ReviewStopRequested,
    gitlab_review_config, target_from_url,
)
from app.services.code_review_docker import run_container, stop_container
from app.services.code_review_commits import commit_from_url
from app.services.code_review_jobs import delete_job, kubernetes_client, start_job, stop_job, wait_for_job
from app.services.platform_runtime_settings import decrypt_secret, get_model_config, read_setting_sync
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def save_status(review_id: int, values: dict, states=EXECUTING_STATES) -> bool:
    with SyncSessionLocal.begin() as db:
        result = db.execute(update(CodeReview).where(CodeReview.id == review_id, CodeReview.status.in_(states)).values(**values))
        return bool(result.rowcount)


def stop_requested(review_id: int) -> bool:
    with SyncSessionLocal() as db:
        return db.scalar(select(CodeReview.status).where(CodeReview.id == review_id)) == "stopping"


def finish_stopping(review_id: int, name: str) -> None:
    try:
        if settings.code_review_executor == "docker":
            stop_container(name)
        else:
            with kubernetes_client() as client:
                stop_job(client, name)
    except CodeReviewError as exc:
        save_status(review_id, {"error": str(exc)}, ("stopping",))
        raise ReviewCleanupError(str(exc)) from None
    save_status(review_id, {"status": "stopped", "error": None, "finished_at": shanghai_now()}, ("stopping",))


def run_review(review_id: int) -> None:
    with SyncSessionLocal.begin() as db:
        row = db.scalar(select(CodeReview).where(CodeReview.id == review_id).with_for_update())
        if row is None or row.status not in ACTIVE_STATES:
            return
        if row.status == "queued":
            row.status, row.started_at = "pulling", shanghai_now()
        gitlab = read_setting_sync(db, GITLAB_KEY) or {}

    name = f"autotest-code-review-{review_id}"
    client = None
    finished = False
    def should_stop() -> bool:
        return stop_requested(review_id)

    try:
        if should_stop():
            raise ReviewStopRequested
        if not settings.code_review_image.strip():
            raise CodeReviewError("代码审查执行镜像尚未配置，请联系管理员")
        target, encrypted = gitlab_review_config(gitlab)
        if row.mr_iid is None:
            project, sha = commit_from_url(row.mr_url, target)
            if sha != row.head_sha or project != row.project or row.clone_url != f"{target.base_url}/{project}.git":
                raise CodeReviewError("记录的 GitLab 仓库或提交与审查目标不一致")
        else:
            target_from_url(row.mr_url, target.base_url, target.projects)
        try:
            token = decrypt_secret(encrypted)
            model, model_key = get_model_config(prefer_text=True)
        except (RuntimeError, SQLAlchemyError):
            raise CodeReviewError("无法读取审查凭证或模型配置，请联系管理员") from None
        if not model or not model.get("base_url") or not model.get("model"):
            raise CodeReviewError("请先配置支持工具调用的 AI 模型")
        def on_reviewing() -> None:
            save_status(review_id, {"status": "reviewing"}, ("pulling",))

        if settings.code_review_executor == "docker":
            event = run_container(row, name, model, model_key or "no-auth", token, on_reviewing, should_stop)
            if event is None:
                return
        else:
            client = kubernetes_client()
            start_job(client, row, name, model, model_key or "no-auth", token)
            event = wait_for_job(client, name, on_reviewing, should_stop)
        report = event.get("result") or {}
        error = event.get("error")
        status = report.get("status") or "failed"
        if status not in {"completed", "partial", "skipped", "failed"}:
            raise CodeReviewError("审查容器返回了无法识别的结果")
        finished = save_status(review_id, {"status": status, "result": report, "error": error, "finished_at": shanghai_now()})
    except ReviewStopRequested:
        pass
    except CodeReviewError as exc:
        finished = save_status(review_id, {"status": "failed", "error": str(exc), "finished_at": shanghai_now()})
    except SQLAlchemyError:
        raise
    except Exception:
        logger.error("Code review task %s failed unexpectedly", review_id)
        finished = save_status(review_id, {"status": "failed", "error": "代码审查执行失败，请联系管理员",
                                           "finished_at": shanghai_now()})
    finally:
        if client is not None:
            try:
                if finished:
                    delete_job(client, name)
            except CodeReviewError:
                logger.warning("Could not clean up code review execution %s", name)
            finally:
                client.close()
        if not finished and should_stop():
            finish_stopping(review_id, name)


@celery_app.task(name="review_gitlab_job", reject_on_worker_lost=True,
                 autoretry_for=(SQLAlchemyError, ReviewCleanupError), retry_backoff=True, max_retries=3)
def review_gitlab_job(review_id: int) -> None:
    run_review(review_id)
