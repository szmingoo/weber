from app.workers.celery_app import celery_app


@celery_app.task(name="business_automation_job", autoretry_for=())
def business_automation_job(run_id: int, cookies=None):
    from app.business_automation.runner import execute_run
    execute_run(run_id, cookies)


@celery_app.task(name="weak_network_job", autoretry_for=())
def weak_network_job(run_id: int, cookies=None):
    from app.business_automation.runner import execute_run
    execute_run(run_id, cookies)


@celery_app.task(name="business_automation_live", autoretry_for=(), time_limit=1800, soft_time_limit=1740)
def business_automation_live(case_id: int, url: str = "", cookies=None, session: str = ""):
    from app.business_automation.live import run_live
    run_live(case_id, url, cookies, session)


