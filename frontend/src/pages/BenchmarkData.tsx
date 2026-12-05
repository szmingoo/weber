import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Descriptions, Drawer, Empty, Form, Image, Input, Modal, Popconfirm, Select, Space, Spin, Table, Tag, Upload, message } from "antd";
import { InboxOutlined, PlusOutlined, SearchOutlined } from "@ant-design/icons";
import type { UploadFile } from "antd/es/upload/interface";
import { benchmarkImageUrl, createBenchmarkData, deleteBenchmarkData, downloadBenchmarkData, fetchBenchmarkData, fetchBenchmarkDetail, type BenchmarkData } from "../benchmarkDataApi";
import "./BenchmarkData.css";

const bytes = (size: number) => size < 1024 ? `${size} B` : size < 1024 * 1024 ? `${(size / 1024).toFixed(1)} KB` : `${(size / 1024 / 1024).toFixed(1)} MB`;
const stamp = (value: string) => value.replace("T", " ").split(".")[0];

export default function BenchmarkDataPage() {
  const [items, setItems] = useState<BenchmarkData[]>([]), [total, setTotal] = useState(0);
  const [page, setPage] = useState(1), [keyword, setKeyword] = useState(""), [name, setName] = useState("");
  const [kind, setKind] = useState<BenchmarkData["kind"]>(), [version, setVersion] = useState(0);
  const [loading, setLoading] = useState(false), [error, setError] = useState("");
  const [open, setOpen] = useState(false), [saving, setSaving] = useState(false), [deleting, setDeleting] = useState<number>();
  const [previewId, setPreviewId] = useState<number>(), [preview, setPreview] = useState<BenchmarkData>(), [previewError, setPreviewError] = useState("");
  const [form] = Form.useForm<{ name: string; file: UploadFile[] }>();
  const submitLock = useRef(false);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true);
    void fetchBenchmarkData(page, name, kind, controller.signal).then(result => {
      if (!controller.signal.aborted) { setItems(result.items); setTotal(result.total); setError(""); }
    }).catch(reason => { if (!controller.signal.aborted) setError((reason as Error).message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [page, name, kind, version]);
  useEffect(() => {
    setPreview(undefined); setPreviewError("");
    if (previewId === undefined) return;
    const controller = new AbortController();
    void fetchBenchmarkDetail(previewId, controller.signal).then(value => { if (!controller.signal.aborted) setPreview(value); })
      .catch(reason => { if (!controller.signal.aborted) setPreviewError((reason as Error).message); });
    return () => controller.abort();
  }, [previewId]);
  const refresh = useCallback(() => setVersion(value => value + 1), []);
  const submit = async (values: { name: string; file: UploadFile[] }) => {
    const file = values.file?.[0]?.originFileObj;
    if (submitLock.current || !file) return;
    submitLock.current = true; setSaving(true);
    try {
      await createBenchmarkData(values.name, file); message.success("基准数据已新增");
      setOpen(false); form.resetFields(); setPage(1); setName(""); setKeyword(""); setKind(undefined); refresh();
    } catch (reason) { message.error((reason as Error).message); }
    finally { submitLock.current = false; setSaving(false); }
  };
  const remove = async (item: BenchmarkData) => {
    if (deleting !== undefined) return;
    setDeleting(item.id);
    try {
      await deleteBenchmarkData(item.id); message.success("基准数据已删除");
      if (previewId === item.id) setPreviewId(undefined);
      if (items.length === 1 && page > 1) setPage(page - 1); else refresh();
    } catch (reason) { message.error((reason as Error).message); }
    finally { setDeleting(undefined); }
  };
  const download = (item: BenchmarkData) => { void downloadBenchmarkData(item).catch(reason => message.error((reason as Error).message)); };
  return <div className="benchmark-data-page">
    <div className="benchmark-data-toolbar"><Space wrap>
      <Input aria-label="搜索数据名称" allowClear prefix={<SearchOutlined />} placeholder="搜索数据名称" value={keyword}
        onChange={event => { setKeyword(event.target.value); if (!event.target.value) { setName(""); setPage(1); } }} onPressEnter={() => { setName(keyword.trim()); setPage(1); }} />
      <Select aria-label="基准数据类型" placeholder="数据类型" allowClear value={kind} style={{ width: 130 }} options={[{ value: "json", label: "JSON" }, { value: "image", label: "图片" }]} onChange={value => { setKind(value); setPage(1); }} />
    </Space><Button type="primary" icon={<PlusOutlined />} onClick={() => { form.resetFields(); setOpen(true); }}>新增基准数据</Button></div>
    {error && <Alert type="error" showIcon message={error} action={<Button onClick={refresh}>重试</Button>} />}
    <Table<BenchmarkData> rowKey="id" loading={loading} dataSource={items} scroll={{ x: 900 }} locale={{ emptyText: <Empty description="暂无基准数据" /> }}
      pagination={{ current: page, pageSize: 20, total, showSizeChanger: false, onChange: setPage, showTotal: count => `共 ${count} 条数据` }} columns={[
        { title: "数据名称", dataIndex: "name", ellipsis: true, render: (_, item) => <Button type="link" className="benchmark-data-name" onClick={() => setPreviewId(item.id)}>{item.name}</Button> },
        { title: "类型", dataIndex: "kind", width: 100, render: value => <Tag color={value === "json" ? "blue" : "purple"}>{value === "json" ? "JSON" : "图片"}</Tag> },
        { title: "文件名称", dataIndex: "filename", ellipsis: true }, { title: "大小", dataIndex: "size", width: 110, render: bytes },
        { title: "创建时间", dataIndex: "created_at", width: 180, render: stamp },
        { title: "操作", width: 200, render: (_, item) => <Space size={0}>
          <Button type="link" onClick={() => setPreviewId(item.id)}>查看</Button><Button type="link" onClick={() => download(item)}>下载</Button>
          <Popconfirm title={`删除“${item.name}”？`} onConfirm={() => void remove(item)} okText="删除" cancelText="取消" disabled={deleting !== undefined}>
            <Button danger type="link" loading={deleting === item.id} disabled={deleting !== undefined}>删除</Button></Popconfirm>
        </Space> },
      ]} />
    <Modal title="新增基准数据" open={open} okText="保存" cancelText="取消" confirmLoading={saving} onOk={() => form.submit()} onCancel={() => { if (!saving) setOpen(false); }} maskClosable={!saving} destroyOnClose>
      <Form form={form} layout="vertical" onFinish={values => void submit(values)} autoComplete="off" disabled={saving}>
        <Form.Item name="name" label="数据名称" rules={[{ required: true, whitespace: true, message: "请输入数据名称" }, { max: 128, message: "数据名称不能超过 128 字符" }]}><Input placeholder="请输入数据名称" maxLength={128} /></Form.Item>
        <Form.Item name="file" label="上传文件" valuePropName="fileList" getValueFromEvent={event => event.fileList} rules={[{ required: true, type: "array", min: 1, message: "请上传 JSON 文件或图片" }]}>
          <Upload.Dragger accept=".json,.png,.jpg,.jpeg,.webp,.gif,.bmp" maxCount={1} beforeUpload={file => {
            if (!/\.(json|png|jpg|jpeg|webp|gif|bmp)$/i.test(file.name)) { message.error("请上传 JSON 文件或图片"); return Upload.LIST_IGNORE; }
            if (!file.size || file.size > 20 * 1024 * 1024) { message.error("请选择非空且不超过 20 MB 的文件"); return Upload.LIST_IGNORE; }
            return false;
          }}><p className="ant-upload-drag-icon"><InboxOutlined /></p><p className="ant-upload-text">点击或拖入 JSON 文件或图片</p><p className="ant-upload-hint">支持 JSON、PNG、JPG、WEBP、GIF、BMP，单个文件不超过 20 MB</p></Upload.Dragger>
        </Form.Item>
      </Form>
    </Modal>
    <Drawer title={preview?.name || "基准数据"} open={previewId !== undefined} width={800} onClose={() => setPreviewId(undefined)} extra={preview && <Button onClick={() => download(preview)}>下载文件</Button>}>
      {previewError ? <Alert type="error" showIcon message={previewError} /> : !preview ? <Spin /> : <>
        <Descriptions column={1} size="small" items={[{ key: "file", label: "文件名称", children: preview.filename }, { key: "type", label: "数据类型", children: preview.kind === "json" ? "JSON" : "图片" }, { key: "size", label: "文件大小", children: bytes(preview.size) },
          ...(preview.width ? [{ key: "dimensions", label: "图片尺寸", children: `${preview.width} × ${preview.height}` }] : []), { key: "time", label: "创建时间", children: stamp(preview.created_at) }]} />
        {preview.kind === "image" ? <div className="benchmark-data-image"><Image src={benchmarkImageUrl(preview.id)} alt={preview.name} /></div>
          : <>{preview.preview_truncated && <p>文件较大，仅展示部分内容，可下载查看完整文件。</p>}<pre className="benchmark-data-json">{preview.preview_text}</pre></>}
      </>}
    </Drawer>
  </div>;
}
