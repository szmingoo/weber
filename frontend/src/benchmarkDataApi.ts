import { ApiError, notifyAuthExpired } from "./api";

export interface BenchmarkData {
  id: number; name: string; filename: string; kind: "json" | "image"; content_type: string;
  size: number; width: number | null; height: number | null; created_at: string;
  preview_text?: string; preview_truncated?: boolean;
}
const ROOT = "/api/benchmark-data";
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(ROOT + path, { credentials: "include", ...init });
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    notifyAuthExpired(response);
    throw new ApiError(response.status, typeof data.detail === "string" ? data.detail : data.detail?.[0]?.msg || "基准数据请求失败");
  }
  return data as T;
}
export const fetchBenchmarkData = (page: number, name: string, kind?: BenchmarkData["kind"], signal?: AbortSignal) =>
  request<{ items: BenchmarkData[]; total: number }>(`?page=${page}&name=${encodeURIComponent(name)}${kind ? `&kind=${kind}` : ""}`, { signal });
export const fetchBenchmarkDetail = (id: number, signal?: AbortSignal) => request<BenchmarkData>(`/${id}`, { signal });
export function createBenchmarkData(name: string, file: File) {
  const body = new FormData(); body.append("name", name.trim()); body.append("file", file);
  return request<BenchmarkData>("", { method: "POST", body });
}
export const deleteBenchmarkData = (id: number) => request<void>(`/${id}`, { method: "DELETE" });
export const benchmarkImageUrl = (id: number) => `${ROOT}/${id}/file?download=false`;
export async function downloadBenchmarkData(item: BenchmarkData) {
  const response = await fetch(`${ROOT}/${item.id}/file`, { credentials: "include" });
  if (!response.ok) {
    notifyAuthExpired(response);
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : "文件下载失败");
  }
  const url = URL.createObjectURL(await response.blob()), anchor = document.createElement("a");
  anchor.href = url; anchor.download = item.filename; anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 10000);
}
