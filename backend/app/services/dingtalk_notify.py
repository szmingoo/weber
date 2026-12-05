"""定时巡检钉钉群通知：actionCard 无按钮三行卡片，仅定时触发的轮次推送。

模板约定（用户已定稿，勿改）：
- 三行：任务名称（超链接，点它跳转报告）/ 执行时间 / 本轮测试结果
- 标签「本轮测试结果」必须保留——机器人安全设置为自定义关键词「测试」，文案不含则 310000 拒收
- 结果口径：接口用例类=「共 N 条用例」，文件对比类（client_upload）=「共对比 N 个文件」
- 报告链接：PUBLIC_BASE_URL 配置域名 + 路由 + ?scheduleId={实际id}&target&name（动态，不写死）
- 通知失败只记日志（fire-and-forget），绝不影响巡检主流程

范围：api_cases / client_upload；云解析上传/投图/导出暂缓。
"""
from __future__ import annotations

import logging
from datetime import datetime
from urllib.parse import quote

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import CatalogRun, ScheduledTask, TaskExecution
from app.services.platform_runtime_settings import get_dingtalk_config
from app.services.schedule_catalog import schedule_label
from app.services.schedule_timing import shanghai_now

logger = logging.getLogger(__name__)

# 与前端 frontend/src/types.ts 的 SCHEDULE_REPORT_PATHS 保持一致
REPORT_PATHS = {
    "api_cases": "/schedules/apitest_report",
}
# 结果按「文件」计数的 target；其余按「用例」
FILE_TARGETS = frozenset({"client_upload"})
# 与报告页/执行记录列表同款判定：compare_json_result 中 result 为「通过」
_COMPARE_PASSED = TaskExecution.compare_json_result.contains('"result": "通过"')


def report_url(schedule_id: int, target: str, task_name: str) -> str:
    try:
        runtime_config, _ = get_dingtalk_config()
    except RuntimeError:
        logger.exception("dingtalk settings could not be decrypted")
        runtime_config = None
    base = str((runtime_config or {}).get("public_base_url") or settings.public_base_url).rstrip("/")
    path = REPORT_PATHS.get(target, REPORT_PATHS["api_cases"])
    return f"{base}{path}?scheduleId={schedule_id}&target={target}&name={quote(task_name or '')}"


def build_payload(
    *,
    task_name: str,
    target: str,
    schedule_id: int,
    ran_at: datetime,
    total: int,
    passed: int,
    failed: int,
) -> dict:
    name = f"{task_name}-定时巡检"
    url = report_url(schedule_id, target, task_name)
    if target in FILE_TARGETS:
        counts = (
            f"共对比 {total} 个文件 · "
            f'<font color="#00aa00">通过 {passed}</font> · '
            f'<font color="#ff4444">失败 {failed}</font>'
        )
    else:
        counts = (
            f"共 {total} 条用例 · "
            f'<font color="#00aa00">通过 {passed}</font> · '
            f'<font color="#ff4444">失败 {failed}</font>'
        )
    text = (
        f"**任务名称**：[{name}]({url})\n\n"
        f"**执行时间**：{ran_at:%Y-%m-%d %H:%M:%S}\n\n"
        f"**本轮测试结果**：{counts}"
    )
    return {
        "msgtype": "actionCard",
        # 无 singleTitle/singleURL：不带按钮，跳转入口只有任务名超链接
        "actionCard": {
            "title": f"{'✅' if failed == 0 else '⚠️'} {name}",
            "text": text,
        },
    }


def send_payload(payload: dict, context: dict | None = None) -> bool:
    """POST 到钉钉机器人；任何失败只记日志，不向上抛。

    返回是否真正投递成功（用于调用方决定是否落幂等哨兵）：
    webhook 未配置 / 被机器人拒收 / 网络异常都返回 False，此时哨兵保持未推送状态，
    配置修好后可由后续任何一次巡检收尾或兜底任务自动补发。
    """
    try:
        _, runtime_webhook = get_dingtalk_config()
    except RuntimeError:
        logger.exception("dingtalk settings could not be decrypted")
        return False
    webhook = runtime_webhook.strip()
    if not webhook:
        logger.warning("dingtalk webhook not configured, notify skipped: %s", context or {})
        return False
    try:
        resp = httpx.post(
            webhook,
            json=payload,
            timeout=max(1, int(settings.dingtalk_timeout_seconds)),
        )
    except httpx.HTTPError as exc:
        logger.warning("dingtalk notify request failed (%s) context=%s", type(exc).__name__, context or {})
        return False
    try:
        data = resp.json()
    except ValueError:
        logger.warning("dingtalk notify returned invalid JSON context=%s", context or {})
        return False
    if not isinstance(data, dict):
        logger.warning("dingtalk notify returned an invalid response context=%s", context or {})
        return False
    try:
        errcode = int(data.get("errcode", -1))
    except (TypeError, ValueError):
        logger.warning("dingtalk notify returned an invalid errcode context=%s", context or {})
        return False
    if errcode != 0:
        logger.warning("dingtalk notify rejected with errcode=%s context=%s", data.get("errcode"), context or {})
        return False
    logger.info("dingtalk notify sent: %s", context or {})
    return True


def notify_schedule_run(
    *,
    task_name: str,
    target: str,
    schedule_id: int | None,
    ran_at: datetime,
    total: int,
    passed: int,
    failed: int,
) -> bool:
    """schedule_id 为空（手动触发）时静默跳过——只推送定时巡检。返回是否已投递。"""
    if schedule_id is None:
        return False
    return send_payload(
        build_payload(
            task_name=task_name,
            target=target,
            schedule_id=schedule_id,
            ran_at=ran_at,
            total=total,
            passed=passed,
            failed=failed,
        ),
        context={"schedule_id": schedule_id, "target": target, "total": total, "passed": passed, "failed": failed},
    )


def notify_api_cases_run(schedule: ScheduledTask, stats: dict) -> bool:
    """接口自动化定时巡检跑完（run_all_api_cases 返回后）调用。"""
    return notify_schedule_run(
        task_name=schedule_label(schedule),
        target=schedule.target or "api_cases",
        schedule_id=schedule.id,
        ran_at=shanghai_now(),
        total=int(stats.get("total") or 0),
        passed=int(stats.get("passed") or 0),
        failed=int(stats.get("failed") or 0),
    )


def notify_catalog_round(db: Session, schedule_id: int, run_id: int) -> bool:
    """客户端上传轮次完成时调用：按报告页同款口径统计本轮文件的通过/失败。"""
    total = int(
        db.scalar(
            select(func.count())
            .select_from(TaskExecution)
            .where(TaskExecution.catalog_run_id == run_id)
        )
        or 0
    )
    passed = int(
        db.scalar(
            select(func.count())
            .select_from(TaskExecution)
            .where(TaskExecution.catalog_run_id == run_id, _COMPARE_PASSED)
        )
        or 0
    )
    row = db.get(ScheduledTask, schedule_id)
    run = db.get(CatalogRun, run_id)
    return notify_schedule_run(
        task_name=schedule_label(row) if row is not None else "数模上传",
        target=row.target if row is not None and row.target else "client_upload",
        schedule_id=schedule_id,
        ran_at=run.started_at if run is not None else shanghai_now(),
        total=total,
        passed=passed,
        # 完成时已无 open；failed 口径与报告页 max(total-passed-open,0) 一致
        failed=max(total - passed, 0),
    )
