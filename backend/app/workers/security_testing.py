from app.workers.celery_app import celery_app


@celery_app.task(name="security_testing_job", autoretry_for=(), time_limit=28800, soft_time_limit=28740)
def security_testing_job(run_id: int):
    from app.security_testing.runner import execute
    execute(run_id)
