import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import is_zipfile

import httpx
from redis.exceptions import RedisError
from sqlalchemy import update

from app.config import BACKEND_DIR, settings
from app.database import SyncSessionLocal
from app.models import ExploratoryTestRun
from app.services.exploration_login import LoginPayloadError, take_login
from app.services.schedule_timing import shanghai_now
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)
REPORT_DIR = BACKEND_DIR / "data" / "exploratory-tests"
MAX_REPORT_BYTES = 128 * 1024 * 1024
RUNNER_ERRORS = {
    "timeout": "TESTAR 启动或探索超时，可下载运行日志排查",
    "no-report": "TESTAR 未生成探索报告，可下载运行日志排查",
    "engine": "TESTAR 执行失败，可下载运行日志排查",
    "report-limit": "TESTAR 报告超过大小限制，请减少探索步数",
    "login-form": "未识别到登录表单，请填写正确的登录页网址",
    "login-origin": "登录流程跳转到其他站点，无法在同站点内完成登录",
    "login-failed": "未确认登录成功，请检查账号、密码和登录方式",
}


def runner_endpoint(path: str) -> str:
    return settings.testar_runner_url.rstrip("/") + path


def runner_headers() -> dict[str, str]:
    return {"X-Weber-Runner-Token": settings.testar_runner_token}


def _run_and_download(run_id: int, target: dict) -> str | None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with httpx.Client(timeout=httpx.Timeout(420, connect=5), trust_env=False) as client, client.stream(
            "POST", runner_endpoint("/run"), json=target, headers=runner_headers(),
        ) as response:
            if response.status_code == 409:
                return "TESTAR 执行器繁忙，请稍后重试"
            if response.status_code == 413:
                return RUNNER_ERRORS["report-limit"]
            response.raise_for_status()
            result = response.headers.get("X-TESTAR-Result", "")
            if "login" in target and result == "completed" and response.headers.get("X-TESTAR-Login") != "1":
                return "TESTAR 未确认已执行登录流程，请检查执行器版本"
            if result != "completed" and result not in RUNNER_ERRORS:
                return "TESTAR 返回了无法识别的运行结果"
            with NamedTemporaryFile(dir=REPORT_DIR, suffix=".partial", delete=False) as stream:
                temporary = Path(stream.name)
                size = 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_REPORT_BYTES:
                        return RUNNER_ERRORS["report-limit"]
                    stream.write(chunk)
            if not is_zipfile(temporary):
                return "TESTAR 返回的报告格式无效"
            temporary.replace(REPORT_DIR / f"{run_id}.zip")
            return RUNNER_ERRORS.get(result)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


@celery_app.task(name="exploratory_test_job")
def exploratory_test_job(run_id: int, login_key: str | None = None) -> None:
    with SyncSessionLocal.begin() as db:
        run = db.get(ExploratoryTestRun, run_id, with_for_update=True)
        if run is None or run.status != "queued":
            return
        run.status = "running"
        run.started_at = shanghai_now()
        target = {"url": run.url, "max_actions": run.max_actions, "max_seconds": run.max_seconds}

    try:
        if login_key:
            target["login"] = take_login(run_id, login_key)
        error = _run_and_download(run_id, target)
    except LoginPayloadError as exc:
        error = str(exc)
    except RedisError:
        error = "无法读取登录信息，请检查任务服务后重试"
    except httpx.HTTPError:
        error = "无法连接 TESTAR 执行器，请检查服务或稍后重试"
    except OSError:
        logger.exception("Could not store TESTAR report for run %s", run_id)
        error = "无法保存 TESTAR 报告"
    report = REPORT_DIR / f"{run_id}.zip"
    with SyncSessionLocal.begin() as db:
        changed = db.execute(update(ExploratoryTestRun)
            .where(ExploratoryTestRun.id == run_id, ExploratoryTestRun.status == "running")
            .values(status="failed" if error else "completed", error=error,
                    report_ready=report.is_file(), finished_at=shanghai_now())).rowcount
    if not changed:
        report.unlink(missing_ok=True)
