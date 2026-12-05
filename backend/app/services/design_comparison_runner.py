import logging
import threading

from sqlalchemy import update

from app.database import SyncSessionLocal
from app.models import DesignComparison
from app.services.design_comparison import (ComparisonError, artifact_dir, compare_images, comparison_model,
                                           fetch_figma_design, parse_figma_url)
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)


def execute_comparison(comparison_id: int, operation_id: str | None = None):
    with SyncSessionLocal() as db:
        row = db.get(DesignComparison, comparison_id)
        automated = row is not None and bool(row.automation)
        staged = automated and row.automation.get("workflow") == "manual"
    if staged:
        from app.services.design_workflow import execute_workflow
        execute_workflow(comparison_id, operation_id)
        return
    if automated:
        from app.services.design_automation import execute_automation
        execute_automation(comparison_id)
        return
    with SyncSessionLocal() as db:
        claimed = db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "queued")
                             .values(status="running", progress="正在读取 Figma 画板", heartbeat_at=shanghai_now())).rowcount
        db.commit()
        if not claimed:
            return
        row = db.get(DesignComparison, comparison_id)
        target, directory, actual = parse_figma_url(row.figma_url), artifact_dir(row.artifact_key), dict(row.screenshot)
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(10):
            try:
                with SyncSessionLocal() as db:
                    db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "running")
                               .values(heartbeat_at=shanghai_now()))
                    db.commit()
            except Exception:
                logger.exception("Design comparison heartbeat failed")

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        config, key = comparison_model()
        design_image, design = fetch_figma_design(target)
        (directory / "design.png").write_bytes(design_image)
        with SyncSessionLocal() as db:
            db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "running")
                       .values(design=design, model_name=str(config["model"]), progress="正在分析布局与组件差异", heartbeat_at=shanghai_now()))
            db.commit()
        result = compare_images(design_image, (directory / "screenshot.png").read_bytes(), design, actual, config, key)
        with SyncSessionLocal() as db:
            db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "running")
                       .values(status="completed", progress="报告已生成", result=result, finished_at=shanghai_now(), heartbeat_at=shanghai_now()))
            db.commit()
    except Exception as exc:
        if not isinstance(exc, ComparisonError):
            logger.exception("Design comparison %s failed", comparison_id)
        with SyncSessionLocal() as db:
            db.execute(update(DesignComparison).where(DesignComparison.id == comparison_id, DesignComparison.status == "running")
                       .values(status="failed", progress="对比失败", error=str(exc) if isinstance(exc, ComparisonError) else "对比执行失败，请检查执行服务后重试",
                               finished_at=shanghai_now(), heartbeat_at=shanghai_now()))
            db.commit()
    finally:
        stop.set()
        thread.join(timeout=1)
