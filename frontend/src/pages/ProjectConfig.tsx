import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Alert, Button, Drawer, Form, Input, InputNumber, Popconfirm, Select, Space, Table, Tag, message } from "antd";
import { EditOutlined, PlusOutlined, SearchOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import { deleteDatabaseConnection, fetchDatabaseConnection, fetchDatabaseConnections, saveDatabaseConnection, testDatabaseConnection } from "../api";
import type { DatabaseConnection, DatabaseConnectionInput, DatabaseConnectionSummary, DatabaseConnectionTestResult, DatabaseProfile, DatabaseType } from "../types";

const DATABASE_TYPES = [{ value: "mysql", label: "MySQL" }, { value: "postgresql", label: "PostgreSQL" }];
const emptyProfile = (): DatabaseProfile => ({
  host: "", port: null, username: "", database: "",
  ssh: { enabled: false, host: "", port: 22, username: "", auth_method: "password", fingerprint: "" },
  ssl: { enabled: false, verify: true, ca_cert: "", client_cert: "" },
});
const emptyForm = (): DatabaseConnectionInput => ({ name: "", description: "", database_type: "mysql", profiles: { default: emptyProfile() } });

function SecretField({ label, value, configured, disabled, onChange }: {
  label: string; value?: string; configured?: boolean; disabled?: boolean; onChange: (value: string | undefined) => void;
}) {
  const cleared = configured && value === "";
  return <Form.Item label={label}>
    <Input.Password aria-label={label} autoComplete="new-password" value={value ?? ""} disabled={disabled} placeholder={configured ? "已配置；留空保持不变" : `请输入${label}`} onChange={(event) => onChange(event.target.value || undefined)} />
    {configured ? <div className="database-secret-actions">
      {cleared ? <><span>保存时清除</span><Button size="small" type="link" disabled={disabled} onClick={() => onChange(undefined)}>撤销</Button></>
        : <Button size="small" type="link" disabled={disabled} onClick={() => onChange("")}>清除已保存的{label}</Button>}
    </div> : null}
  </Form.Item>;
}

export default function ProjectConfigPage() {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [items, setItems] = useState<DatabaseConnectionSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<number>();
  const [loadingDetail, setLoadingDetail] = useState<number>();
  const [form, setForm] = useState<DatabaseConnectionInput>(emptyForm);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<DatabaseConnectionTestResult | null>(null);
  const [deleting, setDeleting] = useState<number>();
  const loadSequence = useRef(0);
  const load = useCallback(async () => {
    const sequence = ++loadSequence.current;
    setLoading(true);
    setLoadError("");
    try {
      const response = await fetchDatabaseConnections(query, page);
      if (sequence === loadSequence.current) { setItems(response.items); setTotal(response.total); }
    } catch (error) {
      if (sequence === loadSequence.current) setLoadError(error instanceof Error ? error.message : "加载数据库连接失败");
    } finally {
      if (sequence === loadSequence.current) setLoading(false);
    }
  }, [query, page]);
  useEffect(() => { const timer = window.setTimeout(() => void load(), 200); return () => { window.clearTimeout(timer); loadSequence.current++; }; }, [load]);

  const profile = form.profiles.default;
  const busy = saving || testing;
  const update = (patch: Partial<DatabaseConnectionInput>) => { setForm((previous) => ({ ...previous, ...patch })); setTestResult(null); };
  const updateProfile = (patch: Partial<DatabaseProfile>) => {
    setForm((previous) => ({ ...previous, profiles: { ...previous.profiles, default: { ...previous.profiles.default, ...patch } } }));
    setErrors({}); setTestResult(null);
  };
  const initialize = (data?: DatabaseConnection) => {
    setEditing(data?.id); setForm(data ? { name: data.name, description: data.description, database_type: data.database_type, profiles: {
      ...data.profiles,
      default: {
        ...data.profiles.default,
        ssh: { ...data.profiles.default.ssh, enabled: false },
        ssl: { ...data.profiles.default.ssl, enabled: false },
      },
    }, version: data.version } : emptyForm());
    setErrors({}); setTestResult(null); setOpen(true);
  };
  const edit = async (row: DatabaseConnectionSummary) => {
    setLoadingDetail(row.id);
    try { initialize(await fetchDatabaseConnection(row.id)); }
    catch (error) { message.error(error instanceof Error ? error.message : "加载连接失败"); }
    finally { setLoadingDetail(undefined); }
  };
  const validate = (current: DatabaseProfile, includeName = false) => {
    const next: Record<string, string> = {};
    if (includeName && !form.name.trim()) next.name = "请输入连接名称";
    if (!current.host.trim() || current.host.includes("://")) next.host = "请输入数据库 IP 或主机名";
    return next;
  };
  const save = async () => {
    const next = validate(profile, true);
    if (Object.keys(next).length) { setErrors(next); return; }
    setSaving(true);
    try { await saveDatabaseConnection(form, editing); setOpen(false); message.success("数据库连接已保存"); await load(); }
    catch (error) { message.error(error instanceof Error ? error.message : "保存失败"); }
    finally { setSaving(false); }
  };
  const test = async () => {
    const next = validate(profile);
    if (Object.keys(next).length) { setErrors(next); return; }
    setTesting(true); setTestResult(null);
    try { setTestResult(await testDatabaseConnection({ database_type: form.database_type, profile, connection_id: editing, environment: "default" })); }
    catch (error) { setTestResult({ ok: false, message: error instanceof Error ? error.message : "测试连接失败", elapsed_ms: 0 }); }
    finally { setTesting(false); }
  };
  const remove = async (row: DatabaseConnectionSummary) => {
    setDeleting(row.id);
    try { await deleteDatabaseConnection(row.id); message.success("数据库连接已删除"); if (items.length === 1 && page > 1) setPage(page - 1); else await load(); }
    catch (error) { message.error(error instanceof Error ? error.message : "删除失败"); }
    finally { setDeleting(undefined); }
  };
  const columns: ColumnsType<DatabaseConnectionSummary> = [
    { title: "名称", dataIndex: "name", width: "28%", render: (value: string, row) => <Button type="link" className="database-name" onClick={() => void edit(row)}>{value}</Button> },
    { title: "数据库类型", dataIndex: "database_type", width: 160, render: (value: DatabaseType) => <Tag>{DATABASE_TYPES.find((item) => item.value === value)?.label}</Tag> },
    { title: "说明", dataIndex: "description", ellipsis: true, render: (value: string) => value || "—" },
    { title: "操作", width: 170, render: (_, row) => <Space size={4}>
      <Button type="link" icon={<EditOutlined />} loading={loadingDetail === row.id} disabled={loadingDetail != null && loadingDetail !== row.id} onClick={() => void edit(row)}>编辑</Button>
      <Popconfirm title={`删除连接“${row.name}”？`} description="删除后无法恢复。" okText="删除" cancelText="取消" onConfirm={() => remove(row)}><Button type="link" danger loading={deleting === row.id}>删除</Button></Popconfirm>
    </Space> },
  ];
  const field = (label: string, key: string, children: ReactNode, required = false) => <Form.Item label={label} required={required} validateStatus={errors[key] ? "error" : undefined} help={errors[key]}>{children}</Form.Item>;

  return <div className="project-config-layout">
    <section className="page-card project-config-content">
      <div className="project-config-toolbar"><Input allowClear prefix={<SearchOutlined />} placeholder="搜索连接名称" aria-label="搜索连接名称" value={query} onChange={(event) => { setQuery(event.target.value); setPage(1); }} /><Button type="primary" icon={<PlusOutlined />} onClick={() => initialize()}>新建连接</Button></div>
      {loadError ? <Alert type="error" showIcon message={loadError} action={<Button size="small" onClick={() => void load()}>重试</Button>} /> : null}
      <Table size="middle" rowKey="id" loading={loading} dataSource={items} columns={columns} scroll={{ x: 650 }} locale={{ emptyText: "暂无数据库连接" }} pagination={{ current: page, pageSize: 20, total, showSizeChanger: false, showTotal: (count) => `共 ${count} 条`, onChange: setPage }} />
    </section>
    <Drawer className="database-connection-drawer" title={editing ? "编辑数据库连接" : "新建数据库连接"} width={940} open={open} onClose={() => { if (!busy) setOpen(false); }} maskClosable={!busy} keyboard={!busy}
      extra={<Space><Button disabled={busy} onClick={() => setOpen(false)}>取消</Button><Button type="primary" loading={saving} disabled={testing} onClick={() => void save()}>保存</Button></Space>}>
      <Form layout="vertical">
        {field("名称", "name", <Input aria-label="连接名称" value={form.name} maxLength={128} disabled={busy} placeholder="请输入连接名称" onChange={(event) => { update({ name: event.target.value }); setErrors({}); }} />, true)}
        <Form.Item label="说明"><Input.TextArea aria-label="连接说明" value={form.description} maxLength={2000} autoSize={{ minRows: 2, maxRows: 4 }} disabled={busy} placeholder="连接用途或说明" onChange={(event) => update({ description: event.target.value })} /></Form.Item>
        <Form.Item label="数据库类型" required><Select aria-label="数据库类型" value={form.database_type} options={DATABASE_TYPES} disabled={busy} onChange={(database_type: DatabaseType) => update({ database_type })} /></Form.Item>
        <div className="database-default-config">
          <div className="database-default-config-title">默认配置</div>
          {field("数据库地址", "host", <Input aria-label="数据库地址" value={profile.host} disabled={busy} placeholder="IP 或主机名" onChange={(event) => updateProfile({ host: event.target.value })} />, true)}
          <Form.Item label="端口"><InputNumber aria-label="数据库端口" value={profile.port} min={1} max={65535} precision={0} disabled={busy} placeholder={form.database_type === "mysql" ? "3306" : "5432"} onChange={(port) => updateProfile({ port })} /></Form.Item>
          <Form.Item label="用户名"><Input aria-label="数据库用户名" value={profile.username} disabled={busy} autoComplete="off" placeholder="请输入用户名" onChange={(event) => updateProfile({ username: event.target.value })} /></Form.Item>
          <SecretField label="数据库密码" value={profile.password} configured={profile.password_configured} disabled={busy} onChange={(password) => updateProfile({ password })} />
          <Form.Item label="数据库名"><Input aria-label="数据库名" value={profile.database} disabled={busy} placeholder="请输入数据库名称" onChange={(event) => updateProfile({ database: event.target.value })} /></Form.Item>
          <Button type="link" className="database-test-button" loading={testing} disabled={saving} onClick={() => void test()}>测试连接</Button>
          {testResult ? <Alert className="database-test-result" type={testResult.ok ? "success" : "error"} showIcon message={testResult.message} description={testResult.elapsed_ms ? `耗时 ${testResult.elapsed_ms} ms` : undefined} /> : null}
        </div>
      </Form>
    </Drawer>
  </div>;
}
