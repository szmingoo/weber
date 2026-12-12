import enum
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, Float, Index, Integer, String, Text, ForeignKey, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class TaskStatus(enum.IntEnum):
    PENDING = 0
    RUNNING = 1
    COMPLETED = 2


class ExecutionPhase(str, enum.Enum):
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    COMPARING = "comparing"
    SUMMARIZING = "summarizing"
    DONE = "done"
    FAILED = "failed"


class TaskType(str, enum.Enum):
    DATA_UPLOAD = "data_upload"
    PROJECTION = "projection"
    EXPORT = "export"


class ScheduleType(str, enum.Enum):
    DAILY = "daily"
    WEEKLY = "weekly"
    INTERVAL = "interval"


class ScheduleTarget(str, enum.Enum):
    CLIENT_UPLOAD = "client_upload"
    CLOUD_UPLOAD = "cloud_upload"
    PROJECTION = "projection"
    EXPORT = "export"
    API_CASES = "api_cases"


class UploadSubType(str, enum.Enum):
    CLIENT = "client"
    CLOUD_UPLOAD = "cloud_upload"


CLIENT_UPLOAD_SUB_TYPES = frozenset({UploadSubType.CLIENT.value, "3d"})


COUNT_TASK_TYPES = (
    "model-data-preprocess",
    "llm-classify-part",
    "ai-feature-analysis",
    "ai-classify-part",
    "feature-analysis",
    "stp-to-brep-glb",
    "part-classify",
    "stp-to-glb-part",
    "calc-volume",
    "geometry-split",
    "catia-to-stp",
    "read-json-tree",
)


def empty_type_counts() -> dict[str, dict[str, int]]:
    zeros = {task_type: 0 for task_type in COUNT_TASK_TYPES}
    return {"online": dict(zeros), "offline": dict(zeros)}


def get_type_count(counts: dict | None, side: str, task_type: str) -> int:
    if not isinstance(counts, dict):
        return 0
    side_map = counts.get(side)
    if not isinstance(side_map, dict):
        return 0
    return int(side_map.get(task_type) or 0)


COUNT_TASK_TYPE_LABELS = {
    "model-data-preprocess": "模型数据预处理",
    "llm-classify-part": "LLM分类（零件）",
    "ai-feature-analysis": "AI特征分析",
    "ai-classify-part": "AI分类（零件）",
    "feature-analysis": "通用特征分析",
    "stp-to-brep-glb": "几何体转BREP+GLB",
    "part-classify": "零件总分类",
    "stp-to-glb-part": "STP 转 GLB(零件)",
    "calc-volume": "体积计算",
    "geometry-split": "几何体拆分",
    "catia-to-stp": "CATIA 转 STP",
    "read-json-tree": "读取 JSON 树",
}


