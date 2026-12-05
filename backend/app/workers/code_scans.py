import logging

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.database import SyncSessionLocal, sync_engine
from app.models import CodeScan
from app.services.code_review import CodeReviewError, GITLAB_KEY, ReviewCleanupError, gitlab_review_config
from app.services.code_review_docker import run_container, stop_container
from app.services.code_review_jobs import kubernetes_client, start_job, stop_job, wait_for_job
from app.services.code_scans import ACTIVE, scan_repository
from app.services.platform_runtime_settings import decode_model, decrypt_secret, read_setting_sync, TEXT_MODEL_KEY
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def save(scan_id, **values):
    with SyncSessionLocal.begin() as db:
        db.execute(update(CodeScan).where(CodeScan.id == scan_id, CodeScan.status.in_(ACTIVE)).values(**values))


def execute(row: CodeScan, name: str, gitlab: dict, text_model: dict, recovering: bool):
    target, encrypted = gitlab_review_config(gitlab)
    _, url = scan_repository(row.repository_url, target)
    if url != row.repository_url or not settings.code_scan_image.strip():
        raise CodeReviewError("扫描目标或执行镜像配置无效")
    token = decrypt_secret(encrypted)
    model, key = decode_model(text_model)
    if not model or not text_model.get("model") or not text_model.get("base_url"):
        raise CodeReviewError("请先在基础设置中配置文本模型")

    def scanning():
        save(row.id, status="scanning")

    if settings.code_review_executor == "docker":
        if recovering:
            stop_container(name)
        event = run_container(row, name, model, key or "no-auth", token, scanning, lambda: False)
        if event is None:
            raise CodeReviewError("扫描容器状态异常，请重新扫描")
        return event
    with kubernetes_client() as client:
        start_job(client, row, name, model, key or "no-auth", token)
        return wait_for_job(client, name, scanning, lambda: False)


def cleanup(name: str):
    try:
        if settings.code_review_executor == "docker":
            stop_container(name)
        else:
            with kubernetes_client() as client:
                stop_job(client, name)
    except CodeReviewError as exc:
        raise ReviewCleanupError(str(exc)) from None


def run_scan(scan_id):
    name = f"autotest-code-scan-{scan_id}"
    with SyncSessionLocal.begin() as db:
        row = db.scalar(select(CodeScan).where(CodeScan.id == scan_id).with_for_update())
        if row is None or row.status not in ACTIVE:
            return
        cleaning = row.status == "cleaning"
        recovering = row.status != "queued"
        if not cleaning:
            row.status = "pulling"
            row.started_at = shanghai_now()
        gitlab = read_setting_sync(db, GITLAB_KEY) or {}
        model = read_setting_sync(db, TEXT_MODEL_KEY) or {}
    report, error = row.result, row.error
    try:
        if not cleaning:
            try:
                event = execute(row, name, gitlab, model, recovering)
                report, error = event.get("result") or {}, event.get("error")
                if not error and report.get("status") not in ("completed", "partial"):
                    raise CodeReviewError("扫描容器未返回有效报告")
            except SQLAlchemyError:
                raise
            except CodeReviewError as exc:
                error = str(exc)
            except Exception:
                logger.error("Code scan %s failed", scan_id)
                error = "扫描执行失败，请检查执行器和凭证配置"
            save(scan_id, status="cleaning", result=report, error=error)
    finally:
        cleanup(name)
    save(scan_id, status=report.get("status", "failed") if not error else "failed", finished_at=shanghai_now())


@celery_app.task(name="scan_gitlab_job", reject_on_worker_lost=True,
                 autoretry_for=(SQLAlchemyError, ReviewCleanupError), retry_backoff=True, max_retries=5)
def scan_gitlab_job(scan_id: int):
    # The broker can redeliver while a worker still holds the container connection.
    # A session lock outlives the short status transactions and releases on disconnect.
    with sync_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        params = {"id": scan_id}
        if not connection.scalar(text("SELECT pg_try_advisory_lock(87307, :id)"), params):
            return
        try:
            run_scan(scan_id)
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(87307, :id)"), params)
