from datetime import datetime
from typing import Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_serializer,
    field_validator,
    model_validator,
)

from app.models import ScheduleTarget, ScheduleType, TaskType, UploadSubType


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=128)
    type: TaskType
    sub_type: UploadSubType | None = None
    test_client_data_id: int | None = Field(default=None, gt=0)
    data_name: str | None = Field(default=None, max_length=512)

    @field_validator("sub_type", mode="before")
    @classmethod
    def normalize_sub_type(cls, value):
        if value == "3d":
            return UploadSubType.CLIENT.value
        return value

    @model_validator(mode="after")
    def validate_sub_type(self):
        if self.type == TaskType.DATA_UPLOAD:
            if self.sub_type is None:
                raise ValueError("请选择子任务")
        else:
            self.sub_type = None
        return self


class TaskUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    type: TaskType | None = None
    sub_type: UploadSubType | None = None
    test_client_data_id: int | None = Field(default=None, gt=0)
    data_name: str | None = Field(default=None, max_length=512)

    @field_validator("sub_type", mode="before")
    @classmethod
    def normalize_sub_type(cls, value):
        if value == "3d":
            return UploadSubType.CLIENT.value
        return value

    @model_validator(mode="after")
    def validate_sub_type(self):
        if self.type == TaskType.DATA_UPLOAD and self.sub_type is None:
            raise ValueError("请选择子任务")
        if self.type is not None and self.type != TaskType.DATA_UPLOAD:
            self.sub_type = None
        return self


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    status: int
    delete: bool
    type: TaskType
    sub_type: str | None = None
    test_client_data_id: int | None = None
    data_name: str | None = None
    comparison_ready: bool = False
    comparison_block_reason: str | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_task_times(self, value: datetime) -> str:
        return value.strftime("%Y-%m-%d %H:%M:%S")


class TaskListOut(BaseModel):
    items: list[TaskOut]
    total: int
    page: int
    page_size: int


