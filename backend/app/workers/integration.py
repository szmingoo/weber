from app.workers.celery_app import celery_app


@celery_app.task(name="run_integration_scenario", autoretry_for=())
def run_integration_scenario(run_id: int):
    from app.integration.runner import execute_run
    execute_run(run_id)
