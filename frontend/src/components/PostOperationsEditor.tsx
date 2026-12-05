import { useState } from "react";
import { Button, Checkbox, Dropdown, Input, Select, Tag, Tooltip } from "antd";
import { DeleteOutlined, DownOutlined, RightOutlined } from "@ant-design/icons";
import type { ApiPostOperation, ApiPostOperationResult } from "../types";
import { useDatabaseConnections } from "./useDatabaseConnections";
import { DatabaseOperationFields, DatabaseResultView } from "./DatabaseOperationFields";
import { postOperationError } from "./postOperations";

const SOURCES = [
  { value: "json", label: "Response JSON" },
  { value: "status", label: "HTTP 状态码" },
  { value: "database", label: "数据库操作" },
];
const TYPE_LABELS = { assertion: "断言", extract: "提取变量", database: "数据库操作" };
const OPERATORS = [
  { value: "eq", label: "等于" }, { value: "ne", label: "不等于" },
  { value: "contains", label: "包含" }, { value: "gt", label: "大于" },
  { value: "lt", label: "小于" }, { value: "exists", label: "存在" },
];

interface Props {
  operations: ApiPostOperation[];
  results?: ApiPostOperationResult[];
  invalidIds: Set<string>;
  disabled?: boolean;
  onChange: (operations: ApiPostOperation[]) => void;
  onCommit: (operations: ApiPostOperation[]) => void;
}