class ExecuteIn(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ExecuteOut(BaseModel):
    task: TaskOut
    execution_id: int


class ExecutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int
    celery_task_id: str
    phase: str = "queued"
    execution_time: datetime | None = None
    compare_json_result: str | None = None
    data_name: str | None = None
    online_engineering_id: str | None = None
    offline_engineering_id: str | None = None
    comparison_environment: str | None = None
    environment_labels: dict[str, str] = Field(default_factory=dict)
    json_source_run_id: int | None = None
    type_counts: dict[str, dict[str, int]] = Field(default_factory=dict)

    @field_serializer("execution_time")
    def serialize_execution_time(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.strftime("%Y-%m-%d %H:%M:%S")


class TaskReportOut(BaseModel):
    task: TaskOut
    execution: ExecutionOut
    executions: list[ExecutionOut] = []


class ExecutionListItem(BaseModel):
    id: int
    task_id: int
    task_name: str
    type: TaskType
    sub_type: str | None = None
    execution_time: datetime | None = None
    data_name: str | None = None
    compare_result: str
    has_report: bool

    @field_serializer("execution_time")
    def serialize_execution_time(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.strftime("%Y-%m-%d %H:%M:%S")


class ExecutionListOut(BaseModel):
    items: list[ExecutionListItem]
    total: int
    page: int
    page_size: int


class AvailableDataOut(BaseModel):
    id: int
    online_engineering_id: str
    offline_engineering_id: str
    name: str
    projectPart_file_type: str
    is_associated: bool = False


class AvailableDataListOut(BaseModel):
    items: list[AvailableDataOut]
    stale: bool = False
    message: str | None = None


class SelectDataIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    test_client_data_id: int = Field(validation_alias=AliasChoices("test_client_data_id", "test_3Ddata_id"))
    name: str | None = None


class UpcomingScheduleOut(BaseModel):
    id: int
    task_name: str
    rule: str
    last_run_at: datetime | None
    next_run_at: datetime | None
    overdue: bool

    @field_serializer("last_run_at", "next_run_at")
    def serialize_times(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.strftime("%Y-%m-%d %H:%M:%S")


class TrendDayOut(BaseModel):
    date: str
    passed: int
    failed: int


class TrendRecentOut(BaseModel):
    id: int
    execution_time: datetime | None
    status: str
    kind: str = "execution"  # execution | api_case
    schedule_id: int | None = None

    @field_serializer("execution_time")
    def serialize_execution_time(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.strftime("%Y-%m-%d %H:%M:%S")


class DashboardStatsOut(BaseModel):
    current_total: int
    current_running: int
    current_completed: int
    current_failed: int
    history_total: int
    history_completed: int
    history_passed: int = 0
    history_failed: int
    interface_total: int = 0
    case_total: int = 0
    task_total: int = 0
    perf_total: int = 0
    upcoming_schedules: list[UpcomingScheduleOut]
    trend_days: list[TrendDayOut]
    trend_recent: list[TrendRecentOut]


WEEKDAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def schedule_rule_text(
    schedule_type: ScheduleType,
    hour: int | None,
    minute: int | None,
    weekday: int | None,
    interval_hours: int | None,
) -> str:
    hm = f"{(hour or 0):02d}:{(minute or 0):02d}"
    if schedule_type == ScheduleType.DAILY:
        return f"每天 {hm}"
    if schedule_type == ScheduleType.WEEKLY:
        day = WEEKDAY_LABELS[weekday] if weekday is not None and 0 <= weekday < 7 else "—"
        return f"每周{day} {hm}"
    if schedule_type == ScheduleType.INTERVAL:
        return f"每隔 {interval_hours or 0} 小时"
    return "—"


class ScheduleCreate(BaseModel):
    target: ScheduleTarget
    schedule_type: ScheduleType
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=0, ge=0, le=59)
    weekday: int | None = Field(default=None, ge=0, le=6)
    interval_hours: int | None = Field(default=None, ge=1, le=168)
    enabled: bool = True

    @model_validator(mode="after")
    def validate_schedule(self):
        if self.schedule_type in (ScheduleType.DAILY, ScheduleType.WEEKLY) and self.hour is None:
            raise ValueError("请选择执行时间")
        if self.schedule_type == ScheduleType.WEEKLY and self.weekday is None:
            raise ValueError("请选择星期")
        if self.schedule_type == ScheduleType.INTERVAL and self.interval_hours is None:
            raise ValueError("请填写间隔小时")
        if self.minute is None:
            self.minute = 0
        return self


class ScheduleUpdate(BaseModel):
    target: ScheduleTarget | None = None
    schedule_type: ScheduleType | None = None
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)
    weekday: int | None = Field(default=None, ge=0, le=6)
    interval_hours: int | None = Field(default=None, ge=1, le=168)
    enabled: bool | None = None

    @model_validator(mode="after")
    def validate_schedule(self):
        if self.schedule_type is None:
            return self
        if self.schedule_type in (ScheduleType.DAILY, ScheduleType.WEEKLY) and self.hour is None:
            raise ValueError("请选择执行时间")
        if self.schedule_type == ScheduleType.WEEKLY and self.weekday is None:
            raise ValueError("请选择星期")
        if self.schedule_type == ScheduleType.INTERVAL and self.interval_hours is None:
            raise ValueError("请填写间隔小时")
        return self


class ScheduleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int
    task_name: str
    task_deleted: bool
    catalog_run: bool = False
    target: str | None = None
    schedule_type: ScheduleType
    hour: int | None = None
    minute: int | None = None
    weekday: int | None = None
    interval_hours: int | None = None
    enabled: bool
    rule: str
    last_run_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("last_run_at", "created_at", "updated_at")
    def serialize_times(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.strftime("%Y-%m-%d %H:%M:%S")


class ScheduleListOut(BaseModel):
    items: list[ScheduleOut]
    total: int
    page: int
    page_size: int


# ===== 接口测试 / 接口管理 =====


def _serialize_dt(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def serialize_dt_token(value: datetime) -> str:
    """带微秒的时间戳（并发编辑的乐观锁比对用）。

    不能退回秒级：updated_at 必须能区分「同一秒内发生的两次保存」，
    否则两人同时编辑时后保存者的 baseline 与库中值相等（都被截断到同一秒），
    冲突会被漏判，导致静默覆盖。

    前端必须把该字符串原样回传，禁止用 JS Date 解析后再格式化
    （JS Date 精度只有毫秒，且对 3 位以上小数的处理各浏览器不一致）。
    """
    return value.strftime("%Y-%m-%d %H:%M:%S.%f")


class ApiInterfaceCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=128)
    method: str = Field(min_length=1, max_length=16)
    url: str = Field(min_length=1, max_length=2048)
    config: dict = Field(default_factory=dict)
    schema: dict | None = None

    @field_validator("method")
    @classmethod
    def upper_method(cls, value: str) -> str:
        return value.strip().upper()


class ApiInterfaceUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    method: str | None = Field(default=None, min_length=1, max_length=16)
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    config: dict | None = None
    schema: dict | None = None
    # 乐观锁基准时间（来自 ApiInterfaceOut.updated_at_token）。
    # 带上则由后端比对，不一致说明期间有人改过，返回 409。
    base_updated_at: str | None = None

    @field_validator("method")
    @classmethod
    def upper_method(cls, value: str | None) -> str | None:
        return value.strip().upper() if value is not None else None


class ApiInterfaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    method: str
    url: str
    config: dict
    schema: dict | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_times(self, value: datetime) -> str:
        return _serialize_dt(value)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def updated_at_token(self) -> str:
        return serialize_dt_token(self.updated_at)


class ApiInterfaceLockOut(BaseModel):
    """接口当前的占用状态（供前端打开页面时一次性判断能否操作）。

    只给出是否忙碌，不暴露具体是哪个内部操作持有锁。
    """

    busy: bool


class ApiInterfaceListOut(BaseModel):
    items: list[ApiInterfaceOut]
    total: int
    page: int
    page_size: int


class ApiTestCaseCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=128)
    config: dict = Field(default_factory=dict)
    assertions: dict = Field(default_factory=dict)


class ApiTestCaseUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    config: dict | None = None
    assertions: dict | None = None
    # 抽屉里发送且断言通过后回写列表上的执行验证
    verification_status: Literal["passed", "failed"] | None = None
    # 乐观锁基准时间（来自 ApiTestCaseOut.updated_at_token）
    base_updated_at: str | None = None


class ApiTestCaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    interface_id: int
    name: str
    config: dict
    assertions: dict = Field(default_factory=dict)
    verification_status: str | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_times(self, value: datetime) -> str:
        return _serialize_dt(value)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def updated_at_token(self) -> str:
        return serialize_dt_token(self.updated_at)


class GenerateCasesIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    case_types: list[str] = Field(default_factory=list)


class GenerateCasesOut(BaseModel):
    created: int
    items: list[ApiTestCaseOut]


class PerfReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    interface_id: int
    run_id: str
    mode: str
    status: str
    config: dict
    duration_ms: int
    elapsed_ms: int
    total_requests: int
    error_count: int
    success_rate: float
    qps: float
    stats: dict
    steps: list
    created_at: datetime

    @field_serializer("created_at")
    def serialize_created_at(self, value: datetime) -> str:
        return _serialize_dt(value)


class PerfReportListOut(BaseModel):
    items: list[PerfReportOut]
    total: int
    page: int
    page_size: int
