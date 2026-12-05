import type { ApiAssertions, ApiPostOperation, ApiRequestConfig } from "../types";

export function initialPostOperations(config: ApiRequestConfig, assertions?: ApiAssertions, caseName?: string): ApiPostOperation[] {
  if (config.post_operations !== undefined) return config.post_operations.map((item) => ({ ...item }));
  const operations: ApiPostOperation[] = [];
  // Only fill the historical default when no status preference was ever saved.
  const expected = assertions?.expected_status ?? (caseName ? "200" : "");
  const base = { enabled: true, path: "", op: "eq" as const, value: "", name: "" };
  if (expected) operations.push({ ...base, id: "legacy-status", type: "assertion", source: "status", value: expected });
  for (const [index, check] of (assertions?.checks ?? []).entries()) {
    operations.push({ ...base, id: check.id || `legacy-check-${index}`, type: "assertion", source: "json", path: check.path, op: check.op, value: check.value });
  }
  return operations;
}

export function postOperationError(item: ApiPostOperation, operations: ApiPostOperation[]): string | null {
  if (!item.enabled) return null;
  const database = item.type === "database" || item.source === "database";
  if (database) {
    if (!item.operation_name?.trim()) return "请填写数据库操作名称";
    if (!item.connection_id) return "请选择数据库连接";
    if (!item.sql?.trim()) return "请填写 SQL 命令";
    if (item.type === "database") return null;
  }
  if (!database && !(item.type === "assertion" ? ["json", "status"] : ["json"]).includes(item.source)) {
    return "请选择受支持的数据来源";
  }
  if ((item.source === "json" || item.source === "database") && !item.path.trim()) {
    return "请填写字段路径";
  }
  if (item.type === "extract") {
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(item.name.trim())) return "变量名须以字母或下划线开头，且仅包含字母、数字、下划线";
    if (operations.some((other) => other.id !== item.id && other.enabled && other.type === "extract" && other.name.trim() === item.name.trim())) return "变量名不能重复";
  } else if (item.op !== "exists" && !item.value.trim()) {
    return "请填写期望值";
  }
  return null;
}
