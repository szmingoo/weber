from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from celery.schedules import crontab
from celery.schedules import schedule as interval_schedule

from app.models import ScheduledTask, ScheduleType

SHANGHAI = ZoneInfo("Asia/Shanghai")


def shanghai_now() -> datetime:
    return datetime.now(SHANGHAI).replace(tzinfo=None)


def as_shanghai(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI)
    return dt.astimezone(SHANGHAI)


def now_shanghai() -> datetime:
    """上海时区当前时间（供 beat 的 nowfun 使用）。"""
    return datetime.now(SHANGHAI)


# 兼容旧引用
_now_shanghai = now_shanghai


def celery_dow(python_weekday: int) -> int:
    """Python Monday=0 → cron/Celery Sunday=0."""
    return (int(python_weekday) + 1) % 7


def celery_schedule_for(row: ScheduledTask):
    if row.schedule_type == ScheduleType.INTERVAL:
        hours = int(row.interval_hours or 0)
        if hours <= 0:
            return None
        return interval_schedule(run_every=timedelta(hours=hours), nowfun=_now_shanghai)
    hour = row.hour if row.hour is not None else 0
    minute = row.minute if row.minute is not None else 0
    if row.schedule_type == ScheduleType.WEEKLY:
        if row.weekday is None:
            return None
        return crontab(
            minute=minute,
            hour=hour,
            day_of_week=celery_dow(row.weekday),
            nowfun=_now_shanghai,
        )
    if row.schedule_type == ScheduleType.DAILY:
        return crontab(minute=minute, hour=hour, nowfun=_now_shanghai)
    return None


def schedule_clock(row: ScheduledTask) -> datetime | None:
    return row.last_run_at or row.schedule_anchor_at or row.created_at


def beat_entry_name(row: ScheduledTask) -> str:
    anchor = row.schedule_anchor_at
    if anchor is None:
        return f"run-schedule-{row.id}"
    return f"run-schedule-{row.id}-{anchor.strftime('%Y%m%d%H%M%S')}"


def timing_signature(
    schedule_type: ScheduleType | str | None,
    hour: int | None,
    minute: int | None,
    weekday: int | None,
    interval_hours: int | None,
) -> tuple:
    kind = schedule_type.value if isinstance(schedule_type, ScheduleType) else str(schedule_type or "")
    if kind == ScheduleType.INTERVAL.value:
        return (ScheduleType.INTERVAL.value, int(interval_hours or 0))
    hour_i = int(hour or 0)
    minute_i = int(minute or 0)
    if kind == ScheduleType.WEEKLY.value:
        return (ScheduleType.WEEKLY.value, weekday, hour_i, minute_i)
    return (ScheduleType.DAILY.value, hour_i, minute_i)


def timing_changed(row: ScheduledTask, data: dict) -> bool:
    current = timing_signature(row.schedule_type, row.hour, row.minute, row.weekday, row.interval_hours)

    def pick(key: str, current_value):
        return data[key] if key in data else current_value

    proposed = timing_signature(
        pick("schedule_type", row.schedule_type),
        pick("hour", row.hour),
        pick("minute", row.minute),
        pick("weekday", row.weekday),
        pick("interval_hours", row.interval_hours),
    )
    return current != proposed


def next_run_at(row: ScheduledTask, now: datetime | None = None) -> datetime | None:
    now = now or shanghai_now()
    sched = celery_schedule_for(row)
    if sched is None:
        return None
    last = schedule_clock(row)
    if last is None:
        return None
    _, remaining = sched.is_due(as_shanghai(last))
    try:
        seconds = float(remaining)
    except (TypeError, ValueError):
        return None
    # 到期（due）时仍返回“下一次真正的执行时刻”，而非 now。否则当 last_run_at
    # 长期为空、时钟回退到过去的 anchor/created_at 时，next_run_at 永远等于 now，
    # 前端会一直显示“已到期/即将触发”，形成“时钟永久卡死”的假象。
    return now + timedelta(seconds=max(0.0, seconds))
