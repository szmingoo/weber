import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Empty, Form, Input, Pagination, Popconfirm, Progress, Spin, Tag, Tooltip, Upload, message } from "antd";
import type { UploadFile } from "antd/es/upload/interface";
import { DeleteOutlined, DownloadOutlined, PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { businessCapabilities, businessJob, businessJobs, cancelBusinessJob, createBusinessJob, deleteBusinessJob, downloadBusinessCases, previewBusinessCases, retryBusinessJob } from "../businessTestingApi";
import type { BusinessCapabilities, BusinessImportPreview, BusinessTestJob, BusinessTestKind, BusinessTestStatus, BusinessTestSummary } from "../businessTestingApi";
import "./BusinessTesting.css";
import { BusinessUploadContent } from "../BusinessUploadContent";
import { BUSINESS_HISTORY_PAGE_SIZE } from "../businessHistory";

const STATUS: Record<BusinessTestStatus, { label: string; color: string }> = {
  queued: { label: "排队中", color: "default" }, running: { label: "处理中", color: "processing" },
  completed: { label: "已完成", color: "success" }, failed: { label: "失败", color: "error" }, cancelled: { label: "已停止", color: "warning" },
};
const active = (item: BusinessTestSummary | null) => !!item && ["queued", "running"].includes(item.status);
const date = (value: string) => value.replace("T", " ").split(".")[0];

export default function BusinessTestingPage({ kind }: { kind: BusinessTestKind }) {
  const reviewing = kind === "review";
  const [form] = Form.useForm<{ title: string; description: string }>();
  const [capabilities, setCapabilities] = useState<BusinessCapabilities>();
  const [configError, setConfigError] = useState("");
  const [files, setFiles] = useState<UploadFile[]>([]), [caseFiles, setCaseFiles] = useState<UploadFile[]>([]);
  const [defectFiles, setDefectFiles] = useState<UploadFile[]>([]);
  const [preview, setPreview] = useState<BusinessImportPreview>();
  const [previewError, setPreviewError] = useState(""), [previewing, setPreviewing] = useState(false);
  const [items, setItems] = useState<BusinessTestSummary[]>([]), [total, setTotal] = useState(0), [page, setPage] = useState(1);
  const [listError, setListError] = useState(""), [detailError, setDetailError] = useState("");
  const [selectedId, setSelectedId] = useState<number>(), [selected, setSelected] = useState<BusinessTestJob | null>(null);
  const [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [exporting, setExporting] = useState(false);
  const [loadingList, setLoadingList] = useState(false);
  const [deletingId, setDeletingId] = useState<number>();
  const deleting = useRef(false), viewState = useRef({ selectedId, page, items });
  viewState.current = { selectedId, page, items };
  const listSequence = useRef(0), previewSequence = useRef(0);
  const listActive = items.some(active);

  const loadConfig = useCallback(async () => {
    try { setCapabilities(await businessCapabilities()); setConfigError(""); }
    catch (error) { setConfigError((error as Error).message); }
  }, []);
  const loadList = useCallback(async (targetPage = page) => {
    const sequence = ++listSequence.current;
    setLoadingList(true);
    try { const result = await businessJobs(kind, targetPage); if (sequence === listSequence.current) { setItems(result.items); setTotal(result.total); setListError(""); } }
    catch (error) { if (sequence === listSequence.current) setListError((error as Error).message); }
    finally { if (sequence === listSequence.current) setLoadingList(false); }
  }, [kind, page]);
  useEffect(() => { void loadConfig(); }, [loadConfig]);
  useEffect(() => { void loadList(); }, [loadList]);
  useEffect(() => {
    if (!listActive) return;
    const timer = window.setInterval(() => void loadList(), 4000);
    return () => window.clearInterval(timer);
  }, [listActive, loadList]);
  useEffect(() => {
    if (selectedId === undefined) return;
    let cancelled = false, timer: ReturnType<typeof setTimeout>;
    setLoading(true); setDetailError("");
    const load = async () => {
      try {
        const value = await businessJob(selectedId);
        if (cancelled) return;
        if (value.kind !== kind) { setDetailError("任务类型不匹配"); return; }
        setSelected(value); setDetailError("");
        if (active(value)) timer = setTimeout(load, 2500);
        else void loadList();
      } catch (error) { if (!cancelled) { setDetailError((error as Error).message); timer = setTimeout(load, 5000); } }
      finally { if (!cancelled) setLoading(false); }
    };
    void load();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [selectedId, kind, loadList]);

  const newJob = () => {
    setSelectedId(undefined); setSelected(null); setDetailError(""); setLoading(false); form.resetFields();
    setFiles([]); setCaseFiles([]); setDefectFiles([]); setPreview(undefined); setPreviewError(""); ++previewSequence.current;
  };
  const chooseCaseFile = async (nextFiles: UploadFile[]) => {
    setCaseFiles(nextFiles); setPreview(undefined); setPreviewError("");
    const sequence = ++previewSequence.current, file = nextFiles[0]?.originFileObj;
    if (!file) { setPreviewing(false); return; }
    setPreviewing(true);
    try { const value = await previewBusinessCases(file); if (sequence === previewSequence.current) setPreview(value); }
    catch (error) { if (sequence === previewSequence.current) setPreviewError((error as Error).message); }
    finally { if (sequence === previewSequence.current) setPreviewing(false); }
  };
  const submit = async ({ title, description }: { title?: string; description?: string }) => {
    if (!files.some(file => file.originFileObj)) { message.warning("请上传需求文档"); return; }
    if (reviewing && (!preview || !caseFiles[0]?.originFileObj)) { message.warning("请先导入格式正确的用例文件"); return; }
    const data = new FormData(); data.append("kind", kind); data.append("title", title?.trim() || ""); data.append("description", description?.trim() || "");
    files.forEach(file => { if (file.originFileObj) data.append("files", file.originFileObj); });
    defectFiles.forEach(file => { if (file.originFileObj) data.append("defect_files", file.originFileObj); });
    if (reviewing && caseFiles[0]?.originFileObj) data.append("case_file", caseFiles[0].originFileObj);
    setBusy(true);
    try { const value = await createBusinessJob(data); setSelectedId(value.id); setSelected(value); setPage(1); await loadList(1); message.success("任务已提交"); }
    catch (error) { message.error((error as Error).message); }
    finally { setBusy(false); }
  };
  const cancel = async () => {
    if (!selected) return;
    setBusy(true);
    try { setSelected(await cancelBusinessJob(selected.id)); await loadList(); }
    catch (error) { message.error((error as Error).message); }
    finally { setBusy(false); }
  };
  const retry = async () => {
    if (!selected) return;
    setBusy(true);
    try { const value = await retryBusinessJob(selected.id); setSelectedId(value.id); setSelected(value); setPage(1); await loadList(1); }
    catch (error) { message.error((error as Error).message); }
    finally { setBusy(false); }
  };
  const remove = async (id: number) => {
    if (deleting.current) return;
    deleting.current = true; setDeletingId(id);
    try {
      await deleteBusinessJob(id);
      ++listSequence.current;
      const current = viewState.current;
      if (current.selectedId === id) newJob();
      setItems(previous => previous.filter(item => item.id !== id)); setTotal(previous => Math.max(0, previous - 1));
      if (current.items.length === 1 && current.items[0].id === id && current.page > 1) setPage(current.page - 1);
      else await loadList(current.page);
      message.success("任务已永久删除");
    }
    catch (error) { message.error((error as Error).message); }
    finally { deleting.current = false; setDeletingId(undefined); }
  };
  const download = async (id?: number) => {
    setExporting(true);
    try { await downloadBusinessCases(id); }
    catch (error) { message.error((error as Error).message); }
    finally { setExporting(false); }
  };
  const selectJob = (value: BusinessTestSummary) => {
    if (value.id === selectedId) return;
    setSelectedId(value.id); setSelected(null);
  };
  const warnings = selected?.files.flatMap(file => file.warnings || []) || [];
  const progress = selected?.progress;
  const percent = selected?.status === "completed" ? 100 : progress?.total ? Math.round(100 * (progress.completed || 0) / progress.total) : 0;
  const outcomeError = (selected?.error || "").replaceAll("请重新处理", reviewing ? "请重新评审" : "请重新生成");
  const resultSummary = selected?.status === "completed"
    ? reviewing
      ? `已评审 ${selected.original_count} 条测试用例，新增补充了 ${selected.supplement_count} 条用例，修补了 ${selected.revised_count} 条用例，请下载全量用例，人工复核下是否有遗漏的测试点，也可以重新评审。`
      : `已生成 ${selected.case_count} 条测试用例，请下载全量用例，人工复核下是否有遗漏的测试点，也可以重新生成用例。`
    : selected?.status === "failed" ? outcomeError : "";
  const historicalDefectUpload = <Form.Item label="历史缺陷文件（选填）">
    <Upload.Dragger className="business-defect-uploader" accept=".pdf,.docx,.xlsx,.xls,.md,.txt,.csv" maxCount={1} showUploadList={false} fileList={defectFiles} beforeUpload={file => {
      if (!/\.(pdf|docx|xlsx|xls|md|txt|csv)$/i.test(file.name)) { message.error("不支持该历史缺陷文件格式"); return Upload.LIST_IGNORE; }
      if (file.size > 10 * 1024 * 1024) { message.error("单个历史缺陷文件不能超过 10 MB"); return Upload.LIST_IGNORE; }
      return false;
    }} onChange={({ fileList }) => setDefectFiles(fileList)}>
      <BusinessUploadContent files={defectFiles} text="点击或拖入历史缺陷文件" hint="支持 PDF、Word、Excel、Markdown、TXT、CSV，仅限一个文件，不超过 10 MB" onRemove={uid => setDefectFiles(previous => previous.filter(file => file.uid !== uid))} />
    </Upload.Dragger>
  </Form.Item>;

  return <div className="business-testing-page">
    <div className="business-heading"><p>{reviewing ? "检查用例质量与场景覆盖，修订并补充全量用例" : "上传需求文档并填写描述，生成细粒度测试用例"}</p>
      <Button type="primary" icon={<PlusOutlined />} onClick={newJob}>{reviewing ? "新建评审" : "新建任务"}</Button></div>
    <div className="business-layout">
      <aside className="business-history page-card">
        <div className="business-section-heading"><strong>历史记录</strong><Button size="small" type="text" aria-label="刷新历史记录" icon={<ReloadOutlined />} onClick={() => void loadList()} /></div>
        {listError ? <Alert type="error" message={listError} showIcon /> : null}
        <div className="business-history-list">
        <Spin spinning={loadingList}><div>
        {!items.length && !listError && !loadingList ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无历史记录" /> : null}
        {items.map(item => <div className="business-history-row" key={item.id} data-job-id={item.id}><button type="button" aria-pressed={selectedId === item.id} className={`business-history-item${selectedId === item.id ? " selected" : ""}`} onClick={() => selectJob(item)}>
            <div><strong title={item.title}>{item.title}</strong><Tag color={STATUS[item.status].color}>{STATUS[item.status].label}</Tag></div>
            <span>{date(item.created_at)}{item.status === "completed" ? ` · ${item.case_count} 条用例` : ""}</span>
          </button>
          <Popconfirm title="永久删除该任务及关联资料？" okText="永久删除" cancelText="取消" onConfirm={() => remove(item.id)} disabled={active(item) || deletingId !== undefined}>
            <Button className="business-history-delete" size="small" type="text" danger aria-label={`删除历史记录：${item.title}`} title={active(item) ? "请先停止任务再删除" : "永久删除"} disabled={active(item) || deletingId !== undefined} loading={deletingId === item.id} icon={<DeleteOutlined />} />
          </Popconfirm></div>
        )}
        </div></Spin>
        </div>
        {total > BUSINESS_HISTORY_PAGE_SIZE ? <Pagination size="small" simple current={page} total={total} pageSize={BUSINESS_HISTORY_PAGE_SIZE} disabled={deletingId !== undefined} onChange={setPage} /> : null}
      </aside>
      <main className={`business-main${selectedId === undefined ? " business-main-form" : ""}`}>
        {selectedId === undefined ? <section className="business-form page-card">
          {configError ? <Alert type="error" message={configError} action={<Button onClick={() => void loadConfig()}>重试</Button>} /> : null}
          {capabilities && !capabilities.model_ready ? <Alert type="warning" message={capabilities.error || "请先配置 AI 模型"} showIcon /> : null}
          <Form form={form} layout="vertical" onFinish={submit}>
            <Form.Item label="需求名称" name="title" rules={[{ required: true, whitespace: true, message: "请输入需求名称" }, { max: 20, message: "需求名称不能超过 20 个字" }]}>
              <Input placeholder="请输入需求名称" maxLength={20} />
            </Form.Item>
            <div className={`business-upload-row${reviewing ? " business-upload-row-review" : ""}`}>
            {reviewing ? <Form.Item label="导入测试用例" required>
              <Upload.Dragger accept=".xlsx,.xls,.csv" maxCount={1} showUploadList={false} fileList={caseFiles} beforeUpload={() => false} onChange={({ fileList }) => void chooseCaseFile(fileList)}>
                <BusinessUploadContent files={caseFiles} text="点击或拖入用例文件" hint="支持 Excel、CSV，必须包含：用例名称、操作步骤、预期结果" onRemove={uid => void chooseCaseFile(caseFiles.filter(file => file.uid !== uid))} />
              </Upload.Dragger>
              {previewing ? <div className="business-import-status"><Spin size="small" /> 正在检查文件</div> : null}
              {previewError ? <Alert type="error" showIcon message={previewError} /> : null}
            </Form.Item> : null}
            <Form.Item label="需求文档" required>
              <Upload.Dragger accept=".pdf,.docx,.xlsx,.xls,.md,.txt,.csv" maxCount={1} showUploadList={false} fileList={files} beforeUpload={() => false} onChange={({ fileList }) => setFiles(fileList)}>
                <BusinessUploadContent files={files} text="点击或拖入需求文档" hint="支持 PDF、Word、Excel、Markdown、TXT、CSV，不超过 10 MB；文档内图片会由多模态模型识别" onRemove={uid => setFiles(previous => previous.filter(file => file.uid !== uid))} />
              </Upload.Dragger>
            </Form.Item>
            {historicalDefectUpload}
            </div>
            <Form.Item label="简短需求描述" name="description" rules={[{ required: true, whitespace: true, message: "请输入简短需求描述" }, { max: 200, message: "简短需求描述不能超过 200 个字" }]}>
              <Input.TextArea rows={4} maxLength={200} showCount placeholder={reviewing ? "可补充业务背景、重点关注的流程或本次变更" : "简要描述功能目标、主要流程和重点关注的规则"} />
            </Form.Item>
            <Button type="primary" htmlType="submit" size="large" block loading={busy} disabled={!capabilities?.model_ready || !files.some(file => file.originFileObj) || previewing || (reviewing && !preview)}>{reviewing ? "开始AI评审" : "开始AI生成用例"}</Button>
          </Form>
        </section> : <>
          {detailError ? <Alert type="error" showIcon message={detailError} /> : null}
          {loading && !selected ? <div className="business-loading page-card"><Spin /></div> : null}
          {selected ? <>
            <section className="business-result-heading page-card">
              <div className="business-result-title"><div className="business-result-name"><Tag color={STATUS[selected.status].color}>{STATUS[selected.status].label}</Tag><h3>{selected.title}</h3></div>
                {active(selected) ? <Button onClick={() => void cancel()} loading={busy} disabled={selected.cancel_requested}>{selected.cancel_requested ? "正在停止" : "停止任务"}</Button> : null}</div>
              {selected.description ? <p className="business-result-description">{selected.description}</p> : null}
              <small className="business-result-meta">{date(selected.created_at)}{selected.model_name ? ` · ${selected.model_name}` : ""} · {selected.files.length} 个文件</small>
              {warnings.length ? <Alert type="warning" message={[...new Set(warnings)].join("；")} showIcon /> : null}
            </section>
            <section className="business-result-summary page-card">
              <div className="business-progress"><span>{selected.cancel_requested && active(selected) ? "当前模型调用结束后停止" : progress?.stage || STATUS[selected.status].label}</span><Progress percent={percent} status={selected.status === "failed" ? "exception" : selected.status === "completed" ? "success" : active(selected) ? "active" : "normal"} size="small" /></div>
              <div className={`business-counts${reviewing ? "" : " business-counts-single"}`}><div><strong>{selected.case_count}</strong><span>全量用例</span></div>
                {reviewing ? <><div><strong>{selected.original_count}</strong><span>原始用例</span></div><div><strong>{selected.revised_count}</strong><span>已修订</span></div><div><strong>{selected.supplement_count}</strong><span>新增补充</span></div></> : null}</div>
              {resultSummary ? <p className={`business-summary${selected.status === "failed" && !reviewing ? " business-summary-failed" : ""}`}>{resultSummary}</p> : null}
              <div className="business-result-actions">
                <Tooltip title={active(selected) ? `正在${reviewing ? "评审" : "生成"}中，请稍后` : undefined}>
                  <span className="business-result-action"><Button type="primary" icon={<ReloadOutlined />} disabled={active(selected)} onClick={() => void retry()} loading={busy}>重新{reviewing ? "评审" : "生成"}</Button></span>
                </Tooltip>
                <Button type="primary" icon={<DownloadOutlined />} disabled={selected.status !== "completed"} loading={exporting} onClick={() => void download(selected.id)}>导出全量用例</Button>
              </div>
            </section>
          </> : null}
        </>}
      </main>
    </div>
  </div>;
}
