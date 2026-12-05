import { useRef } from "react";
import { Button, Dropdown, Input, Select, Space, Table, Tooltip } from "antd";
import { CodeOutlined, SettingOutlined } from "@ant-design/icons";
import type { TextAreaRef } from "antd/es/input/TextArea";
import type { DatabaseOperationConfig, DatabaseConnectionSummary, DatabaseOperationResult } from "../types";

interface Props {
  operation: DatabaseOperationConfig;
  connections: DatabaseConnectionSummary[];
  loading: boolean;
  loadError: string;
  disabled?: boolean;
  invalid: boolean;
  variables: string[];
  onChange: (patch: Partial<DatabaseOperationConfig>, commit?: boolean) => void;
  onBlur: () => void;
  onRefresh: () => void;
}

export function DatabaseOperationFields({ operation, connections, loading, loadError, disabled, invalid, variables, onChange, onBlur, onRefresh }: Props) {
  const textarea = useRef<TextAreaRef>(null);
  const options = connections.map((item) => ({ value: item.id, label: item.name }));
  if (operation.connection_id && !connections.some((item) => item.id === operation.connection_id)) {
    options.push({ value: operation.connection_id, label: loading ? "正在加载连接…" : `连接不可用（#${operation.connection_id}）` });
  }
  const insertVariable = (name: string) => {
    const element = textarea.current?.resizableTextArea?.textArea;
    const sql = operation.sql ?? "";
    const start = element?.selectionStart ?? sql.length;
    const end = element?.selectionEnd ?? sql.length;
    const placeholder = `{{${name}}}`;
    onChange({ sql: sql.slice(0, start) + placeholder + sql.slice(end) }, true);
    requestAnimationFrame(() => {
      textarea.current?.focus();
      element?.setSelectionRange(start + placeholder.length, start + placeholder.length);
    });
  };
  return <div className="post-operation-database-fields">
    <label><span>操作名称 <span className="post-operation-required">*</span></span>
      <Input aria-label="数据库操作名称" value={operation.operation_name ?? ""} maxLength={128} disabled={disabled}
        status={invalid && !operation.operation_name?.trim() ? "error" : undefined} placeholder="请输入操作名称"
        onChange={(event) => onChange({ operation_name: event.target.value })} onBlur={onBlur} />
    </label>
    <label><span>数据库连接 <span className="post-operation-required">*</span></span>
      <div className="post-operation-connection-picker">
        <Select<number> aria-label="数据库连接" showSearch optionFilterProp="label" loading={loading} value={operation.connection_id ?? undefined}
          disabled={disabled} options={options} placeholder="请选择项目中的数据库连接"
          status={invalid && !operation.connection_id ? "error" : undefined}
          onOpenChange={(opened) => { if (opened) onRefresh(); }}
          onChange={(connection_id) => onChange({ connection_id }, true)} />
        <Tooltip title="管理数据库连接"><Button aria-label="管理数据库连接" icon={<SettingOutlined />} href="/project-config/database-connections" target="_blank" rel="noopener noreferrer" /></Tooltip>
      </div>
    </label>
    {loadError ? <div className="post-operation-error">{loadError}<Button size="small" type="link" onClick={onRefresh}>重新加载连接</Button></div> : null}
    <label className="post-operation-sql"><span>SQL 命令 <span className="post-operation-required">*</span></span>
      <div className="post-operation-sql-toolbar">
        <Dropdown trigger={["click"]} disabled={disabled || variables.length === 0} menu={{ items: variables.map((name) => ({ key: name, label: name })), onClick: ({ key }) => insertVariable(key) }}>
          <Button size="small" icon={<CodeOutlined />} disabled={disabled || variables.length === 0}>动态值</Button>
        </Dropdown>
        <span>可引用前序提取变量，如 {"{{resourceId}}"}</span>
      </div>
      <Input.TextArea ref={textarea} aria-label="SQL 命令" className="post-operation-sql-input" value={operation.sql ?? ""} maxLength={100000}
        disabled={disabled} status={invalid && !operation.sql?.trim() ? "error" : undefined}
        placeholder={"SELECT * FROM your_table WHERE id = {{resourceId}}"} autoSize={{ minRows: 8, maxRows: 18 }}
        onChange={(event) => onChange({ sql: event.target.value })} onBlur={onBlur} />
    </label>
  </div>;
}

export function DatabaseResultView({ result }: { result: DatabaseOperationResult }) {
  return <div className="post-operation-database-result">
    <Space size={12} wrap>
      <span>{result.connection_name}</span><span>返回 {result.row_count} 行</span>
      <span>影响 {result.affected_rows} 行</span><span>耗时 {result.elapsed_ms} ms</span>
      {result.truncated ? <span>仅展示前 {result.row_count} 行</span> : null}
    </Space>
    {result.columns.length > 0 ? <Table<Record<string, unknown>> size="small" rowKey={(_, index) => String(index)}
      dataSource={result.rows} scroll={{ x: "max-content" }} pagination={result.rows.length > 10 ? { pageSize: 10, showSizeChanger: false } : false}
      columns={result.columns.map((name) => ({ title: name, dataIndex: name, key: name, render: (value: unknown) => <pre className="post-operation-cell">{typeof value === "string" ? value : JSON.stringify(value)}</pre> }))}
      locale={{ emptyText: "查询结果为空" }} /> : null}
  </div>;
}
