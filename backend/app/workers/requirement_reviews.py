from app.workers.celery_app import celery_app


@celery_app.task(name="review_requirements_job", autoretry_for=())
def review_requirements_job(review_id: int):
    from app.requirement_review.runner import execute_review
    execute_review(review_id)
