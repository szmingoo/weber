import { ApiError, notifyAuthExpired } from "./api";

export type RecordStatus = "idle" | "recording" | "recorded" | "failed";
export type AutomationStatus = "queued" | "running" | "completed" | "failed";
export type AutomationStepStatus = "pending" | "running" | "passed" | "failed";

export interface AutomationStep {
  index: number;
  name: string;
  status: AutomationStepStatus;
  detail: string;
}

export interface AutomationRun {
  id: number;
  case_id: number | null;
  title: string;
  script: string;
  status: AutomationStatus;
  steps: AutomationStep[];
  screenshot_version: number;
  network_profile: string | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface AutomationCase {
  id: number;
  title: string;
  start_url: string;
  script: string;
  is_draft: boolean;
  record_status: RecordStatus;
  record_error: string | null;
  updated_at: string;
  latest_run: { id: number; status: AutomationStatus; created_at: string } | null;
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const result = await fetch(`/api/business-automation${path}`, { credentials: "include", ...init });
  if (!result.ok) {
    notifyAuthExpired(result);
    const data = await result.json().catch(() => ({}));
    const detail = data.detail;
    throw new ApiError(result.status, typeof detail === "string" ? detail : detail?.[0]?.msg || "请求失败，请稍后重试");
  }
  if (result.status === 204) return undefined as T;
  return result.json() as Promise<T>;
}

export function automationCases(page = 1, title = "", recordStatus = "") {
  const query = new URLSearchParams({ page: String(page), page_size: "20" });
  if (title.trim()) query.set("title", title.trim());
  if (recordStatus) query.set("record_status", recordStatus);
  return json<{ items: AutomationCase[]; total: number; recording_id: number | null; replay_active: boolean }>(`/tasks?${query}`);
}

export function automationCase(id: number) {
  return json<AutomationCase>(`/tasks/${id}`);
}

export function recordNewAutomationCase(title: string, url: string) {
  return json<AutomationCase>("/tasks/record", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ title, url }),
  });
}

export function renameAutomationCase(id: number, title: string) {
  return json<AutomationCase>(`/tasks/${id}`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ title }),
  });
}

export function updateAutomationScript(id: number, script: string) {
  return json<AutomationCase>(`/tasks/${id}/playwright`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ script }),
  });
}

export function cancelAutomationRecord(id: number) {
  return json<AutomationCase | undefined>(`/tasks/${id}/cancel-record`, { method: "POST" });
}

export function deleteAutomationCase(id: number) {
  return json<void>(`/tasks/${id}`, { method: "DELETE" });
}

export function recordAutomationCase(id: number, url = "") {
  return json<AutomationCase>(`/tasks/${id}/record`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ url }),
  });
}

export function liveRecordState(id: number) {
  return json<{ url?: string; ready?: boolean; error?: string; actions?: unknown[] }>(`/tasks/${id}/live`);
}

export async function liveRecordShot(id: number) {
  const result = await fetch(`/api/business-automation/tasks/${id}/live/shot`, { credentials: "include" });
  if (!result.ok) return "";
  return URL.createObjectURL(await result.blob());
}

export interface LiveRecordCommand { op: string; url?: string; x?: number; y?: number; text?: string; key?: string; delta_x?: number; delta_y?: number }
export function liveRecordInput(id: number, payload: LiveRecordCommand) {
  return json<{ ok: boolean }>(`/tasks/${id}/live/input`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function stopLiveRecord(id: number) {
  return json<AutomationCase>(`/tasks/${id}/live/stop`, { method: "POST" });
}

export function replayAutomationCase(id: number) {
  return json<AutomationRun>(`/tasks/${id}/replay`, { method: "POST" });
}

export function automationCaseRuns(id: number) {
  return json<{ items: AutomationRun[] }>(`/tasks/${id}/runs`);
}

export function automationRun(id: number) {
  return json<AutomationRun>(`/runs/${id}`);
}

export interface WeakNetworkProfile {
  id: string;
  label: string;
  delay_ms: number;
  upload_kbit: number;
  download_kbit: number;
  loss_pct: number;
}

export function weakNetworkOptions(title: string, page: number, signal?: AbortSignal) {
  const query = new URLSearchParams({ title, page: String(page) });
  return json<{ cases: Pick<AutomationCase, "id" | "title">[]; profiles: WeakNetworkProfile[]; has_more: boolean }>(
    `/weak-network/options?${query}`, { signal },
  );
}

export function weakNetworkRuns(page: number, signal?: AbortSignal) {
  return json<{ items: AutomationRun[]; total: number }>(`/weak-network/runs?page=${page}`, { signal });
}

export function startWeakNetwork(caseId: number, profile: string) {
  return json<AutomationRun>("/weak-network/runs", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ case_id: caseId, profile }),
  });
}

export function automationScreenshot(id: number, version: number) {
  return `/api/business-automation/runs/${id}/screenshot?v=${version}`;
}
