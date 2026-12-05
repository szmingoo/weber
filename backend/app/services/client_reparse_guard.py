from datetime import timedelta

from sqlalchemy import and_, or_, select, text, update

from app.models import ClientReparseItem, ClientReparseRun
from app.services.schedule_timing import shanghai_now

ACTIVE = ("queued", "running")
GATE = 87423019
BUSY = "重解析及 JSON 准备正在进行，请完成后再开始对比"


def expire_stale(db):
    now = shanghai_now()
    stale = db.scalars(select(ClientReparseRun).where(
        ((ClientReparseRun.status == "running") & (ClientReparseRun.heartbeat_at < now - timedelta(minutes=5))) |
        ((ClientReparseRun.status == "queued") & (ClientReparseRun.created_at < now - timedelta(minutes=30)))
    ).with_for_update()).all()
    for run in stale:
        run.status, run.finished_at, run.source_configs = "failed", now, []
        run.error = "执行服务中断或排队超时；请先核实未完成文件的删除和入库结果，避免重复操作"
        db.execute(update(ClientReparseItem).where(ClientReparseItem.run_id == run.id,
            ClientReparseItem.status.in_(["pending", "deleting", "uploading", "confirming"]))
            .values(status="failed", error=run.error, finished_at=now))


def compare_gate(db):
    """Acquire before task/schedule row locks; the same gate protects run creation."""
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": GATE})
    return db.scalar(select(ClientReparseRun.id).where(ClientReparseRun.status.in_(ACTIVE)).limit(1)) is None


async def compare_gate_async(db):
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": GATE})
    return await db.scalar(select(ClientReparseRun.id).where(ClientReparseRun.status.in_(ACTIVE)).limit(1)) is None


def reparse_gate(db, task_id=None, data_name=None):
    """Serialize admission only; different single-task runs may execute concurrently."""
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": GATE})
    query = select(ClientReparseRun.id).where(ClientReparseRun.status.in_(ACTIVE))
    if task_id is not None:
        query = query.where(or_(
            and_(ClientReparseRun.task_id.is_(None), ClientReparseRun.data_name.is_(None)),
            ClientReparseRun.task_id == task_id,
            ClientReparseRun.data_name == data_name,
        ))
    return db.scalar(query.limit(1)) is None
