export const TaskStatus = {
  Pending: 0,
  Running: 1,
  Completed: 2,
} as const;
export type TaskStatus = (typeof TaskStatus)[keyof typeof TaskStatus];

export type ComparisonEnvironment = string;
export const COMPARISON_ENV_LABEL: Record<ComparisonEnvironment, string> = { pre89: "预发环境89", pre223: "预发环境223", production: "线上" };
export interface EnvironmentLabels { offline?: string; online?: string }
export function comparisonLabels(environment: string, labels?: EnvironmentLabels) {
  return { offline: labels?.offline || "测试环境", online: labels?.online || COMPARISON_ENV_LABEL[environment] || "环境二" };
}
export interface DataComparisonEnvironment {
  id: string;
  name: string;
  source: "private" | "public";
  hosts: string;
}
export interface ComparisonEnvironmentSettings {
  environment: ComparisonEnvironment;
  revision: number;
  label: string;
  test_label: string;
  labels: EnvironmentLabels;
  version: number;
  selected_ids: string[];
  items: DataComparisonEnvironment[];
  host_conflicts: Record<string, string[]>;
  options: { value: ComparisonEnvironment; label: string }[];
}

export type TaskType = "data_upload" | "projection" | "export";
export type UploadSubType = "client" | "cloud_upload";
export type ExecutionStatus = 0 | 1 | 2;

export interface Task {
  id: number;
  name: string;
  status: TaskStatus;
  delete: boolean;
  type: TaskType;
  sub_type: UploadSubType | null;
  test_client_data_id: number | null;
  data_name: string | null;
  comparison_ready?: boolean;
  comparison_block_reason?: string | null;
  created_at: string;
  updated_at: string;
}

export interface TaskListResponse {
  items: Task[];
  total: number;
  page: number;
  page_size: number;
}

export interface UpcomingSchedule {
  id: number;
  task_name: string;
  rule: string;
  last_run_at: string | null;
  next_run_at: string | null;
  overdue: boolean;
}

export interface TrendDay {
  date: string;
  passed: number;
  failed: number;
}

export interface TrendRecent {
  id: number;
  execution_time: string | null;
  status: "passed" | "failed" | "other";
  kind?: "execution" | "api_case";
  schedule_id?: number | null;
}

export interface DashboardStats {
  current_total: number;
  current_running: number;
  current_completed: number;
  current_failed: number;
  history_total: number;
  history_completed: number;
  history_passed: number;
  history_failed: number;
  interface_total: number;
  case_total: number;
  task_total: number;
  perf_total: number;
  upcoming_schedules: UpcomingSchedule[];
  trend_days: TrendDay[];
  trend_recent: TrendRecent[];
}

export type TypeCounts = {
  online?: Record<string, number>;
  offline?: Record<string, number>;
};

export interface Execution {
  id: number;
  task_id: number;
  celery_task_id: string;
  phase?: string;
  execution_time: string | null;
  compare_json_result: string | null;
  data_name: string | null;
  online_engineering_id: string | null;
  offline_engineering_id: string | null;
  comparison_environment?: ComparisonEnvironment | null;
  environment_labels?: EnvironmentLabels;
  json_source_run_id?: number | null;
  type_counts?: TypeCounts;
}

export interface TaskReportResponse {
  task: Task;
  execution: Execution;
  executions: Execution[];
}

export interface ExecutionListItem {
  id: number;
  task_id: number;
  task_name: string;
  type: TaskType;
  sub_type: UploadSubType | null;
  execution_time: string | null;
  data_name: string | null;
  compare_result: string;
  has_report: boolean;
}

