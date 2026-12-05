import { BUSINESS_HISTORY_PAGE_SIZE } from "./businessHistory";
import { ApiError, notifyAuthExpired } from "./api";

export type BusinessTestKind = "generate" | "review";
export type BusinessTestStatus = "queued" | "running" | "completed" | "failed" | "cancelled";
export interface BusinessCase {
  id: string; name: string; steps: string[] | string; expected: string[] | string;
  method?: string; scenario?: string; origin?: "original" | "generated" | "revised" | "supplement"; needs_confirmation?: boolean;
}
export interface BusinessFinding { case_id: string; problem: string; suggestion: string }
export interface BusinessCoverage { scenario: string; focus: string[]; methods: string[]; case_count: number }
export interface BusinessTestSummary {
  id: number; kind: BusinessTestKind; title: string; description: string;
  files: { name: string; size: number; kind?: string; warnings?: string[] }[];
  status: BusinessTestStatus; progress: { stage?: string; completed?: number; total?: number };
  model_name: string; error: string | null; cancel_requested: boolean;
  created_at: string; finished_at: string | null; case_count: number; original_count: number;
  revised_count: number; supplement_count: number; finding_count: number;
}
export interface BusinessTestJob extends BusinessTestSummary {
  result: { summary?: string; cases?: BusinessCase[]; findings?: BusinessFinding[]; coverage?: BusinessCoverage[]; questions?: string[]; coverage_summary?: { total_rules: number; covered_rules: number; p0_cases: number; gaps: string[]; untraced_cases: string[] } };
}
export interface BusinessCapabilities {
  requirement_extensions: string[]; case_extensions: string[]; max_files: number; max_file_bytes: number;
  max_cases: number; methods: string[]; model_ready: boolean; model_name: string; error: string | null;
}
export interface BusinessImportPreview { case_count: number; source_count: number; items: BusinessCase[] }

const ROOT = "/api/business-tests";
async function response(path: string, init?: RequestInit) {
  const result = await fetch(ROOT + path, { credentials: "include", ...init });
  if (!result.ok) {
    notifyAuthExpired(result);
    const data = await result.json().catch(() => ({}));
    throw new ApiError(result.status, typeof data.detail === "string" ? data.detail : data.detail?.[0]?.msg || "请求失败，请稍后重试");
  }
  return result;
}
async function json<T>(path: string, init?: RequestInit): Promise<T> {
  return (await response(path, init)).json() as Promise<T>;
}
export const businessCapabilities = () => json<BusinessCapabilities>("/capabilities");
export const businessJobs = (kind: BusinessTestKind, page: number) => json<{ items: BusinessTestSummary[]; total: number }>(`/jobs?kind=${kind}&page=${page}&page_size=${BUSINESS_HISTORY_PAGE_SIZE}`);
export const businessJob = (id: number) => json<BusinessTestJob>(`/jobs/${id}`, { cache: "no-store" });
export const cancelBusinessJob = (id: number) => json<BusinessTestJob>(`/jobs/${id}/cancel`, { method: "POST" });
export const retryBusinessJob = (id: number) => json<BusinessTestJob>(`/jobs/${id}/retry`, { method: "POST" });
export async function deleteBusinessJob(id: number) { await response(`/jobs/${id}`, { method: "DELETE" }); }
export const createBusinessJob = (data: FormData) => json<BusinessTestJob>("/jobs", { method: "POST", body: data });
export function previewBusinessCases(file: File) {
  const data = new FormData(); data.append("case_file", file);
  return json<BusinessImportPreview>("/imports/preview", { method: "POST", body: data });
}
export async function downloadBusinessCases(id?: number) {
  const result = await response(id === undefined ? "/template" : `/jobs/${id}/export`);
  const blob = await result.blob(), url = URL.createObjectURL(blob);
  const link = document.createElement("a"); link.href = url;
  link.download = id === undefined ? "业务测试用例模板.xlsx" : `全量用例-${id}.xlsx`;
  document.body.appendChild(link); link.click(); link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
