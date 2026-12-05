from app.workers.celery_app import celery_app


@celery_app.task(name="run_all_api_cases_job")
def run_all_cases_job(job_id: str) -> None:
    from app.services.api_case_jobs import execute_job

    execute_job(job_id)