export interface ExecutionListResponse {
  items: ExecutionListItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface AvailableData {
  id: number;
  online_engineering_id: string;
  offline_engineering_id: string;
  name: string;
  projectPart_file_type: string;
  is_associated: boolean;
}

export interface AvailableDataList {
  items: AvailableData[];
  stale: boolean;
  message: string | null;
}

export function isClientUpload(task: { type: TaskType; sub_type?: string | null }) {
  return task.type === "data_upload" && (task.sub_type === "client" || task.sub_type === "3d");
}

export function isModelUpload(task: { type: TaskType; sub_type?: string | null }) {
  return isClientUpload(task) || (task.type === "data_upload" && task.sub_type === "cloud_upload");
}

export const MODEL_UPLOAD_TYPE_OPTIONS = [
  { value: "client" as const, label: "客户端上传" },
  { value: "cloud_upload" as const, label: "云上传" },
];



export const TASK_STATUS_LABEL: Record<TaskStatus, string> = {
  [TaskStatus.Pending]: "未对比",
  [TaskStatus.Running]: "对比中",
  [TaskStatus.Completed]: "已对比",
};

export const TASK_STATUS_FILTER_OPTIONS = [
  { value: TaskStatus.Pending, label: TASK_STATUS_LABEL[TaskStatus.Pending] },
  { value: TaskStatus.Running, label: TASK_STATUS_LABEL[TaskStatus.Running] },
  { value: TaskStatus.Completed, label: TASK_STATUS_LABEL[TaskStatus.Completed] },
] as const;

export const EXECUTION_STATUS_LABELS = ["排队中", "读取 JSON", "对比中", "生成报告", "通过", "不通过"] as const;

export const EXECUTION_IN_PROGRESS_RESULTS = ["排队中", "读取 JSON", "拉取 JSON", "拉取JSON", "对比中", "生成报告", "执行中", "测试中"] as const;

/** API 可用的「执行中」细分结果（筛选项「执行中」时前端合并查询用） */
export const EXECUTION_IN_PROGRESS_API_RESULTS = ["排队中", "读取 JSON", "对比中", "生成报告"] as const;

export function isExecutionInProgress(result: string) {
  return (EXECUTION_IN_PROGRESS_RESULTS as readonly string[]).includes(result);
}

export function displayExecutionResult(result: string) {
  if (result === "拉取JSON" || result === "拉取 JSON") return "读取 JSON";
  if (result === "执行中" || result === "测试中") return "排队中";
  if (result === "已完成") return "不通过";
  if ((EXECUTION_STATUS_LABELS as readonly string[]).includes(result)) return result;
  return result;
}

export function resultFromCompareJson(raw: string | null | undefined): string {
  if (!raw?.trim()) return "已完成";
  try {
    const parsed = JSON.parse(raw) as { result?: unknown };
    if (parsed.result === "通过" || parsed.result === "不通过") return parsed.result;
  } catch {
    /* ignore */
  }
  return "已完成";
}

export const TASK_TYPE_LABEL: Record<TaskType, string> = {
  data_upload: "上传",
  projection: "投图",
  export: "导出",
};

export const TASK_TYPE_OPTIONS = [
  { value: "data_upload", label: "上传" },
  { value: "projection", label: "投图" },
  { value: "export", label: "导出" },
] as const;

export const UPLOAD_SUB_TYPE_LABEL: Record<UploadSubType, string> = {
  client: "客户端",
  cloud_upload: "云解析",
};

export const UPLOAD_SUB_TYPE_OPTIONS = [
  { value: "client", label: "客户端" },
  { value: "cloud_upload", label: "云解析" },
] as const;

export const TASK_TYPE_COUNT_ROWS = [
  { name: "模型数据预处理", taskType: "model-data-preprocess" },
  { name: "LLM分类（零件）", taskType: "llm-classify-part" },
  { name: "AI特征分析", taskType: "ai-feature-analysis" },
  { name: "AI分类（零件）", taskType: "ai-classify-part" },
  { name: "通用特征分析", taskType: "feature-analysis" },
  { name: "几何体转BREP+GLB", taskType: "stp-to-brep-glb" },
  { name: "零件总分类", taskType: "part-classify" },
  { name: "STP 转 GLB(零件)", taskType: "stp-to-glb-part" },
  { name: "体积计算", taskType: "calc-volume" },
  { name: "几何体拆分", taskType: "geometry-split" },
  { name: "CATIA 转 STP", taskType: "catia-to-stp" },
  { name: "读取 JSON 树", taskType: "read-json-tree" },
] as const;

export type ScheduleType = "daily" | "weekly" | "interval";
export type ScheduleTarget =
  | "client_upload"
  | "cloud_upload"
  | "projection"
  | "export"
  | "api_cases";

export interface ScheduledJob {
  id: number;
  task_id: number;
  task_name: string;
  task_deleted: boolean;
  catalog_run: boolean;
  target: ScheduleTarget | null;
  schedule_type: ScheduleType;
  hour: number | null;
  minute: number | null;
  weekday: number | null;
  interval_hours: number | null;
  enabled: boolean;
  rule: string;
  last_run_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ScheduleListResponse {
  items: ScheduledJob[];
  total: number;
  page: number;
  page_size: number;
}

export const WEEKDAY_OPTIONS = [
  { value: 0, label: "周一" },
  { value: 1, label: "周二" },
  { value: 2, label: "周三" },
  { value: 3, label: "周四" },
  { value: 4, label: "周五" },
  { value: 5, label: "周六" },
  { value: 6, label: "周日" },
] as const;

export const SCHEDULE_TYPE_OPTIONS = [
  { value: "daily", label: "每天" },
  { value: "weekly", label: "每周" },
  { value: "interval", label: "每隔" },
] as const;

export const SCHEDULE_TARGET_OPTIONS = [
  { value: "api_cases", label: "接口自动化测试" },
] as const;

/** 定时任务类型 → 查看报告的独立页面路由（新标签页打开） */
export const SCHEDULE_REPORT_PATHS: Partial<Record<ScheduleTarget, string>> = {
  api_cases: "/schedules/apitest_report",
};

/** 执行记录列表：任务类型筛选（与列表展示粒度一致） */
export const EXECUTION_TARGET_FILTER_OPTIONS = [
  { value: "client_upload", label: "上传/客户端" },
  { value: "cloud_upload", label: "上传/云解析" },
  { value: "projection", label: "投图" },
  { value: "export", label: "导出" },
] as const;

/** 执行记录列表：定时巡检 / 手工 */
export const EXECUTION_SOURCE_FILTER_OPTIONS = [
  { value: "schedule", label: "定时巡检" },
  { value: "manual", label: "手工任务" },
] as const;

export function taskTypeDisplay(task: Pick<Task, "type" | "sub_type">): string {
  const label = TASK_TYPE_LABEL[task.type];
  if (task.type === "data_upload" && task.sub_type) {
    return `${label}/${UPLOAD_SUB_TYPE_LABEL[task.sub_type]}`;
  }
  return label;
}

// ===== 接口管理 / 接口测试 =====

export type HttpMethod = "GET" | "POST" | "PUT" | "DELETE" | "PATCH" | "HEAD" | "OPTIONS";

export interface ApiKeyValue {
  key: string;
  value: string;
  enabled: boolean;
}

export type DatabaseType = "mysql" | "postgresql";
export type DatabaseEnvironment = "default" | "local_mock" | "cloud_mock" | "test" | "production";
export interface DatabaseSSHConfig {
  enabled: boolean; host: string; port: number; username: string;
  auth_method: "password" | "private_key"; fingerprint: string;
  password?: string; private_key?: string; passphrase?: string;
  password_configured?: boolean; private_key_configured?: boolean; passphrase_configured?: boolean;
}
export interface DatabaseSSLConfig {
  enabled: boolean; verify: boolean; ca_cert: string; client_cert: string;
  client_key?: string; client_key_configured?: boolean;
}
export interface DatabaseProfile {
  host: string; port: number | null; username: string; database: string;
  password?: string; password_configured?: boolean;
  inherit_secrets_from_default?: boolean;
  ssh: DatabaseSSHConfig; ssl: DatabaseSSLConfig;
}
export interface DatabaseConnectionSummary {
  id: number; name: string; description: string; database_type: DatabaseType;
  version: number; created_at: string; updated_at: string;
}
export interface DatabaseConnection extends DatabaseConnectionSummary {
  profiles: Partial<Record<DatabaseEnvironment, DatabaseProfile>> & { default: DatabaseProfile };
}
export interface DatabaseConnectionInput {
  name: string; description: string; database_type: DatabaseType;
  profiles: DatabaseConnection["profiles"]; version?: number;
}
export interface DatabaseConnectionTestResult {
  ok: boolean; message: string; elapsed_ms: number;
}

export type ApiBodyMode = "none" | "json" | "text" | "form" | "xml" | "multipart";
export type ApiFormValueType = "number" | "string" | "array" | "boolean" | "file";

export interface ApiFormField extends ApiKeyValue {
  type?: ApiFormValueType;
  values?: string[];
  file_name?: string;
  file_path?: string;
  file_content_type?: string;
}

/** 接口 / 用例存储的请求配置（JSONB） */
export interface ApiRequestConfig {
  method?: HttpMethod;
  url?: string;
  params?: ApiKeyValue[];
  headers?: ApiKeyValue[];
  body_mode?: ApiBodyMode;
  body_text?: string;
  form?: ApiFormField[];
  timeout?: number;
  verify_ssl?: boolean;
  /** Present (including an empty list) means these replace legacy assertions. */
  post_operations?: ApiPostOperation[];
  pre_operations?: ApiPreOperation[];
}

export interface DatabaseOperationConfig {
  operation_name?: string;
  connection_id?: number | null;
  sql?: string;
}

export interface ApiPreOperation extends DatabaseOperationConfig {
  id: string;
  type: "database" | "wait";
  enabled: boolean;
  wait_seconds: number;
}

export interface ApiPreOperationResult {
  id: string; type: ApiPreOperation["type"]; passed: boolean | null; detail: string;
  skipped?: boolean; elapsed_ms?: number; wait_seconds?: number; name?: string;
  database_result?: DatabaseOperationResult;
}

export interface ApiPostOperation extends DatabaseOperationConfig {
  id: string;
  type: "assertion" | "extract" | "database";
  enabled: boolean;
  source: "status" | "json" | "header" | "body" | "database";
  path: string;
  op: "eq" | "ne" | "contains" | "gt" | "lt" | "exists";
  value: string;
  name: string;
}

export interface DatabaseOperationResult {
  connection_id: number;
  connection_name: string;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  affected_rows: number;
  truncated: boolean;
  elapsed_ms: number;
}

export interface ApiPostOperationResult {
  id: string;
  type: ApiPostOperation["type"];
  passed: boolean | null;
  detail: string;
  name?: string;
  value?: unknown;
  database_result?: DatabaseOperationResult;
}

export interface ApiInterface {
  id: number;
  name: string;
  method: HttpMethod;
  url: string;
  config: ApiRequestConfig;
  schema?: Record<string, unknown> | null;
  created_at: string;
  updated_at: string;
  /** 乐观锁基准值（含微秒）。保存时原样回传给后端，禁止用 JS Date 解析（JS 只到毫秒） */
  updated_at_token: string;
}

export interface ApiInterfaceListResponse {
  items: ApiInterface[];
  total: number;
  page: number;
  page_size: number;
}

export interface AssertionCheck {
  id: string;
  path: string;
  op: "eq" | "ne" | "contains" | "gt" | "lt" | "exists";
  value: string;
}

export interface ApiAssertions {
  expected_status: "200" | "success" | "fail" | "";
  checks: AssertionCheck[];
}

export interface ApiTestCase {
  id: number;
  interface_id: number;
  name: string;
  config: ApiRequestConfig;
  assertions?: ApiAssertions;
  /** 最近一次一键运行或定时运行的断言结果；空表示还没验证 */
  verification_status?: "passed" | "failed" | null;
  created_at: string;
  updated_at: string;
  /** 乐观锁基准值（含微秒）。保存时原样回传给后端，禁止用 JS Date 解析（JS 只到毫秒） */
  updated_at_token: string;
}

export interface ScenarioStep {
  id: string; case_id: number; enabled: boolean;
  case_name: string; interface_id: number | null; interface_name: string;
  method: HttpMethod; url: string; missing: boolean; outputs: string[];
}
export interface IntegrationScenarioSummary {
  id: number; name: string; description: string; priority: string; group_name: string;
  version: number; step_count: number; created_at: string; updated_at: string;
}
export interface IntegrationScenario extends IntegrationScenarioSummary {
  steps: ScenarioStep[]; variables: Record<string, unknown>;
}
export interface IntegrationScenarioInput {
  name: string; description: string; priority: string; group_name: string;
  variables: Record<string, unknown>; steps: Array<Pick<ScenarioStep, "id" | "case_id" | "enabled">>; version?: number;
}
export type IntegrationStatus = "queued" | "running" | "passed" | "failed" | "cancelled" | "skipped";
export interface IntegrationRunSummary {
  id: number; scenario_id: number; scenario_name: string; status: IntegrationStatus;
  cancel_requested: boolean; error: string | null; created_at: string;
  started_at: string | null; finished_at: string | null; total: number; passed: number; failed: number;
}
export interface IntegrationStepResult {
  id: string; case_id: number; case_name: string; interface_name: string; status: IntegrationStatus;
  error?: string; elapsed_ms?: number; status_code?: number; body?: string; truncated?: boolean;
  request?: Record<string, unknown>; headers?: Record<string, unknown>;
  variables?: Record<string, unknown>; post_operation_results?: ApiPostOperationResult[];
  pre_operation_results?: ApiPreOperationResult[];
}
export interface IntegrationRun extends IntegrationRunSummary {
  results: IntegrationStepResult[]; variables: Record<string, unknown>;
}

export type RequirementReviewStatus = "queued" | "running" | "completed" | "failed" | "cancelled";
export interface RequirementFile {
  id: string; name: string; size: number; characters: number; segments: number; warnings: string[];
}
export interface RequirementEvidence { source_id: string; quote: string; filename: string; location: string }
export interface RequirementIssue {
  id: string; title: string; severity: "high" | "medium" | "low"; category: string;
  needs_confirmation: boolean; evidence_verified: boolean; evidence: RequirementEvidence[];
  problem: string; impact: string; suggestion: string; questions: string[]; acceptance_examples: string[];
}
export interface RequirementReport {
  issues: RequirementIssue[]; open_questions: string[];
  counts: Record<"high" | "medium" | "low", number>; confirmation_count: number;
}
export interface RequirementReviewSummary {
  id: number; title: string; description: string; files: RequirementFile[]; status: RequirementReviewStatus;
  model_name: string; error: string | null; cancel_requested: boolean;
  created_at: string; started_at: string | null; finished_at: string | null;
  issue_count: number; counts: Partial<Record<"high" | "medium" | "low", number>>;
}
export interface RequirementReview extends RequirementReviewSummary { result: Partial<RequirementReport> }
export interface RequirementSource { id: string; file_id: string; filename: string; location: string; text: string }
export interface RequirementCapabilities {
  extensions: string[]; max_files: number; max_file_bytes: number; max_total_bytes: number;
  max_text_characters: number; model_ready: boolean; model_name: string; error: string | null;
}

export const HTTP_METHOD_OPTIONS: { value: HttpMethod; label: HttpMethod }[] = [
  { value: "GET", label: "GET" },
  { value: "POST", label: "POST" },
  { value: "PUT", label: "PUT" },
  { value: "DELETE", label: "DELETE" },
  { value: "PATCH", label: "PATCH" },
  { value: "HEAD", label: "HEAD" },
  { value: "OPTIONS", label: "OPTIONS" },
];

export const HTTP_METHOD_COLOR: Record<HttpMethod, string> = {
  GET: "green",
  POST: "blue",
  PUT: "orange",
  DELETE: "red",
  PATCH: "purple",
  HEAD: "cyan",
  OPTIONS: "geekblue",
};
export type CodeReviewStatus = "draft" | "queued" | "pulling" | "reviewing" | "stopping" | "stopped" | "completed" | "partial" | "skipped" | "failed";

export type CodeReviewInput =
  | { mode: "mr"; mr_url: string }
  | { mode: "commit"; repository_url: string; branch: string; sha: string };

export interface CodeReviewSummary {
  id: number;
  project: string;
  mode: CodeReviewInput["mode"];
  mr_iid: number | null;
  mr_url: string;
  branch: string | null;
  title: string;
  base_sha: string;
  head_sha: string;
  status: CodeReviewStatus;
  error: string | null;
  created_at: string;
  finding_count: number;
}

export interface CodeReviewFinding {
  path: string;
  severity: string;
  category: string;
  content: string;
  start_line: number | null;
  end_line: number | null;
  suggestion: string;
}

export interface CodeReviewDetail extends CodeReviewSummary {
  result: Partial<{
    review_status: string;
    findings: CodeReviewFinding[];
    impact: string;
    impact_status: string;
    impact_completion: string;
    reviewed_files: number | null;
    completed_files: number | null;
    failed_files: number | null;
    recovered_files: number | null;
    review_failure_reasons: string[];
    impact_stop_reason: string;
    impact_source: string;
    truncated: boolean;
  }>;
}

export interface GitLabSettings {
  base_url: string;
  projects: string[];
  allow_token_projects: boolean;
  default_base_url: string;
  default_projects: string[];
  effective_base_url: string;
  effective_projects: string[] | null;
  token_configured: boolean;
}

export interface GitLabSettingsInput {
  base_url?: string;
  projects?: string[];
  allow_token_projects?: boolean;
  access_token?: string;
  clear_token?: boolean;
}
