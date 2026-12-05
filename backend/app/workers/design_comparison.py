from app.workers.celery_app import celery_app


@celery_app.task(name="design_comparison_job", autoretry_for=())
def design_comparison_job(comparison_id: int, operation_id: str | None = None):
    from app.services.design_comparison_runner import execute_comparison
    execute_comparison(comparison_id, operation_id)
