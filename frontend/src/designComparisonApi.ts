import { ApiError, notifyAuthExpired } from "./api";

export type ComparisonStatus = "draft" | "ready" | "captured" | "queued" | "running" | "completed" | "failed";
export interface Region { x: number; y: number; width: number; height: number }
export interface DesignIssue {
  id: number;
  category: "layout" | "size" | "spacing" | "alignment" | "shape" | "missing" | "extra" | "typography" | "content" | "color" | "asset" | "state";
  severity: "high" | "medium" | "low";
  title: string;
  location: string;
  expected: string;
  actual: string;
  suggestion: string;
  design_region: Region | null;
  actual_region: Region | null;
  source?: "dom" | "visual";
  requires_review?: boolean;
  measurement?: DomMeasurement;
  dynamic_anomaly?: string;
}
export interface DynamicDisplayCheck {
  node_id: string; name: string; selector: string; kind: "image" | "time" | "text";
  allowed_changes: string; display_checks: string[]; expected_format: string;
  verdict: "normal" | "issue" | "uncertain"; problem_type: string; reason: string;
}
export interface DomMeasurement {
  node_id: string; name: string; selector: string; metric: string; property: string;
  expected: unknown; actual: unknown; delta: number | null; unit: string; passed: boolean;
}
export interface PixelRegion {
  id: string; name: string; kind: "component" | "grid";
  x: number; y: number; width: number; height: number;
  compared_pixels: number; different_pixels: number; ignored_pixels: number; diff_percent: number | null;
  ssim: number | null; ssim_samples: number;
}
export interface PixelDifference {
  status: "completed"; width: number; height: number; design_size: number[]; actual_size: number[];
  version: string; color_threshold: number; total_pixels: number; compared_pixels: number;
  different_pixels: number; ignored_pixels: number; diff_percent: number | null;
  ssim: number | null; ssim_samples: number; ssim_window: number; regions: PixelRegion[]; warnings: string[];
}
export interface CaptureTarget { figma_url: string; root_selector: string; bindings: Record<string, string>; auto_ignore_dynamic?: boolean; dynamic_selectors?: string[] }
export interface AutomationDraft { task_id: number | null; revision: string; targets: CaptureTarget[]; tolerance: number }
export interface AutomationTask { id: number; title: string; revision: string; steps: { index: number; name: string; kind: string }[]; ready?: boolean; unavailable_reason?: string; record_status?: string }
export interface ComparisonResult {
  pixel_diff?: PixelDifference;
  dynamic_review?: { status: "not_applicable" | "not_run" | "completed" | "partial"; total: number; reviewed: number; checks: DynamicDisplayCheck[] };
  summary?: string; issues?: DesignIssue[]; warnings?: string[]; limitation?: string;
  scope?: string[]; excluded?: string[];
  measurements?: DomMeasurement[];
  pending?: { node_id: string; name: string; reason: string; kind: string }[];
  coverage?: { total_nodes: number; matched_nodes: number; properties: number; pending: number };
  counts?: Record<DesignIssue["severity"], number>; visual_checked?: boolean; visual_summary?: string;
  ignored_dynamic?: { node_id: string; name: string; selector: string; rules: string[]; content: string[] }[];
  dynamic_rules?: { rule: string; matches: number; automatic: boolean }[];
}
export interface ComparisonPage extends CaptureTarget {
  index: number; step_index: number; step_name: string; design: ComparisonSummary["design"]; screenshot: ComparisonSummary["screenshot"];
  status: string; result: ComparisonResult;
  available_nodes: { id: string; name: string; type: string }[];
  dom_elements: { selector: string; name: string; tag: string }[];
}
export interface ComparisonSummary {
  id: number;
  figma_url: string;
  image_name: string;
  status: ComparisonStatus;
  progress: string;
  design: { name?: string; width?: number; height?: number; version?: string };
  screenshot: { width?: number; height?: number; source?: string; ready?: boolean; captured_at?: string };
  automation?: { case_id: number | null; case_title: string; revision: string; run_id: number | null; capture_mode?: string; workflow?: string; stage?: "design" | "capture" | "compare"; operation_id?: string; demo?: boolean; targets: CaptureTarget[]; tolerance: number };
  page_count?: number;
  model_name: string;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  issue_count: number;
  counts: Record<DesignIssue["severity"], number>;
}
export interface Comparison extends ComparisonSummary {
  result: ComparisonResult;
  pages?: ComparisonPage[];
}
export interface ComparisonCapabilities {
  ready: boolean;
  figma_ready: boolean;
  model_ready: boolean;
  automation_allowed: boolean;
  errors: string[];
  model_name: string;
  max_image_bytes: number;
  scope: string[];
  excluded: string[];
  limitation: string;
}
const ROOT = "/api/design-comparisons";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(ROOT + path, { credentials: "include", cache: "no-store", ...init });
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    notifyAuthExpired(response);
    const detail = typeof data.detail === "string" ? data.detail : data.detail?.[0]?.msg || "UI对比测试请求失败";
    throw new ApiError(response.status, detail);
  }
  return data as T;
}
export const fetchComparisonCapabilities = (signal?: AbortSignal) => request<ComparisonCapabilities>("/capabilities", { signal });
export const fetchComparisons = (page: number, signal?: AbortSignal) => request<{ items: ComparisonSummary[]; total: number; active: ComparisonSummary | null }>(`?page=${page}&page_size=10`, { signal });
export const fetchComparison = (id: number, signal?: AbortSignal) => request<Comparison>(`/${id}`, { signal });
export const deleteComparison = (id: number) => request<void>(`/${id}`, { method: "DELETE" });
export const comparisonImageUrl = (id: number, side: "design" | "screenshot" | "diff", pageIndex = 0) => `${ROOT}/${id}/images/${side}?page_index=${pageIndex}`;
export const fetchAutomationTasks = (keyword: string, signal?: AbortSignal) => request<{ items: AutomationTask[] }>(`/automation/tasks?keyword=${encodeURIComponent(keyword)}`, { signal });
export const fetchAutomationTask = (id: number, signal?: AbortSignal) => request<AutomationTask>(`/automation/tasks/${id}`, { signal });
export const createAutomationComparison = (draft: AutomationDraft) => request<Comparison>("/automation", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(draft) });
export const prepareComparison = (id: number, signal?: AbortSignal) => request<Comparison>(`/${id}/prepare`, { method: "POST", signal });
export const captureComparison = (id: number) => request<Comparison>(`/${id}/capture`, { method: "POST" });
export const analyseComparison = (id: number) => request<Comparison>(`/${id}/compare`, { method: "POST" });
export const saveDomBindings = (id: number, pageIndex: number, bindings: Record<string, string>) => request<Comparison>(`/${id}/dom-bindings`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ page_index: pageIndex, bindings }) });
export async function downloadComparisonReport(id: number) {
  const response = await fetch(`${ROOT}/${id}/report`, { credentials: "include" });
  if (!response.ok) {
    notifyAuthExpired(response);
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : "下载报告失败");
  }
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `UI对比测试报告-${id}.html`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
