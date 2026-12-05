import { ApiError, notifyAuthExpired } from "./api";

export interface BenchmarkSourceOption {
  id: number; name?: string; title?: string; kind?: "json" | "image"; filename?: string; record_status?: string;
}
export interface BenchmarkComparisonInput { name: string; benchmark_data_id: number; automation_case_id: number }
export interface BenchmarkComparisonTask extends BenchmarkComparisonInput {
  id: number; version: number; created_at: string; updated_at: string;
  benchmark_data: { id: number; name: string; kind: "json" | "image"; filename: string };
  automation_task: { id: number; title: string; record_status: string };
}
const ROOT = "/api/benchmark-comparisons";
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(ROOT + path, { credentials: "include", ...init });
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    notifyAuthExpired(response);
    throw new ApiError(response.status, typeof data.detail === "string" ? data.detail : data.detail?.[0]?.msg || "对比任务请求失败");
  }
  return data as T;
}
export const fetchBenchmarkComparisons = (page: number, name: string, signal?: AbortSignal) => request<{ items: BenchmarkComparisonTask[]; total: number }>(`?page=${page}&name=${encodeURIComponent(name)}`, { signal });
export const fetchBenchmarkSources = (source: "data" | "automation", keyword: string, page: number, signal?: AbortSignal) => request<{ items: BenchmarkSourceOption[]; total: number }>(`/options/${source}?keyword=${encodeURIComponent(keyword)}&page=${page}`, { signal });
export const saveBenchmarkComparison = (value: BenchmarkComparisonInput, item?: BenchmarkComparisonTask) => request<BenchmarkComparisonTask>(item ? `/${item.id}` : "", { method: item ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(item ? { ...value, version: item.version } : value) });
export const deleteBenchmarkComparison = (id: number) => request<void>(`/${id}`, { method: "DELETE" });
