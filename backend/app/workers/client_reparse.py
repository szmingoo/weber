from app.workers.celery_app import celery_app


@celery_app.task(name="reparse_clients_job")
def reparse_clients_job(run_id: int):
    from app.services.client_reparse import execute_run
    execute_run(run_id)
