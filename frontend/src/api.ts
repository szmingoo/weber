import { BUSINESS_HISTORY_PAGE_SIZE } from "./businessHistory";
import type { ScanDetail, ScanInput, ScanKind, ScanRow } from "./codeScan";
import type {
  ApiAssertions,
  ApiInterface,
  ApiInterfaceListResponse,
  ApiRequestConfig,
  HttpMethod,
  ApiPostOperation,
  ApiPostOperationResult,
  ApiPreOperation,
  ApiPreOperationResult,
  DatabaseConnection,
  DatabaseConnectionSummary,
  DatabaseConnectionInput,
  DatabaseConnectionTestResult,
  DatabaseEnvironment,
  DatabaseProfile,
  DatabaseType,
  ApiTestCase,
  IntegrationScenario,
  IntegrationScenarioSummary,
  IntegrationScenarioInput,
  IntegrationRun,
  IntegrationRunSummary,
  CodeReviewDetail,
  CodeReviewInput,
  CodeReviewSummary,
  GitLabSettings,
  GitLabSettingsInput,
  RequirementCapabilities,
  RequirementReview,
  RequirementReviewSummary,
  RequirementSource,
  DashboardStats,
  ExecutionListResponse,
  ScheduleListResponse,
  ScheduledJob,
  ScheduleTarget,
  ScheduleType,
  TaskReportResponse,
  TypeCounts,
} from "./types";

export class ApiError extends Error {
  status: number;
  detail: string;
  /** 后端结构化错误码：stale=数据已被他人修改（乐观锁冲突） */
  code: string;

  constructor(status: number, detail: string, code = "") {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.code = code;
  }
}

export function notifyAuthExpired(response: Response) {
  if (response.status === 401) window.dispatchEvent(new CustomEvent("auth:expired"));
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  if (response.status === 204) {
    return undefined as T;
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/api/auth/")) notifyAuthExpired(response);
    const raw = (data as { detail?: unknown })?.detail;
    const rawObject = typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : null;
    const detail =
      typeof raw === "string" ? raw : String(rawObject?.message ?? "请求失败");
    const code = rawObject ? String(rawObject.code ?? "") : "";
    throw new ApiError(response.status, detail, code);
  }
  return data as T;
}

let harnessSessionRequest: Promise<{ url: string }> | null = null;

const REQUIREMENT_REVIEWS_URL = "/api/requirement-reviews";
const CODE_REVIEWS_URL = "/api/code-reviews";
const GITLAB_SETTINGS_URL = "/api/project-config/gitlab";

export const scanApi = {
  list: (kind: ScanKind, page: number, signal: AbortSignal) =>
    request<{ items: ScanRow[]; total: number }>(`/api/code-scans/${kind}?page=${page}`, { signal, cache: "no-store" }),
  capabilities: (kind: ScanKind, signal: AbortSignal) =>
    request<{ ready: boolean; error: string | null }>(`/api/code-scans/${kind}/capabilities`, { signal }),
  detail: (kind: ScanKind, id: number, signal?: AbortSignal) =>
    request<ScanDetail>(`/api/code-scans/${kind}/${id}`, { signal, cache: "no-store" }),
  create: (kind: ScanKind, values: ScanInput) =>
    request<ScanRow>(`/api/code-scans/${kind}`, { method: "POST", body: JSON.stringify(values) }),
  start: (kind: ScanKind, id: number) => request<ScanRow>(`/api/code-scans/${kind}/${id}/start`, { method: "POST" }),
  remove: (kind: ScanKind, id: number) => request<void>(`/api/code-scans/${kind}/${id}`, { method: "DELETE" }),
};

export const fetchCodeReviewCapabilities = (signal?: AbortSignal) =>
  request<{ ready: boolean; error: string | null }>(`${CODE_REVIEWS_URL}/capabilities`, { signal });
export const fetchCodeReviews = (page: number, signal?: AbortSignal) =>
  request<{ items: CodeReviewSummary[]; total: number }>(`${CODE_REVIEWS_URL}?page=${page}`, { cache: "no-store", signal });
export const fetchCodeReview = (id: number, signal?: AbortSignal) =>
  request<CodeReviewDetail>(`${CODE_REVIEWS_URL}/${id}`, { cache: "no-store", signal });
export const createCodeReview = (target: CodeReviewInput) =>
  request<CodeReviewDetail>(CODE_REVIEWS_URL, { method: "POST", body: JSON.stringify(target) });
