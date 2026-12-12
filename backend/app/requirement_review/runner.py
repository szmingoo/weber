import copy
import logging
import threading

from sqlalchemy import update

from app.business_prompts import PromptError
from app.database import SyncSessionLocal
from app.models import RequirementReview
from app.requirement_review.ai import ReviewError, model_configuration, review_requirements
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)


def execute_review(review_id: int):
    with SyncSessionLocal() as db:
        claimed = db.execute(update(RequirementReview).where(RequirementReview.id == review_id, RequirementReview.status == "queued")
                             .values(status="running", started_at=shanghai_now(), heartbeat_at=shanghai_now())).rowcount
        db.commit()
        if not claimed:
            return
        row = db.get(RequirementReview, review_id)
        description, sources = row.description, copy.deepcopy(row.sources)
        images = copy.deepcopy(row.images or [])
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(10):
            try:
                with SyncSessionLocal() as db:
                    db.execute(update(RequirementReview).where(RequirementReview.id == review_id, RequirementReview.status == "running").values(heartbeat_at=shanghai_now()))
                    db.commit()
            except Exception:
                logger.exception("requirement review heartbeat failed")

    def cancelled():
        with SyncSessionLocal() as db:
            current = db.get(RequirementReview, review_id)
            return current is None or current.status != "running" or current.cancel_requested

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        result, error, model_name = {}, None, ""
        if cancelled():
            status = "cancelled"
        else:
            config, key = model_configuration(requires_vision=bool(images))
            model_name = str(config["model"])
            with SyncSessionLocal() as db:
                db.execute(update(RequirementReview).where(RequirementReview.id == review_id).values(model_name=model_name))
                db.commit()
            result = review_requirements(description, sources, config, key, images)
            status = "cancelled" if cancelled() else "completed"
        with SyncSessionLocal() as db:
            db.execute(update(RequirementReview).where(RequirementReview.id == review_id, RequirementReview.status == "running").values(
                status=status, result=result if status == "completed" else {}, error=error,
                model_name=model_name, finished_at=shanghai_now(), heartbeat_at=shanghai_now()))
            db.commit()
    except Exception as exc:
        if not isinstance(exc, (ReviewError, PromptError)):
            logger.exception("requirement review failed: %s", review_id)
        with SyncSessionLocal() as db:
            row = db.get(RequirementReview, review_id)
            if row is not None and row.status == "running":
                row.status = "cancelled" if row.cancel_requested else "failed"
                row.error = None if row.cancel_requested else str(exc) if isinstance(exc, (ReviewError, PromptError)) else "评审执行失败，请稍后重试"
                row.finished_at = shanghai_now()
                db.commit()
    finally:
        stop.set(); thread.join(timeout=1)
