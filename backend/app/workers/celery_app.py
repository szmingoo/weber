import logging
from datetime import datetime, timezone

from celery import Celery
from kombu.exceptions import OperationalError

from app.config import settings

logger = logging.getLogger(__name__)
BUSINESS_AI_QUEUE = settings.business_ai_queue
CODE_REVIEW_QUEUE = settings.code_review_queue or BUSINESS_AI_QUEUE

celery_app = Celery("autotest", broker=settings.celery_broker_url, backend=settings.redis_url)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="Asia/Shanghai",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    worker_concurrency=max(1, int(settings.celery_worker_concurrency)),
    broker_connection_retry_on_startup=True,
    worker_mingle=False,
    worker_gossip=False,
    worker_enable_remote_control=False,
    worker_cancel_long_running_tasks_on_connection_loss=True,
    broker_transport_options={
        "heartbeat": 120,
        "blocked_connection_timeout": 300,
    },
    # worker 进程每个 batch 任务多耗时，定期重启子进程防内存泄漏
    worker_max_tasks_per_child=100,
    imports=(
        "app.workers.api_cases",
        "app.workers.integration",
        "app.workers.requirement_reviews",
        "app.workers.code_reviews",
        "app.workers.code_scans",
        "app.workers.design_comparison",
        "app.workers.functional_testing",
        "app.workers.business_automation",
        "app.workers.exploratory_testing",
        "app.workers.security_testing",
        "app.workers.schedules",
    ),
    beat_scheduler="app.workers.beat_scheduler:DatabaseScheduler",
    beat_schedule={},
    task_routes={
        "run_scheduled_task": {"queue": "scheduled"},
        "functional_test_job": {"queue": BUSINESS_AI_QUEUE},
        "business_automation_job": {"queue": BUSINESS_AI_QUEUE},
        "business_automation_live": {"queue": BUSINESS_AI_QUEUE},
        "exploratory_test_job": {"queue": "exploratory_testing"},
        "security_testing_job": {"queue": BUSINESS_AI_QUEUE},
        "review_requirements_job": {"queue": BUSINESS_AI_QUEUE},
        "review_gitlab_job": {"queue": CODE_REVIEW_QUEUE},
        "scan_gitlab_job": {"queue": CODE_REVIEW_QUEUE},
        "design_comparison_job": {"queue": BUSINESS_AI_QUEUE},
    },
)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _drop_broker_connections(task) -> None:
    """Discard sockets left open until the broker resets them, then drop the closed pool."""
    try:
        from kombu import pools
        pools.reset()
    except Exception:
        logger.debug("kombu pool reset failed", exc_info=True)
    # pools.reset() closes the pool object Celery still caches. Clear it or the next publish
    # raises "Acquire on closed pool" and every later retry fails the same way.
    task.app.amqp._producer_pool = None


def publish_task(task, args, queue: str = "celery", *, argsrepr: str | None = None) -> None:
    """Publish once, and again on a fresh connection if the idle broker socket was reset."""
    def send():
        options = {"argsrepr": argsrepr} if argsrepr is not None else {}
        task.apply_async(args=list(args), queue=queue, retry=False, **options)

    try:
        send()
    except OperationalError:
        logger.warning("broker connection was reset; publishing the task again")
        _drop_broker_connections(task)
        send()
    except RuntimeError as exc:
        if "Acquire on closed pool" not in str(exc):
            raise
        logger.warning("broker pool was closed; publishing the task again")
        _drop_broker_connections(task)
        send()
