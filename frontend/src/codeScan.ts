export const scanLabels = { security: "安全检查", performance: "性能检查" } as const;
export type ScanKind = keyof typeof scanLabels;
export const scanStatuses = {
  draft: ["待扫描", "default"], queued: ["排队中", "processing"], pulling: ["拉取代码", "processing"],
  scanning: ["扫描中", "processing"], cleaning: ["清理容器", "processing"],
  completed: ["已完成", "success"], partial: ["部分完成", "warning"], failed: ["失败", "error"],
} as const;
export type ScanStatus = keyof typeof scanStatuses;
export const activeScan = (status: ScanStatus) => ["queued", "pulling", "scanning", "cleaning"].includes(status);
export interface ScanInput { repository_url: string; branch: string }
export interface ScanRow extends ScanInput {
  id: number; kind: ScanKind; head_sha: string; status: ScanStatus; error: string | null;
  created_at: string; started_at: string | null; finished_at: string | null;
}
export interface ScanFinding { rule: string; severity: string; path: string; line: number; message: string }
export interface ScanExplanation { 标题: string; 影响: string; 建议: string; 验证: string }
export interface ScanCheck { name: string; files: number; hits: number; complete: boolean }
export interface ScanDetail extends ScanRow {
  result: Partial<{ tools: string; file_count: number; total: number; findings: ScanFinding[]; notes: string[];
    model: string; model_sample: number; summary: string; interpretations: Record<string, ScanExplanation>;
    checks: ScanCheck[] }>;
}
