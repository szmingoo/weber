import { useCallback, useEffect, useState } from "react";
import { Alert, Button, Drawer, Form, Input, Popconfirm, Select, Space, Table, Tag, message } from "antd";
import { PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { deleteDataComparisonEnvironment, fetchDataComparisonEnvironments, saveDataComparisonEnvironment, selectDataComparisonEnvironments } from "../api";
import type { ComparisonEnvironmentSettings, DataComparisonEnvironment } from "../types";

type EnvironmentForm = Omit<DataComparisonEnvironment, "id">;

export default function DataComparisonEnvironmentsPage() {
  const [form] = Form.useForm<EnvironmentForm>();
  const [settings, setSettings] = useState<ComparisonEnvironmentSettings>();
  const [selected, setSelected] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<DataComparisonEnvironment>();
  const apply = (value: ComparisonEnvironmentSettings) => { setSettings(value); setSelected(value.selected_ids); setError(""); };
  const load = useCallback(async () => {
    setLoading(true);
    try { apply(await fetchDataComparisonEnvironments()); }
    catch (failure) { setError((failure as Error).message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const initialize = (row?: DataComparisonEnvironment) => {
    setEditing(row); form.resetFields(); form.setFieldsValue(row || { name: "", source: "public", hosts: "" }); setOpen(true);
  };
  const save = async () => {
    if (!settings) return;
    let values: EnvironmentForm;
    try { values = await form.validateFields(); } catch { return; }
    setSaving(true);
    try {
      apply(await saveDataComparisonEnvironment({ ...values, version: settings.version }, editing?.id));
      setOpen(false); message.success("环境配置已保存");
    } catch (failure) { message.error((failure as Error).message); }
    finally { setSaving(false); }
  };
  const select = async () => {
    if (!settings || selected.length !== 2 || conflictingSelection) return;
    setSaving(true);
    try { apply(await selectDataComparisonEnvironments(selected, settings.version)); message.success("对比环境已更新"); }
    catch (failure) { setError((failure as Error).message); }
    finally { setSaving(false); }
  };
  const remove = async (row: DataComparisonEnvironment) => {
    if (!settings) return;
    setSaving(true);
    try { apply(await deleteDataComparisonEnvironment(row.id, settings.version)); message.success("环境已删除"); }
    catch (failure) { message.error((failure as Error).message); }
    finally { setSaving(false); }
  };
  const names = selected.map((id) => settings?.items.find((item) => item.id === id)?.name || "");
  const changed = selected.join("|") !== settings?.selected_ids.join("|");
  const conflictingSelection = selected.some((id) => selected.some((other) => settings?.host_conflicts?.[id]?.includes(other)));
  const conflictsWithSelected = (row: DataComparisonEnvironment) => !selected.includes(row.id) && selected.some((id) => settings?.host_conflicts?.[row.id]?.includes(id));
  return <div className="project-config-layout"><section className="project-config-content">
    <div className="project-config-heading"><span>勾选两个环境，用于数据对比。预发环境89与预发环境223只能选择其一，其他环境可组合。</span></div>
    <div className="project-config-toolbar">
      <Space wrap><Tag color="cyan">当前对比：{settings ? `${settings.test_label} ↔ ${settings.label}` : "加载中"}</Tag>
        <Button icon={<ReloadOutlined />} disabled={saving || open} loading={loading} onClick={() => void load()}>刷新</Button></Space>
      <Button type="primary" icon={<PlusOutlined />} disabled={!settings || saving} onClick={() => initialize()}>新增环境</Button>
    </div>
    {error ? <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} /> : null}
    {conflictingSelection ? <Alert type="warning" showIcon message="所选环境使用相同的接口域名，请取消其中一个环境，重新选择。" style={{ marginBottom: 16 }} /> : null}
    <Table<DataComparisonEnvironment> rowKey="id" loading={loading} pagination={false} dataSource={settings?.items || []} scroll={{ x: 560 }}
      rowSelection={{ selectedRowKeys: selected, hideSelectAll: true,
        onSelect: (row, checked) => setSelected((previous) => checked ? [...previous, row.id].slice(0, 2) : previous.filter((id) => id !== row.id)),
        getCheckboxProps: (row) => ({ disabled: saving || conflictsWithSelected(row) || (!selected.includes(row.id) && selected.length >= 2),
          title: conflictsWithSelected(row) ? "与已选环境使用相同的接口域名，只能选择一个" : undefined, "aria-label": `选择环境 ${row.name}` }),
      }}
      columns={[
        { title: "环境名称", dataIndex: "name", width: 210, render: (name, row) => <Space wrap><span>{name}</span>{selected.includes(row.id) ? <Tag color="cyan">环境{selected.indexOf(row.id) === 0 ? "一" : "二"}</Tag> : null}</Space> },
        { title: "服务域名", dataIndex: "source", width: 170, render: (value) => value === "private" ? "私有域名（private）" : "正式域名" },
        { title: "操作", width: 140, render: (_, row) => <Space><Button type="link" disabled={saving} onClick={() => initialize(row)}>编辑</Button>
          <Popconfirm title="删除此环境？" disabled={settings?.selected_ids.includes(row.id) || saving} onConfirm={() => void remove(row)} okText="删除" cancelText="取消">
            <Button type="link" danger disabled={settings?.selected_ids.includes(row.id) || saving}>删除</Button>
          </Popconfirm></Space> },
      ]} />
    <div className="comparison-environment-selection"><span>{selected.length === 2 ? `${changed ? "待应用" : "已应用"}：${names[0]} ↔ ${names[1]}` : `已选择 ${selected.length} / 2 个环境`}</span>
      <Button type="primary" loading={saving} disabled={selected.length !== 2 || conflictingSelection || !changed || loading} onClick={() => void select()}>{selected.length === 2 && !changed ? "已应用" : "应用对比环境"}</Button>
    </div>
  </section>
    <Drawer title={editing ? "编辑对比环境" : "新增对比环境"} width={640} open={open} onClose={() => { if (!saving) setOpen(false); }} maskClosable={!saving} keyboard={!saving}
      extra={<Space><Button disabled={saving} onClick={() => setOpen(false)}>取消</Button><Button type="primary" loading={saving} onClick={() => void save()}>保存</Button></Space>}>
      <Form form={form} layout="vertical" disabled={saving}>
        <Form.Item name="name" label="环境名称" rules={[{ required: true, whitespace: true, message: "请输入环境名称" }]}><Input maxLength={64} placeholder="例如：预发环境89" /></Form.Item>
        <Form.Item name="source" label="服务域名" rules={[{ required: true }]} extra="目录和访问令牌沿用基础设置中对应的配置。">
          <Select options={[{ value: "private", label: "私有域名（api.private / dtf.private / oss.private）" }, { value: "public", label: "正式域名（api.designorder.cn / dtf.designorder.cn）" }]} />
        </Form.Item>
        <Form.Item name="hosts" label="Hosts" extra="每行填写 IP 和域名，留空使用默认 DNS。支持 # 注释及同一行多个域名。">
          <Input.TextArea rows={12} maxLength={16384} spellCheck={false} placeholder={"47.103.98.89 api.designorder.cn\n47.103.98.89 dtf.designorder.cn"} className="comparison-hosts-input" />
        </Form.Item>
      </Form>
    </Drawer>
  </div>;
}