export const startCodeReview = (id: number) =>
  request<CodeReviewDetail>(`${CODE_REVIEWS_URL}/${id}/start`, { method: "POST" });
export const stopCodeReview = (id: number) =>
  request<CodeReviewSummary>(`${CODE_REVIEWS_URL}/${id}/stop`, { method: "POST" });
export const deleteCodeReview = (id: number) =>
  request<void>(`${CODE_REVIEWS_URL}/${id}`, { method: "DELETE" });
export const fetchGitLabSettings = (signal?: AbortSignal) =>
  request<GitLabSettings>(GITLAB_SETTINGS_URL, { cache: "no-store", signal });
export const fetchGitLabToken = () =>
  request<{ secret: string }>(`${GITLAB_SETTINGS_URL}/secret`, { cache: "no-store" });
export const saveGitLabSettings = (value: GitLabSettingsInput) =>
  request<GitLabSettings>(GITLAB_SETTINGS_URL, { method: "PUT", body: JSON.stringify(value) });
export const testGitLabSettings = (value: GitLabSettingsInput) =>
  request<{ ok: boolean }>(`${GITLAB_SETTINGS_URL}/test`, { method: "POST", body: JSON.stringify(value) });

export const fetchRequirementCapabilities = () => request<RequirementCapabilities>(`${REQUIREMENT_REVIEWS_URL}/capabilities`);
export const fetchRequirementReviews = (page = 1) => request<{ items: RequirementReviewSummary[]; total: number }>(`${REQUIREMENT_REVIEWS_URL}?page=${page}&page_size=${BUSINESS_HISTORY_PAGE_SIZE}`);
export const fetchRequirementReview = (id: number) => request<RequirementReview>(`${REQUIREMENT_REVIEWS_URL}/${id}`, { cache: "no-store" });
export const fetchRequirementSources = (id: number) => request<{ items: RequirementSource[] }>(`${REQUIREMENT_REVIEWS_URL}/${id}/sources`, { cache: "no-store" });
export const cancelRequirementReview = (id: number) => request<RequirementReview>(`${REQUIREMENT_REVIEWS_URL}/${id}/cancel`, { method: "POST" });
export const retryRequirementReview = (id: number) => request<RequirementReview>(`${REQUIREMENT_REVIEWS_URL}/${id}/retry`, { method: "POST" });
export const deleteRequirementReview = (id: number) => request<void>(`${REQUIREMENT_REVIEWS_URL}/${id}`, { method: "DELETE" });
export async function createRequirementReview(description: string, files: File[], title?: string) {
  const form = new FormData(); form.append("description", description);
  if (title) form.append("title", title);
  files.forEach((file) => form.append("files", file));
  const response = await fetch(REQUIREMENT_REVIEWS_URL, { method: "POST", credentials: "include", body: form });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    notifyAuthExpired(response);
    throw new ApiError(response.status, typeof data.detail === "string" ? data.detail : data.detail?.[0]?.msg || "提交评审失败");
  }
  return data as RequirementReview;
}

const INTEGRATION_URL = "/api/integration-tests";
export const fetchIntegrationScenarios = () => request<IntegrationScenarioSummary[]>(`${INTEGRATION_URL}/scenarios`);
export const fetchIntegrationScenario = (id: number) => request<IntegrationScenario>(`${INTEGRATION_URL}/scenarios/${id}`);
export const saveIntegrationScenario = (input: IntegrationScenarioInput, id?: number) => request<IntegrationScenario>(`${INTEGRATION_URL}/scenarios${id == null ? "" : `/${id}`}`, { method: id == null ? "POST" : "PUT", body: JSON.stringify(input) });
export const deleteIntegrationScenario = (id: number) => request<void>(`${INTEGRATION_URL}/scenarios/${id}`, { method: "DELETE" });
export const startIntegrationRun = (id: number) => request<IntegrationRunSummary>(`${INTEGRATION_URL}/scenarios/${id}/runs`, { method: "POST" });
export const fetchIntegrationRuns = (id: number) => request<IntegrationRunSummary[]>(`${INTEGRATION_URL}/scenarios/${id}/runs`);
export const fetchIntegrationRun = (id: number) => request<IntegrationRun>(`${INTEGRATION_URL}/runs/${id}`, { cache: "no-store" });
export const cancelIntegrationRun = (id: number) => request<IntegrationRunSummary>(`${INTEGRATION_URL}/runs/${id}/cancel`, { method: "POST" });

