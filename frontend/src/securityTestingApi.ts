import { ApiError, notifyAuthExpired } from "./api";

export type SecurityStatus = "queued" | "login" | "scanning" | "completed" | "failed" | "cancelled";
export type Severity = "high" | "medium" | "low" | "info";
export interface SecurityFinding {
  id: number; rule: string; severity: Severity; title: string; url: string; evidence: string; suggestion: string;
  description?: string; parameter?: string; method?: string; confidence?: string; cwe_id?: string; reference?: string;
}
export interface SecurityResult {
  auth_method?: string;
  engine?: string;
  engine_version?: string;
  scope?: string;
  partial?: boolean;
  stages?: { key: string; label: string; status: "running" | "completed" | "failed" | "cancelled"; progress: number; error?: string }[];
  findings?: SecurityFinding[];
  counts?: Record<Severity, number>;
  pages?: string[];
  response_count?: number;
  skipped_requests?: number;
  coverage?: string[];
  limitations?: string[];
  warnings?: string[];
}
export interface SecurityRun {
  id: number; target_url: string; status: SecurityStatus; progress: string; result: SecurityResult;
  error: string | null; created_at: string; finished_at: string | null;
}
export interface SecurityScanInput {
  url: string; auth_header_key?: string; auth_header_value?: string;
}
const ROOT = "/api/security-tests";

async function response(path: string, init?: RequestInit) {
  const result = await fetch(`${ROOT}${path}`, { credentials: "include", cache: "no-store", ...init });
  if (!result.ok) {
    notifyAuthExpired(result);
    const data = await result.json().catch(() => ({}));
    throw new ApiError(result.status, typeof data.detail === "string" ? data.detail : data.detail?.[0]?.msg || "请求失败，请稍后重试");
  }
  return result;
}
async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const result = await response(path, init);
  return result.status === 204 ? undefined as T : result.json() as Promise<T>;
}
const post = (value?: unknown): RequestInit => ({ method: "POST", headers: { "Content-Type": "application/json" }, ...(value ? { body: JSON.stringify(value) } : {}) });
export const securityRuns = (page = 1) => json<{ items: SecurityRun[]; total: number }>(`?page=${page}`);
export const securityRun = (id: number) => json<SecurityRun>(`/${id}`);
export const verifySecurityAuth = (input: SecurityScanInput) => json<{ valid: boolean; message: string }>("/verify-auth", post(input));
export const createSecurityRun = (input: SecurityScanInput) => json<SecurityRun>("", post(input));
export const rescanSecurityRun = (id: number) => json<SecurityRun>(`/${id}/rescan`, post());
export const cancelSecurityRun = (id: number) => json<SecurityRun>(`/${id}/cancel`, post());
export const deleteSecurityRun = (id: number) => response(`/${id}`, { method: "DELETE" }).then(() => undefined);
