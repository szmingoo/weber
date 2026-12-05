import { useEffect, useRef, useState } from "react";
import { Alert, Button, Empty, Form, Input, Modal, Popconfirm, Space, Table, Tag, message } from "antd";
import { PlusOutlined, SearchOutlined } from "@ant-design/icons";
import { deleteBenchmarkComparison, fetchBenchmarkComparisons, saveBenchmarkComparison, type BenchmarkComparisonInput, type BenchmarkComparisonTask } from "../benchmarkComparisonApi";
import BenchmarkSourceSelect from "./BenchmarkSourceSelect";
import "./BenchmarkData.css";

const stamp = (value: string) => value.replace("T", " ").split(".")[0];
export default function BenchmarkComparisonPage() {
  const [items, setItems] = useState<BenchmarkComparisonTask[]>([]), [total, setTotal] = useState(0), [page, setPage] = useState(1);
  const [keyword, setKeyword] = useState(""), [name, setName] = useState(""), [version, setVersion] = useState(0);
  const [loading, setLoading] = useState(false), [error, setError] = useState("");
  const [open, setOpen] = useState(false), [editing, setEditing] = useState<BenchmarkComparisonTask>();
  const [saving, setSaving] = useState(false), [deleting, setDeleting] = useState<number>();
  const [form] = Form.useForm<BenchmarkComparisonInput>(); const submitLock = useRef(false);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true);
    void fetchBenchmarkComparisons(page, name, controller.signal).then(result => {
      if (!controller.signal.aborted) { setItems(result.items); setTotal(result.total); setError(""); }
    }).catch(reason => { if (!controller.signal.aborted) setError((reason as Error).message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [page, name, version]);
  const show = (item?: BenchmarkComparisonTask) => {
    setEditing(item); form.resetFields();
    if (item) form.setFieldsValue({ name: item.name, benchmark_data_id: item.benchmark_data_id, automation_case_id: item.automation_case_id });
    setOpen(true);
  };
  const submit = async (value: BenchmarkComparisonInput) => {
    if (submitLock.current) return;
    submitLock.current = true; setSaving(true);
    try {
      await saveBenchmarkComparison(value, editing); message.success(editing ? "对比任务已更新" : "对比任务已新增");
      setOpen(false); setPage(1); setName(""); setKeyword(""); setVersion(v => v + 1);
    } catch (reason) { message.error((reason as Error).message); }
    finally { submitLock.current = false; setSaving(false); }
  };
  const remove = async (item: BenchmarkComparisonTask) => {
    if (deleting !== undefined) return;
    setDeleting(item.id);
    try {
      await deleteBenchmarkComparison(item.id); message.success("对比任务已删除");
      if (items.length === 1 && page > 1) setPage(page - 1); else setVersion(v => v + 1);
    } catch (reason) { message.error((reason as Error).message); }
    finally { setDeleting(undefined); }
  };
  return <div className="benchmark-data-page">
    <div className="benchmark-data-toolbar"><Input aria-label="搜索对比任务名称" allowClear prefix={<SearchOutlined />} placeholder="搜索任务名称" style={{ width: 280 }} value={keyword}
      onChange={event => { setKeyword(event.target.value); if (!event.target.value) { setName(""); setPage(1); } }} onPressEnter={() => { setName(keyword.trim()); setPage(1); }} />
      <Button type="primary" icon={<PlusOutlined />} onClick={() => show()}>新增对比任务</Button></div>
    {error && <Alert type="error" showIcon message={error} action={<Button onClick={() => setVersion(v => v + 1)}>重试</Button>} />}
    <Table<BenchmarkComparisonTask> rowKey="id" dataSource={items} loading={loading} scroll={{ x: 900 }} locale={{ emptyText: <Empty description="暂无对比任务" /> }}
      pagination={{ current: page, pageSize: 20, total, showSizeChanger: false, onChange: setPage, showTotal: count => `共 ${count} 个任务` }} columns={[
        { title: "任务名称", dataIndex: "name", ellipsis: true },
        { title: "基准数据", ellipsis: true, render: (_, item) => <span>{item.benchmark_data.name} <Tag color={item.benchmark_data.kind === "json" ? "blue" : "purple"}>{item.benchmark_data.kind === "json" ? "JSON" : "图片"}</Tag></span> },
        { title: "自动化任务", ellipsis: true, render: (_, item) => item.automation_task.title },
        { title: "创建时间", dataIndex: "created_at", width: 180, render: stamp },
        { title: "操作", width: 140, render: (_, item) => <Space size={0}><Button type="link" onClick={() => show(item)}>编辑</Button>
          <Popconfirm title={`删除“${item.name}”？`} onConfirm={() => void remove(item)} okText="删除" cancelText="取消" disabled={deleting !== undefined}><Button type="link" danger loading={deleting === item.id} disabled={deleting !== undefined}>删除</Button></Popconfirm></Space> },
      ]} />
    <Modal title={editing ? "编辑对比任务" : "新增对比任务"} open={open} width={600} okText="保存" cancelText="取消" confirmLoading={saving} onOk={() => form.submit()} onCancel={() => { if (!saving) setOpen(false); }} maskClosable={!saving} destroyOnClose>
      <Form form={form} layout="vertical" onFinish={value => void submit(value)} autoComplete="off" disabled={saving}>
        <Form.Item label="任务名称" name="name" rules={[{ required: true, whitespace: true, message: "请输入任务名称" }, { max: 128, message: "任务名称不能超过 128 字符" }]}><Input placeholder="请输入任务名称" maxLength={128} /></Form.Item>
        <Form.Item label="选择基准数据" name="benchmark_data_id" rules={[{ required: true, message: "请选择基准数据" }]}><BenchmarkSourceSelect source="data" seed={editing?.benchmark_data} disabled={saving} /></Form.Item>
        <Form.Item label="选择自动化任务" name="automation_case_id" rules={[{ required: true, message: "请选择自动化任务" }]}><BenchmarkSourceSelect source="automation" seed={editing?.automation_task} disabled={saving} /></Form.Item>
      </Form>
    </Modal>
  </div>;
}
