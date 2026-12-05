import { useState } from "react";
import { Button, Checkbox, Dropdown, InputNumber, Tag, Tooltip } from "antd";
import { DeleteOutlined, DownOutlined, RightOutlined } from "@ant-design/icons";
import type { ApiPreOperation, ApiPreOperationResult } from "../types";
import { DatabaseOperationFields, DatabaseResultView } from "./DatabaseOperationFields";
import { useDatabaseConnections } from "./useDatabaseConnections";

export function preOperationError(item: ApiPreOperation): string | null {
  if (!item.enabled) return null;
  if (item.type === "wait") return Number.isFinite(item.wait_seconds) && item.wait_seconds > 0 && item.wait_seconds <= 600 ? null : "等待时间须大于 0 且不超过 600 秒";
  if (!item.operation_name?.trim()) return "请填写数据库操作名称";
  if (!item.connection_id) return "请选择数据库连接";
  if (!item.sql?.trim()) return "请填写 SQL 命令";
  return null;
}

interface Props {
  operations: ApiPreOperation[]; results?: ApiPreOperationResult[]; invalidIds: Set<string>; disabled?: boolean;
  onChange: (operations: ApiPreOperation[]) => void; onCommit: (operations: ApiPreOperation[]) => void;
}

export default function PreOperationsEditor({ operations, results, invalidIds, disabled, onChange, onCommit }: Props) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [touched, setTouched] = useState<Set<string>>(() => new Set());
  const { connections, loading, error: connectionError, refresh } = useDatabaseConnections(operations.some((item) => item.type === "database"));
  const toggle = (id: string) => setExpanded((previous) => { const next = new Set(previous); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const commit = (next: ApiPreOperation[]) => { onChange(next); onCommit(next); };
  const update = (id: string, patch: Partial<ApiPreOperation>, save = false) => {
    const next = operations.map((item) => item.id === id ? { ...item, ...patch } : item);
    if (save) commit(next); else onChange(next);
  };
  const blur = (id: string) => { setTouched((previous) => new Set(previous).add(id)); onCommit(operations); };
  const add = (type: ApiPreOperation["type"]) => {
    const operation: ApiPreOperation = { id: crypto.randomUUID(), type, enabled: true, wait_seconds: 1, operation_name: "", connection_id: null, sql: "" };
    commit([...operations, operation]); setExpanded((previous) => new Set(previous).add(operation.id));
  };
  return <div className="post-operations pre-operations">
    <div className="post-operations-hint">发送请求前，按下列顺序执行。前置操作失败后不再发送请求。</div>
    {operations.map((item, index) => {
      const open = expanded.has(item.id) || invalidIds.has(item.id);
      const error = touched.has(item.id) || invalidIds.has(item.id) ? preOperationError(item) : null;
      const result = results?.find((entry) => entry.id === item.id);
      const label = item.type === "database" ? "数据库操作" : "等待时间";
      const fieldId = `pre-operation-${item.id}`;
      const connection = connections.find((entry) => entry.id === item.connection_id);
      return <div className={`post-operation${!item.enabled ? " post-operation-disabled" : ""}`} key={item.id}>
        <div className="post-operation-header">
          <Checkbox checked={item.enabled} disabled={disabled} aria-label={`启用前置${label} ${index + 1}`} onChange={(event) => update(item.id, { enabled: event.target.checked }, true)} />
          <button type="button" className="post-operation-summary" aria-expanded={open} aria-controls={fieldId} onClick={() => toggle(item.id)}>
            <span className="post-operation-type">{label}</span><span className="post-operation-description">{item.type === "wait" ? `${item.wait_seconds} 秒` : item.operation_name || "未设置操作名称"}</span>
            {item.type === "database" ? <span className="post-operation-source">{connection?.name || (item.connection_id ? `连接 #${item.connection_id}` : "未选择数据库连接")}</span> : null}
          </button>
          {result ? <Tag color={result.passed === null ? "default" : result.passed ? "success" : "error"}>{result.passed === null ? result.skipped ? "已跳过" : "已禁用" : result.passed ? "通过" : "失败"}</Tag> : null}
          <div className="post-operation-actions"><Tooltip title="删除"><Button type="text" size="small" danger icon={<DeleteOutlined />} disabled={disabled} aria-label={`删除前置操作 ${index + 1}`} onClick={() => commit(operations.filter((entry) => entry.id !== item.id))} /></Tooltip>
            <Button type="text" size="small" icon={open ? <DownOutlined /> : <RightOutlined />} aria-label={`${open ? "收起" : "展开"}前置操作 ${index + 1}`} onClick={() => toggle(item.id)} /></div>
        </div>
        {open ? <div className="post-operation-editor" id={fieldId}>
          {item.type === "database" ? <DatabaseOperationFields operation={item} connections={connections} loading={loading} loadError={connectionError} disabled={disabled} invalid={!!error} variables={[]}
            onChange={(patch, save) => update(item.id, patch, save)} onBlur={() => blur(item.id)} onRefresh={() => void refresh()} /> : <label>等待时间（秒）<InputNumber aria-label="等待时间（秒）" min={0.01} max={600} step={0.1} precision={2} disabled={disabled} value={item.wait_seconds || null}
              status={error ? "error" : undefined} onChange={(value) => update(item.id, { wait_seconds: value ?? 0 })} onBlur={() => blur(item.id)} /><span>等待结束后继续执行，支持小数秒。</span></label>}
          {error ? <div className="post-operation-error" role="alert">{error}</div> : null}
          {result ? <div className="post-operation-result"><span>{result.detail}{result.elapsed_ms != null ? ` · ${result.elapsed_ms} ms` : ""}</span>{result.database_result ? <DatabaseResultView result={result.database_result} /> : null}</div> : null}
        </div> : null}
      </div>;
    })}
    <Dropdown trigger={["click"]} disabled={disabled || operations.length >= 200} menu={{ items: [{ key: "database", label: "数据库操作" }, { key: "wait", label: "等待时间" }], onClick: ({ key }) => add(key as ApiPreOperation["type"]) }}>
      <Button type="dashed" block className="post-operations-add">添加前置操作 <DownOutlined /></Button>
    </Dropdown>
  </div>;
}