const DATABASE_CONNECTIONS_URL = "/api/project-config/database-connections";
export function fetchDatabaseConnections(q: string, page: number, pageSize = 20) {
  return request<{ items: DatabaseConnectionSummary[]; total: number }>(`${DATABASE_CONNECTIONS_URL}?${new URLSearchParams({ q, page: String(page), page_size: String(pageSize) })}`);
}
export function fetchDatabaseConnection(id: number) {
  return request<DatabaseConnection>(`${DATABASE_CONNECTIONS_URL}/${id}`, { cache: "no-store" });
}
export function saveDatabaseConnection(payload: DatabaseConnectionInput, id?: number) {
  return request<DatabaseConnection>(`${DATABASE_CONNECTIONS_URL}${id == null ? "" : `/${id}`}`, { method: id == null ? "POST" : "PUT", body: JSON.stringify(payload) });
}
export function deleteDatabaseConnection(id: number) {
  return request<void>(`${DATABASE_CONNECTIONS_URL}/${id}`, { method: "DELETE" });
}
export function testDatabaseConnection(payload: { database_type: DatabaseType; profile: DatabaseProfile; connection_id?: number; environment: DatabaseEnvironment }) {
  return request<DatabaseConnectionTestResult>(`${DATABASE_CONNECTIONS_URL}/test`, { method: "POST", body: JSON.stringify(payload) });
}

export type SqlGeneratorConnection = Pick<DatabaseConnectionSummary, "id" | "name" | "database_type">;
export type SqlGenerationInput = { connection_id: number; description: string; tables?: string };
export type SqlGenerationResult = { sql: string; clarification: string };

export const fetchSqlGeneratorConnections = (signal?: AbortSignal) =>
  request<{ items: SqlGeneratorConnection[] }>("/api/sql-generator/connections", { cache: "no-store", signal });
export const generateSql = (input: SqlGenerationInput, signal?: AbortSignal) =>
  request<SqlGenerationResult>("/api/sql-generator/generate", {
    method: "POST", body: JSON.stringify(input), signal,
  });

export interface ExplorationInput {
  url: string;
  max_actions: number;
  max_seconds: number;
}