export default function PostOperationsEditor({ operations, results, invalidIds, disabled, onChange, onCommit }: Props) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [touched, setTouched] = useState<Set<string>>(() => new Set());
  const hasDatabase = operations.some((item) => item.type === "database" || item.source === "database");
  const { connections, loading: loadingConnections, error: connectionError, refresh: loadConnections } = useDatabaseConnections(hasDatabase);
  const commit = (next: ApiPostOperation[]) => { onChange(next); onCommit(next); };
  const update = (id: string, patch: Partial<ApiPostOperation>, save = false) => {
    const next = operations.map((item) => item.id === id ? { ...item, ...patch } : item);
    if (save) commit(next);
    else onChange(next);
  };
  const blur = (id: string) => {
    setTouched((previous) => new Set(previous).add(id));
    onCommit(operations);
  };
  const add = (type: ApiPostOperation["type"]) => {
    const item: ApiPostOperation = { id: crypto.randomUUID(), type, enabled: true, source: type === "database" ? "database" : "json", path: "", op: "eq", value: "", name: "", operation_name: "", connection_id: null, sql: "" };
    commit([...operations, item]);
    setExpanded((previous) => new Set(previous).add(item.id));
  };

  return (
    <div className="post-operations">
      <div className="post-operations-hint">收到响应后，按下列顺序执行。提取的变量保留在本次请求结果中。</div>
      {operations.map((item, index) => {
        const open = expanded.has(item.id) || invalidIds.has(item.id);
        const error = (touched.has(item.id) || invalidIds.has(item.id)) ? postOperationError(item, operations) : null;
        const result = results?.find((entry) => entry.id === item.id);
        const sourceLabel = SOURCES.find((source) => source.value === item.source)?.label;
        const sources = item.type === "extract" ? SOURCES.filter((source) => source.value !== "status") : SOURCES;
        const database = item.type === "database" || item.source === "database";
        const connectionName = connections.find((connection) => connection.id === item.connection_id)?.name;
        const variables = [...new Set(operations.slice(0, index).filter((entry) => entry.type === "extract" && entry.enabled && entry.name.trim()).map((entry) => entry.name.trim()))];
        const fieldId = `post-operation-${item.id}`;
        return (
          <div className={`post-operation${!item.enabled ? " post-operation-disabled" : ""}`} key={item.id}>
            <div className="post-operation-header">
              <Checkbox
                aria-label={`启用${TYPE_LABELS[item.type]} ${index + 1}`}
                checked={item.enabled} disabled={disabled}
                onChange={(event) => update(item.id, { enabled: event.target.checked }, true)}
              />
              <button
                type="button" className="post-operation-summary" aria-expanded={open}
                aria-controls={fieldId} onClick={() => setExpanded((previous) => {
                  const next = new Set(previous);
                  if (next.has(item.id)) next.delete(item.id); else next.add(item.id);
                  return next;
                })}
              >
                <span className="post-operation-type">{TYPE_LABELS[item.type]}</span>
                <span className="post-operation-description">
                  {item.type === "database" ? item.operation_name || "未设置操作名称" : item.type === "extract" ? item.name || "未设置变量名"
                    : `${item.path || (item.source === "status" ? "HTTP 状态码" : sourceLabel)} ${OPERATORS.find((op) => op.value === item.op)?.label} ${item.op === "exists" ? "" : item.value}`}
                </span>
                <span className="post-operation-source">{database ? connectionName || (item.connection_id ? `连接 #${item.connection_id}` : "未选择数据库连接") : sourceLabel}{item.type !== "database" && item.path ? ` (${item.path})` : ""}</span>
              </button>
              {result ? <Tag color={result.passed === null ? "default" : result.passed ? "success" : "error"}>{result.passed === null ? "已禁用" : result.passed ? "通过" : "失败"}</Tag> : null}
              <div className="post-operation-actions">
                <Tooltip title="删除"><Button size="small" type="text" danger aria-label={`删除操作 ${index + 1}`} icon={<DeleteOutlined />} disabled={disabled} onClick={() => commit(operations.filter((entry) => entry.id !== item.id))} /></Tooltip>
                <Button size="small" type="text" aria-label={`${open ? "收起" : "展开"}操作 ${index + 1}`} icon={open ? <DownOutlined /> : <RightOutlined />} onClick={() => setExpanded((previous) => {
                  const next = new Set(previous); if (next.has(item.id)) next.delete(item.id); else next.add(item.id); return next;
                })} />
              </div>
            </div>
            {open ? (
              <div className="post-operation-editor" id={fieldId}>
                {item.type === "extract" ? (
                  <label>变量名<Input aria-label="变量名" value={item.name} maxLength={128} disabled={disabled}
                    status={error && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(item.name.trim()) ? "error" : undefined}
                    placeholder="如 resourceId" onChange={(event) => update(item.id, { name: event.target.value })} onBlur={() => blur(item.id)} /></label>
                ) : null}
                {item.type !== "database" ? <label>数据来源<Select aria-label="数据来源" value={sources.some((source) => source.value === item.source) ? item.source : undefined} disabled={disabled} options={sources} placeholder="请选择数据来源"
                  onChange={(source) => update(item.id, { source, path: "", ...(source === "status" ? { op: "eq", value: "200" } : {}) }, true)} /></label> : null}
                {database ? <DatabaseOperationFields operation={item} connections={connections} loading={loadingConnections}
                  loadError={connectionError} disabled={disabled} invalid={!!error} variables={variables}
                  onChange={(patch, save) => update(item.id, patch, save)} onBlur={() => blur(item.id)} onRefresh={() => void loadConnections()} /> : null}
                {item.type !== "database" && (item.source === "json" || item.source === "database") ? (
                  <label className="post-operation-path">{item.source === "database" ? "字段路径（SQL 结果）" : "字段路径"}
                    <Input aria-label="字段路径" value={item.path} maxLength={1024} disabled={disabled}
                      status={error && !item.path.trim() ? "error" : undefined}
                      placeholder={item.source === "database" ? "如 $.rows[0].id 或 $.affected_rows" : "如 $.data.id 或 $.data.items[0].id"}
                      onChange={(event) => update(item.id, { path: event.target.value })} onBlur={() => blur(item.id)} />
                  </label>
                ) : null}
                {item.type === "assertion" ? (
                  <>
                    <label>比较方式<Select aria-label="比较方式" value={item.op} disabled={disabled}
                      options={item.source === "status" ? OPERATORS.filter((op) => ["eq", "ne", "gt", "lt"].includes(op.value)) : OPERATORS}
                      onChange={(op) => update(item.id, { op }, true)} /></label>
                    {item.op !== "exists" ? (
                      <label className="post-operation-expected">期望值<Input aria-label="期望值" value={item.value} disabled={disabled}
                        status={error && !item.value.trim() ? "error" : undefined}
                        placeholder={item.source === "status" ? "200 / success（2xx）/ fail（非 2xx）" : "请输入期望值"}
                        onChange={(event) => update(item.id, { value: event.target.value })} onBlur={() => blur(item.id)} /></label>
                    ) : null}
                  </>
                ) : null}
                {error ? <div className="post-operation-error" role="alert">{error}</div> : null}
                {result ? <div className="post-operation-result">
                  <span>{result.detail}</span>
                  {result.type === "extract" && result.passed ? <pre>{JSON.stringify(result.value, null, 2)}</pre> : null}
                  {result.database_result ? <DatabaseResultView result={result.database_result} /> : null}
                </div> : null}
              </div>
            ) : null}
          </div>
        );
      })}
      <Dropdown trigger={["click"]} disabled={disabled || operations.length >= 200} menu={{
        items: [{ key: "assertion", label: "断言" }, { key: "extract", label: "提取变量" }, { key: "database", label: "数据库操作" }],
        onClick: ({ key }) => add(key as ApiPostOperation["type"]),
      }}>
        <Button type="dashed" block className="post-operations-add">添加后置操作 <DownOutlined /></Button>
      </Dropdown>
    </div>
  );
}
