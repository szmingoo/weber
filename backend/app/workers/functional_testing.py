from app.workers.celery_app import celery_app


@celery_app.task(name="functional_test_job", autoretry_for=())
def functional_test_job(job_id: int):
    from app.functional_testing.runner import execute_job
    execute_job(job_id)
