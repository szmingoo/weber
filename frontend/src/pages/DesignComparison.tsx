import { useEffect, useRef, useState } from "react";
import { Alert, Button, Drawer, Empty, Pagination, Popconfirm, Space, Spin, Tag, message } from "antd";
import { ArrowRightOutlined, DeleteOutlined, DiffOutlined, DownloadOutlined, HistoryOutlined, LinkOutlined, PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { useSearchParams } from "react-router-dom";
import dayjs from "dayjs";
import { FIGMA_SETTINGS_CHANGED_KEY } from "../api";
import { analyseComparison, captureComparison, deleteComparison, downloadComparisonReport, fetchComparison, fetchComparisonCapabilities, fetchComparisons, prepareComparison,
  type Comparison, type ComparisonCapabilities, type ComparisonSummary } from "../designComparisonApi";
import AutomationComparisonInput, { emptyAutomation } from "./AutomationComparisonInput";
import ComparisonWorkspace from "./ComparisonWorkspace";
import "./DesignComparison.css";

const STATUS = { draft: { label: "待开始", color: "default" }, ready: { label: "待获取截图", color: "blue" }, captured: { label: "待对比", color: "cyan" },
  queued: { label: "排队中", color: "processing" }, running: { label: "执行中", color: "processing" }, completed: { label: "已完成", color: "success" }, failed: { label: "操作失败", color: "error" } } as const;
const active = (item: ComparisonSummary) => item.status === "queued" || item.status === "running";
const date = (value: string) => dayjs(value).format("MM-DD HH:mm");
type Action = "prepare" | "capture" | "compare";

export default function DesignComparisonPage() {
  const [params, setParams] = useSearchParams();
  const reportValue = Number(params.get("report"));
  const selectedId = Number.isInteger(reportValue) && reportValue > 0 ? reportValue : null;
  const [draft, setDraft] = useState(emptyAutomation);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [createBusy, setCreateBusy] = useState(false);
  const [capabilities, setCapabilities] = useState<ComparisonCapabilities | null>(null);
  const [configurationError, setConfigurationError] = useState("");
  const [configurationVersion, setConfigurationVersion] = useState(0);
  const [items, setItems] = useState<ComparisonSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [listVersion, setListVersion] = useState(0);
  const [listError, setListError] = useState("");
  const [listLoading, setListLoading] = useState(true);
  const [selected, setSelected] = useState<Comparison | null>(null);
  const [detailError, setDetailError] = useState("");
  const [detailVersion, setDetailVersion] = useState(0);
  const [pending, setPending] = useState("");
  const [actionError, setActionError] = useState("");
  const [downloading, setDownloading] = useState(false);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const actionLock = useRef(false);
  const deleteLock = useRef(false);
  const viewId = useRef(selectedId);
  viewId.current = selectedId;
  const current = selected?.id === selectedId ? selected : null;

  useEffect(() => {
    const recheck = () => { if (!document.hidden) setConfigurationVersion(v => v + 1); };
    const settingsChanged = (event: StorageEvent) => { if (event.key === FIGMA_SETTINGS_CHANGED_KEY) recheck(); };
    window.addEventListener("focus", recheck); document.addEventListener("visibilitychange", recheck); window.addEventListener("storage", settingsChanged);
    return () => { window.removeEventListener("focus", recheck); document.removeEventListener("visibilitychange", recheck); window.removeEventListener("storage", settingsChanged); };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setConfigurationError("");
    void fetchComparisonCapabilities(controller.signal).then(setCapabilities).catch(error => { if (!controller.signal.aborted) setConfigurationError(error.message); });
    return () => controller.abort();
  }, [configurationVersion]);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    setListLoading(true);
    const load = async () => {
      try {
        const data = await fetchComparisons(historyOpen ? page : 1, controller.signal);
        if (controller.signal.aborted) return;
        setItems(data.items); setTotal(data.total); setListError("");
        if (data.active) timer = setTimeout(() => void load(), 2500);
      } catch (error) { if (!controller.signal.aborted) setListError((error as Error).message); }
      finally { if (!controller.signal.aborted) setListLoading(false); }
    };
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [page, listVersion, historyOpen]);
  useEffect(() => { setActionError(""); setPending(""); }, [selectedId]);
  useEffect(() => {
    if (!selectedId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    setDetailError("");
    const load = async () => {
      try {
        let data = await fetchComparison(selectedId, controller.signal);
        if (controller.signal.aborted) return;
        setSelected(data);
        if (data.status === "draft" && !data.design.width) {
          try { data = await prepareComparison(selectedId, controller.signal); }
          catch (error) { if (!controller.signal.aborted) setActionError((error as Error).message); }
        }
        if (controller.signal.aborted) return;
        setSelected(data); setDetailError("");
        if (active(data)) timer = setTimeout(() => void load(), 1500);
        else setListVersion(v => v + 1);
      } catch (error) { if (!controller.signal.aborted) setDetailError((error as Error).message); }
    };
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [selectedId, detailVersion]);

  const open = (id: number) => { setHistoryOpen(false); setParams({ report: String(id) }); window.scrollTo(0, 0); };
  const startNew = () => { setDraft(emptyAutomation()); setParams({}); window.scrollTo(0, 0); };
  const created = (item: Comparison) => { setSelected(item); open(item.id); setPage(1); setListVersion(v => v + 1); message.success("配置已保存，正在准备设计稿"); };
  const runAction = async (action: Action) => {
    if (!current || actionLock.current || active(current)) return;
    const id = current.id;
    actionLock.current = true; setPending(action); setActionError("");
    try {
      const updated = await ({ prepare: prepareComparison, capture: captureComparison, compare: analyseComparison }[action])(id);
      if (viewId.current === id) { setSelected(updated); setDetailVersion(v => v + 1); }
      setListVersion(v => v + 1);
    } catch (error) {
      if (viewId.current === id) {
        setActionError((error as Error).message);
        void fetchComparison(id).then(data => { if (viewId.current === id) setSelected(data); }).catch(() => {});
      }
    } finally { actionLock.current = false; if (viewId.current === id) setPending(""); }
  };
  const remove = async (item: ComparisonSummary) => {
    if (deleteLock.current) return;
    deleteLock.current = true; setDeletingId(item.id);
    try { await deleteComparison(item.id); if (selectedId === item.id) startNew(); if (items.length === 1 && page > 1) setPage(page - 1); setListVersion(v => v + 1); message.success("对比记录已删除"); }
    catch (error) { message.error((error as Error).message); }
    finally { deleteLock.current = false; setDeletingId(null); }
  };
  const download = async () => {
    if (!current) return;
    setDownloading(true);
    try { await downloadComparisonReport(current.id); } catch (error) { message.error((error as Error).message); } finally { setDownloading(false); }
  };
  return <div className="design-comparison-page">
    <header className="dc-heading"><div className="dc-heading-main">
      <div>{selectedId ? <h2>{current?.design.name || "设计对比"}</h2> : null}<p>{selectedId ? current ? `对比 #${current.id} · ${date(current.created_at)}` : "正在准备对比工作区" : "从设计稿开始，获取实际界面，再逐项核对差异。"}</p></div></div>
      <Space wrap><Button icon={<HistoryOutlined />} disabled={createBusy} onClick={() => { setPage(1); setHistoryOpen(true); }}>历史记录{total ? <span className="dc-history-count">{total}</span> : null}</Button>
        {current?.status === "completed" ? <Button icon={<DownloadOutlined />} loading={downloading} onClick={() => void download()}>下载报告</Button> : null}
        {selectedId ? <Button type="primary" icon={<PlusOutlined />} onClick={startNew}>新建对比</Button> : null}</Space>
    </header>
    {!selectedId ? <div className="dc-start-page"><section className="dc-start-panel">
      <div className="dc-start-intro"><span className="dc-start-eyebrow">DESIGN COMPARISON</span><div className="dc-start-symbol"><DiffOutlined /></div><h3>让设计与界面对齐</h3><p>关联一张 Figma 设计稿和自动化任务，按你的节奏完成对比。</p>
        <ol className="dc-start-flow"><li><span>01</span><div><strong>加载设计稿</strong><small>准备本次对比的设计基准</small></div></li><li><span>02</span><div><strong>获取截图</strong><small>手动运行自动化，采集最终界面</small></div></li><li><span>03</span><div><strong>开始对比</strong><small>标注差异，查看逐项说明</small></div></li></ol>
      </div><div className="dc-start-form"><header><span><LinkOutlined /></span><div><h3>准备对比素材</h3><p>先填写设计链接，再选择自动化任务。</p></div></header>
        {configurationError ? <Alert type="error" showIcon message={configurationError} action={<Button onClick={() => setConfigurationVersion(v => v + 1)}>重新检查</Button>} /> : null}
        <AutomationComparisonInput value={draft} onChange={setDraft} onCreated={created} capabilities={capabilities} onBusyChange={setCreateBusy} submitLabel="加载设计稿" />
      </div></section><p className="dc-start-history-note"><HistoryOutlined /> 对比会自动保存，可随时从右上角“历史记录”继续查看。</p></div> : detailError && !current ? <Alert type="error" showIcon message="对比记录加载失败" description={detailError} action={<Button onClick={() => setDetailVersion(v => v + 1)}>重新加载</Button>} />
      : !current ? <div className="dc-state-card dc-loading"><Spin size="large" /><p>正在准备对比工作区…</p></div>
      : <ComparisonWorkspace item={current} pending={pending} error={actionError || detailError} onAction={action => void runAction(action)} onUpdated={data => { setSelected(data); setListVersion(v => v + 1); }} />}
    <Drawer title={<Space>历史记录<Tag>{total}</Tag></Space>} open={historyOpen} onClose={() => setHistoryOpen(false)} width="min(500px, 100vw)" className="dc-history-drawer"
      extra={<Button type="text" icon={<ReloadOutlined />} aria-label="刷新历史记录" onClick={() => setListVersion(v => v + 1)} />}
      footer={total > 10 ? <Pagination size="small" current={page} pageSize={10} total={total} showSizeChanger={false} onChange={setPage} showTotal={count => `共 ${count} 条`} /> : null}>
      {listError ? <Alert type="error" showIcon message={listError} action={<Button onClick={() => setListVersion(v => v + 1)}>重试</Button>} /> : null}
      <Spin spinning={listLoading}><div className="dc-history-records">{items.map(item => <article className={`dc-history-card${item.id === selectedId ? " selected" : ""}`} key={item.id}>
        <button className="dc-history-open" type="button" aria-label={`打开历史对比 ${item.id}`} onClick={() => open(item.id)}><header><Tag color={STATUS[item.status].color}>{active(item) ? item.automation?.stage === "design" ? "读取设计稿" : item.automation?.stage === "capture" ? "获取截图中" : "对比中" : STATUS[item.status].label}</Tag><time>{date(item.created_at)}</time></header>
          <h3>{item.design.name || (item.automation?.case_title ? `对比 #${item.id}` : item.image_name) || `对比 #${item.id}`}</h3><p>{item.automation?.case_title || "历史对比记录"}</p><footer><span>{item.status === "completed" ? `${item.issue_count} 项差异` : item.status === "failed" ? "查看原因并重试" : item.progress}</span><span>{item.id === selectedId ? "当前对比" : "打开对比"} <ArrowRightOutlined /></span></footer></button>
        <Popconfirm title="删除对比记录及图片？" okText="删除" cancelText="取消" onConfirm={() => remove(item)} disabled={active(item) || deletingId !== null}><Button className="dc-history-delete" type="text" danger icon={<DeleteOutlined />} aria-label={`删除对比 ${item.id}`} disabled={active(item) || deletingId !== null} loading={deletingId === item.id} /></Popconfirm>
      </article>)}{!items.length && !listLoading ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有历史记录" /> : null}</div></Spin>
    </Drawer>
  </div>;
}
