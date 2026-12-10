from sqlalchemy import or_

from app.services.execution_result import compare_result_passed
from app.models import ExecutionPhase, TaskExecution

_FINISHED_PHASES = (ExecutionPhase.DONE.value, ExecutionPhase.FAILED.value)
_PHASE_STILL_OPEN = or_(
    TaskExecution.phase.is_(None),
    TaskExecution.phase.notin_(list(_FINISHED_PHASES)),
)
# 完成判定只看 phase：已终态（done/failed）即算完成，不再依赖 AI 总结列。
COMPARE_OPEN = _PHASE_STILL_OPEN
COMPARE_FINISHED = TaskExecution.phase.in_(list(_FINISHED_PHASES))

PHASE_RESULT_LABELS = {
    ExecutionPhase.QUEUED.value: "排队中",
    ExecutionPhase.DOWNLOADING.value: "读取 JSON",
    ExecutionPhase.COMPARING.value: "对比中",
    ExecutionPhase.SUMMARIZING.value: "生成报告",
}

RESULT_FILTER_VALUES = (
    "通过",
    "不通过",
    "执行中",
)

_PHASE_BY_LABEL = {label: phase for phase, label in PHASE_RESULT_LABELS.items()}
_PHASE_BY_LABEL["拉取JSON"] = ExecutionPhase.DOWNLOADING.value
_PHASE_BY_LABEL["拉取 JSON"] = ExecutionPhase.DOWNLOADING.value


def execution_compare_finished(execution: TaskExecution) -> bool:
    return (execution.phase or "").strip() in _FINISHED_PHASES


def execution_result_label(execution: TaskExecution) -> str:
    if not execution_compare_finished(execution):
        phase = (execution.phase or "").strip() or ExecutionPhase.QUEUED.value
        return PHASE_RESULT_LABELS.get(phase, "排队中")
    if compare_result_passed(execution.compare_json_result):
        return "通过"
    if execution.compare_json_result:
        return "不通过"
    if (execution.phase or "").strip() == ExecutionPhase.FAILED.value:
        return "不通过"
    return "不通过"


def unfinished_report_detail(execution: TaskExecution) -> str:
    return f"该次执行尚未完成，当前{execution_result_label(execution)}"


def report_unavailable_detail(execution: TaskExecution) -> str:
    return unfinished_report_detail(execution)


def open_phase_filter_value(label: str) -> str | None:
    return _PHASE_BY_LABEL.get(label)