export interface ExplorationRun extends ExplorationInput {
  id: number;
  status: "queued" | "running" | "completed" | "failed";
  error: string | null;
  report_ready: boolean;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

const EXPLORATORY_URL = "/api/exploratory-tests";
export const fetchExplorationCapabilities = (signal?: AbortSignal) =>
  request<{ ready: boolean }>(`${EXPLORATORY_URL}/capabilities`, { signal, cache: "no-store" });
export const fetchExplorationRuns = (page: number, signal?: AbortSignal) =>
  request<{ items: ExplorationRun[]; total: number }>(`${EXPLORATORY_URL}/runs?page=${page}`, { signal, cache: "no-store" });
export const startExploration = (values: ExplorationInput & { username?: string; password?: string; login_url?: string }) =>
  request<ExplorationRun>(`${EXPLORATORY_URL}/runs`, { method: "POST", body: JSON.stringify(values) });
export const explorationReportUrl = (id: number) => `${EXPLORATORY_URL}/runs/${id}/report`;

export function fetchHarnessSession() {
  if (!harnessSessionRequest) {
    harnessSessionRequest = request<{ url: string }>("/api/harness/session", { cache: "no-store" })
      .finally(() => {
        harnessSessionRequest = null;
      });
  }
  return harnessSessionRequest;
}

export interface VisibleModule { key: string; label: string; children?: VisibleModule[] }
export interface RoleModuleVisibility {
  available_modules: VisibleModule[];
  roles: { user: string[] };
}

export type ModelProvider = "local" | "deepseek" | "qwen" | "custom";
export type ModelKind = "model" | "text_model";
export interface ModelSettings {
  provider: ModelProvider;
  base_url: string;
  model: string;
  api_key_configured: boolean;
  context_window: number;
  max_tokens: number;
}
export interface FigmaSettings {
  access_token_configured: boolean;
  source: "platform" | "environment" | "none";
  figma_url: string;
}
export interface FigmaConnectionResult { ok: boolean; frame_name: string; message: string }
export const FIGMA_SETTINGS_CHANGED_KEY = "autotest:figma-settings-changed";
export interface RuntimeSettings {
  figma: FigmaSettings;
  model: ModelSettings;
  text_model: ModelSettings | null;
  dingtalk: {
    public_base_url: string;
    webhook_configured: boolean;
  };
}

export function fetchRoleModuleVisibility() {
  return request<RoleModuleVisibility>("/api/settings/module-visibility");
}

export function fetchRuntimeSettings() {
  return request<RuntimeSettings>("/api/settings/runtime");
}

export const fetchFigmaSettings = (signal?: AbortSignal) => request<{ figma: FigmaSettings }>("/api/settings/runtime/figma", { cache: "no-store", signal });
export async function updateFigmaSettings(payload: { access_token?: string; clear_access_token?: boolean; figma_url?: string }) {
  const result = await request<{ figma: FigmaSettings }>("/api/settings/runtime/figma", { method: "PUT", body: JSON.stringify(payload) });
  // Notify other tabs using a timestamp only; credentials stay out of browser storage.
  try { window.localStorage.setItem(FIGMA_SETTINGS_CHANGED_KEY, String(Date.now())); } catch { /* Focus/manual recheck remains available. */ }
  return result;
}
export const testFigmaSettings = (payload: { access_token?: string; figma_url: string }) => request<FigmaConnectionResult>("/api/settings/runtime/figma/test", { method: "POST", body: JSON.stringify(payload) });

export function fetchRuntimeSecret(secretName: ModelKind | "dingtalk" | "figma", signal?: AbortSignal) {
  return request<{ secret: string }>(`/api/settings/runtime/secrets/${secretName}`, { cache: "no-store", signal });
}

export function updateRoleModuleVisibility(role: "user", modules: string[]) {
  return request<{ modules: string[] }>(`/api/settings/module-visibility/${role}`, {
    method: "PUT",
    body: JSON.stringify({ modules }),
  });
}

interface ModelSettingsInput {
  provider: ModelProvider;
  base_url: string;
  model: string;
  context_window?: number;
  max_tokens?: number;
  api_key?: string;
  clear_api_key: boolean;
}

export interface ModelConnectionResult {
  ok: boolean;
  message: string;
  elapsed_ms: number;
  model?: ModelSettings;
  applied?: boolean;
}

export function testAndSaveModelSettings(payload: ModelSettingsInput, kind: ModelKind) {
  return request<ModelConnectionResult>(`/api/settings/runtime/${kind}/test?save=true`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateDingTalkSettings(payload: {
  public_base_url: string;
  webhook?: string;
  clear_webhook: boolean;
}) {
  return request<{ dingtalk: RuntimeSettings["dingtalk"] }>("/api/settings/runtime/dingtalk", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export const fetchDataComparisonEnvironments = () => request<import("./types").ComparisonEnvironmentSettings>("/api/project-config/comparison-environments", { cache: "no-store" });
export const saveDataComparisonEnvironment = (payload: Omit<import("./types").DataComparisonEnvironment, "id"> & { version: number }, id?: string) => request<import("./types").ComparisonEnvironmentSettings>(`/api/project-config/comparison-environments${id ? "/" + id : ""}`, { method: id ? "PUT" : "POST", body: JSON.stringify(payload) });
export const deleteDataComparisonEnvironment = (id: string, version: number) => request<import("./types").ComparisonEnvironmentSettings>(`/api/project-config/comparison-environments/${id}?version=${version}`, { method: "DELETE" });
export const selectDataComparisonEnvironments = (selected_ids: string[], version: number) => request<import("./types").ComparisonEnvironmentSettings>("/api/project-config/comparison-environments/selection", { method: "PUT", body: JSON.stringify({ selected_ids, version }) });

export function fetchDashboardStats() {
  return request<DashboardStats>("/api/dashboard/stats");
}

export function fetchExecutionReport(executionId: number) {
  return request<TaskReportResponse>(`/api/executions/${executionId}/report`);
}

export function fetchExecutions(params: {
  name?: string;
  result?: string;
  target?: string;
  source?: string;
  startDate?: string;
  endDate?: string;
  taskId?: number;
  scheduleId?: number;
  page?: number;
  pageSize?: number;
}) {
  const query = new URLSearchParams();
  if (params.name) query.set("name", params.name);
  if (params.result) query.set("result", params.result);
  if (params.target) query.set("target", params.target);
  if (params.source) query.set("source", params.source);
  if (params.startDate) query.set("start_date", params.startDate);
  if (params.endDate) query.set("end_date", params.endDate);
  if (params.taskId != null) query.set("task_id", String(params.taskId));
  if (params.scheduleId != null) query.set("schedule_id", String(params.scheduleId));
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  return request<ExecutionListResponse>(`/api/executions?${query.toString()}`);
}

export function fetchSchedules(params: { page?: number; pageSize?: number }) {
  const query = new URLSearchParams();
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  return request<ScheduleListResponse>(`/api/schedules?${query.toString()}`);
}

export function createSchedule(payload: {
  target: ScheduleTarget;
  schedule_type: ScheduleType;
  hour?: number | null;
  minute?: number | null;
  weekday?: number | null;
  interval_hours?: number | null;
  enabled?: boolean;
}) {
  return request<ScheduledJob>("/api/schedules", { method: "POST", body: JSON.stringify(payload) });
}

export function updateSchedule(
  id: number,
  payload: {
    schedule_type?: ScheduleType;
    hour?: number | null;
    minute?: number | null;
    weekday?: number | null;
    interval_hours?: number | null;
    enabled?: boolean;
  },
) {
  return request<ScheduledJob>(`/api/schedules/${id}`, { method: "PUT", body: JSON.stringify(payload) });
}

export function deleteSchedule(id: number) {
  return request<void>(`/api/schedules/${id}`, { method: "DELETE" });
}

// ===== 接口测试 =====

export interface ApiTestPair {
  key: string;
  value: string;
  enabled: boolean;
}

export interface ApiTestFilePart {
  name: string;
  filename: string;
  content_type: string;
  stored_path?: string;
  content_b64?: string;
}

export interface ApiTestFileUploadResult {
  filename: string;
  content_type: string;
  stored_path: string;
  size: number;
}

export interface ApiTestPayload {
  method: string;
  url: string;
  headers: ApiTestPair[];
  params: ApiTestPair[];
  body: string | null;
  body_mode?: "none" | "json" | "text" | "xml" | "form" | "multipart";
  timeout: number;
  verify_ssl: boolean;
  multipart_fields?: ApiTestPair[];
  files?: ApiTestFilePart[];
  interface_id?: number | null;
  post_operations?: ApiPostOperation[];
  pre_operations?: ApiPreOperation[];
}

export interface ApiTestResult {
  ok: boolean;
  status_code: number | null;
  reason: string | null;
  elapsed_ms: number | null;
  size: number;
  truncated: boolean;
  content_type: string | null;
  headers: Record<string, string>;
  body: string | null;
  body_base64: string | null;
  is_binary: boolean;
  error: string | null;
  post_operation_results?: ApiPostOperationResult[];
  variables?: Record<string, unknown>;
  post_operations_passed?: boolean | null;
  pre_operation_results?: ApiPreOperationResult[];
  pre_operations_passed?: boolean | null;
  request?: Record<string, unknown> | null;
}

function isSsePayload(payload: ApiTestPayload) {
  return payload.headers.some(
    (item) =>
      item.enabled &&
      ["accept", "content-type"].includes(item.key.trim().toLowerCase()) &&
      item.value.toLowerCase().includes("text/event-stream"),
  );
}

export function sendApiTest(
  payload: ApiTestPayload,
  stream?: {
    onMeta?: (partial: ApiTestResult) => void;
    onBody?: (body: string) => void;
  },
) {
  if (!stream || !isSsePayload(payload)) {
    return request<ApiTestResult>("/api/apitest/send", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }
  return readSseApiTest(payload, stream);
}

async function readSseApiTest(
  payload: ApiTestPayload,
  stream: {
    onMeta?: (partial: ApiTestResult) => void;
    onBody?: (body: string) => void;
  },
): Promise<ApiTestResult> {
  const response = await fetch("/api/apitest/send", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("application/x-ndjson") || !response.body) {
    const data = (await response.json().catch(() => ({}))) as ApiTestResult & { detail?: unknown };
    if (!response.ok) {
      notifyAuthExpired(response);
      const raw = data.detail;
      const detail = typeof raw === "string" ? raw : "请求失败";
      throw new ApiError(response.status, detail);
    }
    return data;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = "";
  let body = "";
  let result: ApiTestResult = {
    ok: false,
    status_code: null,
    reason: null,
    elapsed_ms: null,
    size: 0,
    truncated: false,
    content_type: null,
    headers: {},
    body: null,
    body_base64: null,
    is_binary: false,
    error: "SSE 响应中断",
  };

  const take = (line: string) => {
    if (!line.trim()) return;
    const event = JSON.parse(line) as {
      event?: string;
      ok?: boolean;
      status_code?: number;
      reason?: string;
      content_type?: string | null;
      headers?: Record<string, string>;
      text?: string;
      elapsed_ms?: number;
      size?: number;
      truncated?: boolean;
      error?: string | null;
      post_operation_results?: ApiPostOperationResult[];
      variables?: Record<string, unknown>;
      post_operations_passed?: boolean | null;
      pre_operation_results?: ApiPreOperationResult[];
      pre_operations_passed?: boolean | null;
      request?: Record<string, unknown> | null;
    };
    if (event.pre_operation_results) {
      result = { ...result, pre_operation_results: event.pre_operation_results, pre_operations_passed: event.pre_operations_passed ?? null };
    }
    if (event.request) result = { ...result, request: event.request };
    if (event.event === "pre_operations") {
      return;
    }
    if (event.event === "meta") {
      result = {
        ...result,
        ok: true,
        status_code: event.status_code ?? null,
        reason: event.reason ?? null,
        content_type: event.content_type ?? null,
        headers: event.headers ?? {},
        error: null,
        body: "",
      };
      stream.onMeta?.(result);
      return;
    }
    if (event.event === "chunk") {
      body += event.text ?? "";
      result = { ...result, body, size: body.length };
      stream.onBody?.(body);
      return;
    }
    if (event.event === "done") {
      result = {
        ...result,
        ok: true,
        elapsed_ms: event.elapsed_ms ?? result.elapsed_ms,
        size: event.size ?? body.length,
        truncated: Boolean(event.truncated),
        error: event.error ?? null,
        body,
        post_operation_results: event.post_operation_results ?? [],
        variables: event.variables ?? {},
        post_operations_passed: event.post_operations_passed ?? null,
      };
      return;
    }
    if (event.event === "error") {
      result = { ...result, ok: false, error: event.error || "请求失败", body };
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    pending += decoder.decode(value, { stream: true });
    const lines = pending.split("\n");
    pending = lines.pop() ?? "";
    for (const line of lines) take(line);
  }
  pending += decoder.decode();
  if (pending) take(pending);
  return result;
}

export function uploadApiTestFile(filename: string, content_type: string, content_b64: string) {
  return request<ApiTestFileUploadResult>("/api/apitest/files", {
    method: "POST",
    body: JSON.stringify({ filename, content_type, content_b64 }),
  });
}

// ===== 接口管理 =====

export function fetchInterfaces(params: { name?: string; url?: string; page?: number; pageSize?: number }) {
  const query = new URLSearchParams();
  if (params.name) query.set("name", params.name);
  if (params.url) query.set("url", params.url);
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  return request<ApiInterfaceListResponse>(`/api/interfaces?${query.toString()}`);
}

export function createApiInterface(payload: {
  name: string;
  method: string;
  url: string;
  config?: Record<string, unknown>;
  schema?: Record<string, unknown> | null;
}) {
  return request<ApiInterface>("/api/interfaces", { method: "POST", body: JSON.stringify(payload) });
}

export function parseApiInterfaceHar(filename: string, content_b64: string) {
  return request<{ items: { entry: number; name: string; method: string; url: string; config: Record<string, unknown> }[] }>("/api/interfaces/import-har", {
    method: "POST",
    body: JSON.stringify({ filename, content_b64 }),
  });
}

export interface SwaggerInterface {
  name: string;
  method: HttpMethod;
  path: string;
  path_params: { key: string; value: string }[];
  url: string;
  config: ApiRequestConfig;
  schema: Record<string, unknown> | null;
}

export function parseSwaggerInterfaces(document: string) {
  return request<{ items: SwaggerInterface[] }>("/api/interfaces/parse-swagger", { method: "POST", body: document });
}

export function importSwaggerInterfaces(items: Omit<SwaggerInterface, "path" | "path_params">[]) {
  return request<{ created: number }>("/api/interfaces/import-swagger", { method: "POST", body: JSON.stringify(items) });
}

export function updateApiInterface(
  id: number,
  payload: {
    name?: string;
    method?: string;
    url?: string;
    config?: Record<string, unknown>;
    schema?: Record<string, unknown> | null;
    /** 乐观锁基准值：来自 ApiInterface.updated_at_token，后端比对不一致返回 409 */
    base_updated_at?: string | null;
  },
) {
  return request<ApiInterface>(`/api/interfaces/${id}`, { method: "PUT", body: JSON.stringify(payload) });
}

/** 接口当前是否被别的操作占用（用例锁 / URL 锁任一被持有即忙碌） */
export function fetchInterfaceLockStatus(interfaceId: number) {
  return request<{ busy: boolean }>(`/api/interfaces/${interfaceId}/lock-status`);
}

export function deleteApiInterface(id: number) {
  return request<void>(`/api/interfaces/${id}`, { method: "DELETE" });
}

export function fetchApiCases(interfaceId: number) {
  return request<ApiTestCase[]>(`/api/interfaces/${interfaceId}/cases`);
}

export interface ApiCaseTypeGroup {
  key: string;
  label: string;
  group: string;
}

export function fetchApiCaseTypes() {
  return request<{ groups: Record<string, ApiCaseTypeGroup[]> }>("/api/interfaces/case-types");
}

export function generateApiCases(interfaceId: number, caseTypes?: string[]) {
  return request<{ created: number; items: ApiTestCase[] }>(
    `/api/interfaces/${interfaceId}/cases/generate`,
    { method: "POST", body: JSON.stringify({ case_types: caseTypes ?? [] }) },
  );
}

export function createApiCase(
  interfaceId: number,
  payload: { name: string; config: ApiRequestConfig; assertions?: ApiAssertions },
) {
  return request<ApiTestCase>(`/api/interfaces/${interfaceId}/cases`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deleteApiCase(caseId: number) {
  return request<void>(`/api/interfaces/cases/${caseId}`, { method: "DELETE" });
}

export function updateApiCaseAssertions(caseId: number, assertions: ApiAssertions, baseUpdatedAt?: string | null) {
  return request<ApiTestCase>(`/api/interfaces/cases/${caseId}`, {
    method: "PATCH",
    body: JSON.stringify({ assertions, base_updated_at: baseUpdatedAt ?? null }),
  });
}

export function updateApiCaseName(caseId: number, name: string, baseUpdatedAt?: string | null) {
  return request<ApiTestCase>(`/api/interfaces/cases/${caseId}`, {
    method: "PATCH",
    body: JSON.stringify({ name, base_updated_at: baseUpdatedAt ?? null }),
  });
}

export function updateApiCase(
  caseId: number,
  payload: {
    config?: ApiRequestConfig;
    assertions?: ApiAssertions;
    verification_status?: "passed" | "failed";
    /** 乐观锁基准值：来自 ApiTestCase.updated_at_token */
    base_updated_at?: string | null;
  },
) {
  return request<ApiTestCase>(`/api/interfaces/cases/${caseId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

// ===== 接口自动化定时巡检结果 =====
export interface ApiCaseRunItem {
  id: number;
  ran_at: string | null;
  total: number;
  passed: number;
  failed: number;
}
export interface ApiCaseRunListResponse {
  items: ApiCaseRunItem[];
  total: number;
}
export interface ApiCaseRunDetail extends ApiCaseRunItem {
  detail: Array<Record<string, unknown>>;
}
export function fetchApiCaseRuns(params: { page?: number; pageSize?: number; scheduleId?: number }) {
  const q = new URLSearchParams({ page: String(params.page ?? 1), page_size: String(params.pageSize ?? 20) });
  if (params.scheduleId != null) q.set("schedule_id", String(params.scheduleId));
  return request<ApiCaseRunListResponse>(`/api/apitest/runs?${q.toString()}`);
}
export function fetchApiCaseRun(id: number) {
  return request<ApiCaseRunDetail>(`/api/apitest/runs/${id}`);
}
export function runApiCasesNow(interfaceId?: number) {
  const query = interfaceId != null ? `?interface_id=${interfaceId}` : "";
  return request<ApiCaseRunDetail>(`/api/apitest/runs${query}`, { method: "POST" });
}

export interface AllApiCasesJob {
  id: string;
  status: "queued" | "running" | "completed" | "failed";
  total: number;
  completed: number;
  passed: number;
  failed: number;
  interface_name: string;
  run_id: number | null;
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

export function startAllApiCases() {
  return request<AllApiCasesJob>("/api/apitest/case-runs/all", { method: "POST" });
}

export function fetchLatestAllApiCasesJob() {
  return request<{ job: AllApiCasesJob | null; busy: boolean }>("/api/apitest/case-runs/all/latest");
}

// ===== 定时数据对比巡检（客户端上传）轮次结果 =====
export interface CatalogRunListItem {
  id: number;
  started_at: string;
  total: number;
  passed: number;
  failed: number;
  open: number;
}
export interface CatalogRunListResponse {
  items: CatalogRunListItem[];
  total: number;
}
export interface CatalogRunFileItem {
  id: number;
  data_name: string | null;
  execution_time: string | null;
  compare_json_result: string | null;
  type_counts?: TypeCounts;
  phase: string;
  result: string;
  online_engineering_id: string | null;
  offline_engineering_id: string | null;
}
export interface CatalogRunDetailResponse {
  id: number;
  started_at: string;
  total: number;
  page: number;
  page_size: number;
  items: CatalogRunFileItem[];
}
export function fetchCatalogRuns(params: { scheduleId: number; page?: number; pageSize?: number }) {
  const query = new URLSearchParams({
    schedule_id: String(params.scheduleId),
    page: String(params.page ?? 1),
    page_size: String(params.pageSize ?? 20),
  });
  return request<CatalogRunListResponse>(`/api/catalog-runs?${query.toString()}`);
}
export function fetchCatalogRun(
  runId: number,
  params?: { page?: number; pageSize?: number; result?: string },
) {
  const query = new URLSearchParams({
    page: String(params?.page ?? 1),
    page_size: String(params?.pageSize ?? 20),
  });
  if (params?.result) query.set("result", params.result);
  return request<CatalogRunDetailResponse>(`/api/catalog-runs/${runId}?${query.toString()}`);
}

// ===== 性能测试 =====

export interface PerfSample {
  seq: number;
  latency_ms: number;
  status: number;
  ok: boolean;
}

export interface PerfStepStats {
  step: number;
  concurrency: number;
  duration_ms: number;
  total_requests: number;
  qps: number;
  avg: number;
  p50: number;
  p95: number;
  p99: number;
  min: number;
  max: number;
  success_rate: number;
  error_count: number;
  sse?: {
    ttft: PerfLatencySummary | null;
    tpot: PerfLatencySummary | null;
    e2e: PerfLatencySummary | null;
  };
}

export interface PerfLatencySummary {
  avg: number;
  min: number;
  max: number;
  p95: number;
  p99: number;
}

export interface PerfSseMetrics {
  ttft: PerfLatencySummary | null;
  e2e: PerfLatencySummary | null;
  tpot: PerfLatencySummary | null;
  qps: number;
  error_count: number;
  error_rate: number;
}

export interface PerfStats {
  avg: number;
  min: number;
  max: number;
  p50: number;
  p95: number;
  p99: number;
  sse?: PerfSseMetrics;
}

export interface PerfRunView {
  id: string;
  status: "running" | "done" | "error" | "stopped";
  mode: "fixed" | "staircase";
  duration_ms: number;
  elapsed_ms: number;
  total_requests: number;
  error_count: number;
  success_rate: number;
  qps: number;
  current_concurrency: number;
  current_target: number | null;
  stats: PerfStats | null;
  sse?: PerfSseMetrics | null;
  steps: PerfStepStats[];
  errors: string[];
  config: Record<string, unknown>;
}

export interface PerfRunConfig {
  method: string;
  url: string;
  interface_id?: number | null;
  headers: ApiTestPair[];
  params: ApiTestPair[];
  body: string | null;
  timeout: number;
  verify_ssl: boolean;
  mode: "fixed" | "staircase";
  concurrency: number;
  duration_seconds: number;
  start_concurrency: number;
  step_seconds: number;
  step_increment: number;
  total_steps: number;
}

export interface PerfReport {
  id: number;
  interface_id: number;
  run_id: string;
  mode: "fixed" | "staircase";
  status: string;
  config: Record<string, unknown>;
  duration_ms: number;
  elapsed_ms: number;
  total_requests: number;
  error_count: number;
  success_rate: number;
  qps: number;
  stats: PerfStats | null;
  steps: PerfStepStats[];
  created_at: string;
}

export function startPerfRun(payload: PerfRunConfig) {
  return request<{ id: string; total_seconds: number; max_workers: number }>("/api/perftest/runs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getPerfRun(runId: string) {
  return request<PerfRunView>(`/api/perftest/runs/${runId}`);
}

export function stopPerfRun(runId: string) {
  return request<{ id: string; status: string }>(`/api/perftest/runs/${runId}/stop`, { method: "POST" });
}

export function listPerfReports(interfaceId: number, params?: { page?: number; pageSize?: number }) {
  const query = new URLSearchParams();
  query.set("page", String(params?.page ?? 1));
  query.set("page_size", String(params?.pageSize ?? 5));
  return request<{ items: PerfReport[]; total: number; page: number; page_size: number }>(
    `/api/perftest/interfaces/${interfaceId}/reports?${query.toString()}`,
  );
}