class TestTask(Base):
    __tablename__ = "test_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    type: Mapped[TaskType] = mapped_column(
        Enum(TaskType, native_enum=False, length=32, values_callable=lambda items: [item.value for item in items]),
        index=True,
    )
    status: Mapped[int] = mapped_column(Integer, default=TaskStatus.PENDING, index=True)
    delete: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", index=True)
    config: Mapped[dict] = mapped_column(JSONB, default=dict)
    sub_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    test_client_data_id: Mapped[int | None] = mapped_column(
        ForeignKey("test_client_data.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    data_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    online_engineering_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    offline_engineering_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    system_owned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", index=True)

    executions: Mapped[list["TaskExecution"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="TaskExecution.id.desc()",
    )
    test_data: Mapped["TestClientData | None"] = relationship()


class TaskExecution(Base):
    __tablename__ = "task_executions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(
        ForeignKey("test_tasks.id", ondelete="CASCADE"), index=True
    )
    comparison_environment: Mapped[str | None] = mapped_column(String(32), nullable=True)
    environment_labels: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    json_source_run_id: Mapped[int | None] = mapped_column(ForeignKey("client_reparse_runs.id", ondelete="SET NULL"), nullable=True)
    celery_task_id: Mapped[str] = mapped_column(String(128), default="")
    phase: Mapped[str] = mapped_column(
        String(32), default=ExecutionPhase.QUEUED.value, server_default="queued", index=True
    )
    execution_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    type_counts: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    compare_json_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    data_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    online_engineering_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    offline_engineering_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    schedule_id: Mapped[int | None] = mapped_column(
        ForeignKey("scheduled_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # 定时数据对比「单次巡检轮次」id；手动执行恒为 NULL。
    catalog_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("catalog_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )

    task: Mapped[TestTask] = relationship(back_populates="executions")


class CatalogRun(Base):
    """定时数据对比的单次巡检轮次（对标 api_case_runs），用来给报告划边界。"""

    __tablename__ = "catalog_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    schedule_id: Mapped[int | None] = mapped_column(
        ForeignKey("scheduled_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    # 本轮钉钉通知的幂等哨兵：仅在实际推送成功后写入。NULL = 待重推（webhook 未配置时保持空，
    # 配好后由后续任何一次 fill / close_stale_executions 兜底补发）
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ScheduledTask(Base):
    __tablename__ = "scheduled_tasks"
    __table_args__ = (
        Index(
            "scheduled_tasks_eng_ids_uidx",
            "online_engineering_id",
            "offline_engineering_id",
            unique=True,
            postgresql_where=text(
                "enabled AND online_engineering_id IS NOT NULL AND offline_engineering_id IS NOT NULL"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("test_tasks.id", ondelete="CASCADE"), index=True)
    schedule_type: Mapped[ScheduleType] = mapped_column(
        Enum(ScheduleType, native_enum=False, length=32, values_callable=lambda items: [item.value for item in items]),
        index=True,
    )
    hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    minute: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weekday: Mapped[int | None] = mapped_column(Integer, nullable=True)
    interval_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true", index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    schedule_anchor_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    data_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    online_engineering_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    offline_engineering_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    catalog_run: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", index=True)
    target: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    delete: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)

    task: Mapped["TestTask"] = relationship()


class TestOnlineClientData(Base):
    __tablename__ = "test_online_client_data"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    engineering_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(512), default="")
    project_part_file_type: Mapped[str] = mapped_column("projectPart_file_type", String(128), default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TestOfflineClientData(Base):
    __tablename__ = "test_offline_client_data"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    engineering_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(512), default="")
    project_part_file_type: Mapped[str] = mapped_column("projectPart_file_type", String(128), default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ApiInterface(Base):
    __tablename__ = "api_interfaces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    method: Mapped[str] = mapped_column(String(16), index=True)
    url: Mapped[str] = mapped_column(String(2048))
    delete: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", index=True)
    config: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    schema_: Mapped[dict | None] = mapped_column("schema", JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)

    @property
    def schema(self) -> dict | None:
        return self.schema_

    cases: Mapped[list["ApiTestCase"]] = relationship(
        back_populates="interface",
        cascade="all, delete-orphan",
        order_by="ApiTestCase.id.desc()",
    )


class ApiTestCase(Base):
    __tablename__ = "api_test_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    interface_id: Mapped[int] = mapped_column(
        ForeignKey("api_interfaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(128))
    delete: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", index=True)
    config: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    assertions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    # 最近一次一键运行或定时运行的断言结果：passed / failed；没跑过为空
    verification_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)

    interface: Mapped["ApiInterface"] = relationship(back_populates="cases")


class ApiCaseRun(Base):
    """接口自动化定时巡检的一次执行结果（跑全部未删用例的汇总 + 明细）。"""

    __tablename__ = "api_case_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    schedule_id: Mapped[int | None] = mapped_column(
        ForeignKey("scheduled_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    ran_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    detail: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


class IntegrationScenario(Base):
    __tablename__ = "integration_scenarios"
    __table_args__ = (Index("uq_integration_scenarios_name_group", text("lower(name)"), text("lower(group_name)"), unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    group_name: Mapped[str] = mapped_column(String(128), default="")
    priority: Mapped[str] = mapped_column(String(8), default="P1")
    variables: Mapped[dict] = mapped_column(JSONB, default=dict)
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class IntegrationRun(Base):
    __tablename__ = "integration_runs"
    __table_args__ = (Index("uq_integration_run_active", "scenario_id", unique=True, postgresql_where=text("status IN ('queued', 'running')")),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_id: Mapped[int | None] = mapped_column(ForeignKey("integration_scenarios.id", ondelete="SET NULL"), nullable=True, index=True)
    scenario_name: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    snapshot: Mapped[dict] = mapped_column(JSONB, default=dict)
    results: Mapped[list] = mapped_column(JSONB, default=list)
    variables: Mapped[dict] = mapped_column(JSONB, default=dict)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime)


class PerfReport(Base):
    __tablename__ = "perf_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    interface_id: Mapped[int] = mapped_column(
        ForeignKey("api_interfaces.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[str] = mapped_column(String(32), index=True)
    mode: Mapped[str] = mapped_column(String(16))  # fixed / staircase
    status: Mapped[str] = mapped_column(String(16))  # done / stopped / error
    config: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    elapsed_ms: Mapped[int] = mapped_column(Integer, default=0)
    total_requests: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    success_rate: Mapped[float] = mapped_column(Float, default=0.0)  # noqa: F821
    qps: Mapped[float] = mapped_column(Float, default=0.0)  # noqa: F821
    stats: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    steps: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class ClientReparseRun(Base):
    __tablename__ = "client_reparse_runs"
    __table_args__ = (Index("uq_client_reparse_active", "lock_key", unique=True,
                            postgresql_where=text("status IN ('queued', 'running')")),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lock_key: Mapped[str] = mapped_column(String(32), default="client-upload")
    created_by: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="queued")
    environment: Mapped[str] = mapped_column(String(32), default="production", server_default="production")
    environment_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    environment_labels: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    task_id: Mapped[int | None] = mapped_column(ForeignKey("test_tasks.id", ondelete="SET NULL"), nullable=True)
    data_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_configs: Mapped[list] = mapped_column(JSONB, default=list)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime)


class ClientReparseItem(Base):
    __tablename__ = "client_reparse_items"
    __table_args__ = (UniqueConstraint("run_id", "side", "original_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("client_reparse_runs.id", ondelete="CASCADE"), index=True)
    side: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(512))
    original_id: Mapped[str] = mapped_column(String(64))
    parent_id: Mapped[str] = mapped_column(String(64))
    production_json: Mapped[str] = mapped_column(Text)
    new_ids: Mapped[list] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    delete_succeeded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    response: Mapped[dict] = mapped_column(JSONB, default=dict)
    dtf: Mapped[dict] = mapped_column(JSONB, default=dict)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DesignComparison(Base):
    __tablename__ = "design_comparisons"
    __table_args__ = (Index("uq_design_comparison_active", "owner_key", unique=True,
                            postgresql_where=text("status IN ('queued', 'running')")),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(64), index=True)
    artifact_key: Mapped[str] = mapped_column(String(32), unique=True)
    figma_url: Mapped[str] = mapped_column(Text)
    file_key: Mapped[str] = mapped_column(String(128))
    node_id: Mapped[str] = mapped_column(String(128))
    image_name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[str] = mapped_column(String(255), default="等待对比")
    design: Mapped[dict] = mapped_column(JSONB, default=dict)
    screenshot: Mapped[dict] = mapped_column(JSONB, default=dict)
    automation: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    pages: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    model_name: Mapped[str] = mapped_column(String(128), default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime)


class RequirementReview(Base):
    __tablename__ = "requirement_reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_key: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    files: Mapped[list] = mapped_column(JSONB, default=list)
    sources: Mapped[list] = mapped_column(JSONB, default=list)
    images: Mapped[list] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    model_name: Mapped[str] = mapped_column(String(128), default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime)


class CodeReview(Base):
    __tablename__ = "code_reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(64), index=True)
    project: Mapped[str] = mapped_column(String(255))
    mr_iid: Mapped[int | None] = mapped_column(Integer)
    mr_url: Mapped[str] = mapped_column(String(1024))
    branch: Mapped[str | None] = mapped_column(String(255))
    clone_url: Mapped[str] = mapped_column(String(1024))
    title: Mapped[str] = mapped_column(String(255))
    base_sha: Mapped[str] = mapped_column(String(40))
    head_sha: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16), default="queued")
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class CodeScan(Base):
    __tablename__ = "code_scans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    repository_url: Mapped[str] = mapped_column(String(1024))
    branch: Mapped[str] = mapped_column(String(255))
    head_sha: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(16), default="draft")
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class FunctionalTestJob(Base):
    __tablename__ = "functional_test_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="")
    files: Mapped[list] = mapped_column(JSONB, default=list)
    sources: Mapped[list] = mapped_column(JSONB, default=list)
    images: Mapped[list] = mapped_column(JSONB, default=list)
    input_cases: Mapped[list] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    progress: Mapped[dict] = mapped_column(JSONB, default=dict)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    model_name: Mapped[str] = mapped_column(String(128), default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime)


class BusinessAutomationCase(Base):
    """A saved automation task or a draft for a new recording."""

    __tablename__ = "business_automation_cases"
    __table_args__ = (
        Index("ix_business_automation_cases_owner_key", "owner_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(80))
    steps_text: Mapped[str] = mapped_column(Text)
    script: Mapped[str] = mapped_column(Text, default="")
    actions: Mapped[list] = mapped_column(JSONB, default=list)
    is_draft: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    record_status: Mapped[str] = mapped_column(String(16), default="idle")
    record_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime)


class BusinessAutomationRun(Base):
    """One headless replay of a recorded Playwright script."""

    __tablename__ = "business_automation_runs"

    network_profile: Mapped[str | None] = mapped_column(String(32), nullable=True)
    __table_args__ = (
        Index("ix_business_automation_runs_owner_key", "owner_key"),
        Index("ix_business_automation_runs_created_at", "created_at"),
        Index("ix_business_automation_runs_case_id", "case_id"),
        Index(
            "uq_business_automation_run_active",
            "owner_key",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int | None] = mapped_column(ForeignKey("business_automation_cases.id", ondelete="CASCADE"), nullable=True)
    owner_key: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(80))
    steps_text: Mapped[str] = mapped_column(Text)
    script: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    screenshot_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime)


class ExploratoryTestRun(Base):
    __tablename__ = "exploratory_test_runs"
    __table_args__ = (
        Index("ix_exploratory_test_runs_owner_id", "owner_key", "id"),
        Index("uq_exploratory_test_runs_active", "owner_key", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(64))
    url: Mapped[str] = mapped_column(Text)
    max_actions: Mapped[int] = mapped_column(Integer)
    max_seconds: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    error: Mapped[str | None] = mapped_column(Text)
    report_ready: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class SecurityTestRun(Base):
    __tablename__ = "security_test_runs"
    __table_args__ = (
        Index("ix_security_test_runs_owner_key", "owner_key"),
        Index("ix_security_test_runs_created_at", "created_at"),
        Index("uq_security_test_run_active", "owner_key", unique=True,
              postgresql_where=text("status IN ('queued', 'login', 'scanning')")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(64))
    target_url: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[str] = mapped_column(String(255), default="等待浏览器启动")
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 加密保存本次提交的鉴权，供"再次扫描"复用；明文永不入库，也不出现在接口响应中。
    credentials_cipher: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime)


class PlatformUser(Base):
    """平台登录账号。"""

    __tablename__ = "platform_users"
    __table_args__ = (
        Index("uq_platform_users_username_lower", text("lower(username)"), unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    phone: Mapped[str] = mapped_column(String(11), unique=True, index=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    auth_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    role: Mapped[str] = mapped_column(String(16), default="user", server_default="user")
    created_at: Mapped[datetime] = mapped_column(DateTime)


class PlatformRoleModuleVisibility(Base):
    """Sidebar modules visible to each platform role."""

    __tablename__ = "platform_role_module_visibility"

    role: Mapped[str] = mapped_column(String(16), primary_key=True)
    modules: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


class PlatformAppSetting(Base):
    """Encrypted, administrator-managed runtime configuration."""

    __tablename__ = "platform_app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))


class ProjectDatabaseConnection(Base):
    __tablename__ = "project_database_connections"
    __table_args__ = (Index("uq_project_database_connections_name", text("lower(name)"), unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    database_type: Mapped[str] = mapped_column(String(32))
    profiles_encrypted: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class BenchmarkData(Base):
    __tablename__ = "benchmark_data"
    __table_args__ = (Index("uq_benchmark_data_owner_name", "owner_key", text("lower(name)"), unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(128))
    filename: Mapped[str] = mapped_column(String(255))
    file_key: Mapped[str] = mapped_column(String(32), unique=True)
    kind: Mapped[str] = mapped_column(String(16))
    content_type: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class BenchmarkComparisonTask(Base):
    __tablename__ = "benchmark_comparison_tasks"
    __table_args__ = (Index("uq_benchmark_comparison_owner_name", "owner_key", text("lower(name)"), unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(128))
    benchmark_data_id: Mapped[int] = mapped_column(ForeignKey("benchmark_data.id", ondelete="RESTRICT"), index=True)
    automation_case_id: Mapped[int] = mapped_column(ForeignKey("business_automation_cases.id", ondelete="RESTRICT"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class TestClientData(Base):
    __tablename__ = "test_client_data"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    online_engineering_id: Mapped[str] = mapped_column(String(64), nullable=False)
    offline_engineering_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(512), default="")
    project_part_file_type: Mapped[str] = mapped_column("projectPart_file_type", String(128), default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
