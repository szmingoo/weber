from __future__ import annotations

import logging
import time
from datetime import timedelta

from celery.beat import Scheduler
from celery.schedules import crontab
from celery.schedules import schedule as interval_schedule
from sqlalchemy import select

from app.config import settings
from app.database import SyncSessionLocal
from app.models import ScheduledTask
from app.services.schedule_timing import (
    as_shanghai,
    beat_entry_name,
    celery_schedule_for,
    now_shanghai,
    schedule_clock,
)

logger = logging.getLogger(__name__)


class DatabaseScheduler(Scheduler):
    """Load enabled scheduled_tasks as Celery crontab/interval entries."""

    refresh_interval = 15.0

    def __init__(self, *args, **kwargs):
        self._last_refresh = 0.0
        super().__init__(*args, **kwargs)

    def setup_schedule(self):
        self.install_default_entries(self.schedule)
        self.merge_inplace(self._entries())
        self._last_refresh = time.monotonic()
        logger.info("database beat schedule: %s", ", ".join(sorted(self.schedule)) or "(empty)")

    def merge_inplace(self, b):
        current = set(self.schedule)
        patched = {}
        for name, spec in b.items():
            entry = dict(spec)
            if name in current:
                entry.pop("last_run_at", None)
            patched[name] = entry
        return super().merge_inplace(patched)

    def tick(self, *args, **kwargs):
        now = time.monotonic()
        if now - self._last_refresh >= self.refresh_interval:
            try:
                self.merge_inplace(self._entries())
            except Exception:
                logger.exception("failed to refresh beat schedule from database")
            self._last_refresh = now
        return super().tick(*args, **kwargs)

    def _entries(self) -> dict:
        entries: dict = {
            # 只清过期执行 JSON。目录在录入和执行时拉取，这里不再打线上/线下接口。
            "purge-stale-execution-json": {
                "task": "purge_stale_execution_json",
                "schedule": interval_schedule(run_every=timedelta(seconds=600)),
                "options": {"expires": 599},
            },
            "close-stale-executions": {
                "task": "close_stale_executions",
                "schedule": interval_schedule(run_every=timedelta(seconds=60)),
                "options": {"expires": 59},
            },
            # 每日兜底回收接口测试上传文件（staging 临时文件 + 无引用孤儿）
            "recycle-api-test-uploads": {
                "task": "recycle_api_test_uploads",
                "schedule": crontab(hour=3, minute=17, nowfun=now_shanghai),
                "options": {"expires": 3600},
            },
        }
        with SyncSessionLocal() as db:
            rows = db.execute(
                select(ScheduledTask)
                .where(ScheduledTask.enabled.is_(True), ScheduledTask.delete.is_(False))
                .order_by(ScheduledTask.id.asc())
            ).scalars().all()
            for row in rows:
                sched = celery_schedule_for(row)
                if sched is None:
                    continue
                last = schedule_clock(row)
                entries[beat_entry_name(row)] = {
                    "task": "run_scheduled_task",
                    "schedule": sched,
                    "args": (row.id,),
                    "options": {
                        "expires": settings.scheduled_task_expires_seconds,
                        "queue": "scheduled",
                    },
                    "last_run_at": as_shanghai(last) if last is not None else None,
                }
        return entries
