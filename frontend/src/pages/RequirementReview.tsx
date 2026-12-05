import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Empty, Input, Pagination, Popconfirm, Space, Spin, Tag, Upload, message } from "antd";
import { AuditOutlined, CheckCircleOutlined, DeleteOutlined, DownloadOutlined, ExclamationCircleOutlined, PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import type { UploadFile } from "antd/es/upload/interface";
import { cancelRequirementReview, createRequirementReview, deleteRequirementReview, fetchRequirementCapabilities, fetchRequirementReview, fetchRequirementReviews, retryRequirementReview } from "../api";
import { useAuth } from "../auth";
import type { RequirementCapabilities, RequirementReview, RequirementReviewStatus, RequirementReviewSummary } from "../types";
import "./RequirementReview.css";
import "./BusinessTesting.css";
import { BusinessUploadContent } from "../BusinessUploadContent";
import { BUSINESS_HISTORY_PAGE_SIZE } from "../businessHistory";

const STATUS: Record<RequirementReviewStatus, { label: string; color: string }> = {
  queued: { label: "排队中", color: "default" }, running: { label: "评审中", color: "processing" },
  completed: { label: "已完成", color: "success" }, failed: { label: "失败", color: "error" }, cancelled: { label: "已停止", color: "warning" },
};
const SEVERITY = { high: { label: "高优先级", color: "error" }, medium: { label: "中优先级", color: "warning" }, low: { label: "低优先级", color: "blue" } };
const active = (item: RequirementReviewSummary | null) => !!item && ["queued", "running"].includes(item.status);
const date = (value: string) => value.replace("T", " ").split(".")[0];
const escape = (value: string) => value.replace(/[<>]/g, (character) => character === "<" ? "&lt;" : "&gt;");

function exportReview(review: RequirementReview) {
  const report = review.result;
  const lines = [`# 需求评审：${escape(review.title)}`, `评审时间：${date(review.created_at)}　模型：${escape(review.model_name)}`, "", "## 需求描述", escape(review.description)];
  for (const [index, issue] of (report.issues || []).entries()) {
    lines.push("", `## ${index + 1}. ${escape(issue.title)}`, `${SEVERITY[issue.severity].label} · ${issue.category}`, "", `**问题：** ${escape(issue.problem)}`, "", `**影响：** ${escape(issue.impact)}`, "", `**修改建议：** ${escape(issue.suggestion)}`);
    for (const evidence of issue.evidence) lines.push("", `原文：${escape(evidence.filename)} · ${escape(evidence.location)}`, ...escape(evidence.quote).split("\n").map((text) => `> ${text}`));
    if (issue.acceptance_examples.length) lines.push("", "验收示例：", ...issue.acceptance_examples.map((value) => `- ${escape(value)}`));
  }
  lines.push("", "AI 评审结果需结合实际业务确认；未发现问题不代表需求不存在漏洞。");
  const url = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" }));
  const link = document.createElement("a"); link.href = url; link.download = `需求评审-${review.id}.md`; link.click(); URL.revokeObjectURL(url);
}

export default function RequirementReviewPage() {
  const { user } = useAuth();
  const [capabilities, setCapabilities] = useState<RequirementCapabilities>();
  const [description, setDescription] = useState("");
  const [reviewTitle, setReviewTitle] = useState("");
  const [files, setFiles] = useState<UploadFile[]>([]);
  const [items, setItems] = useState<RequirementReviewSummary[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [loadingList, setLoadingList] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [configurationError, setConfigurationError] = useState("");
  const [selectedId, setSelectedId] = useState<number>();
  const [selected, setSelected] = useState<RequirementReview | null>(null);
  const [detailError, setDetailError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [mutating, setMutating] = useState(false);
  const [deletingId, setDeletingId] = useState<number>();
  const deleting = useRef(false), viewState = useRef({ selectedId, page, items });
  viewState.current = { selectedId, page, items };
  const listSequence = useRef(0);

  const loadConfiguration = useCallback(async () => {
    try { setCapabilities(await fetchRequirementCapabilities()); setConfigurationError(""); }
    catch (failure) { setConfigurationError((failure as Error).message); }
  }, []);
  const loadList = useCallback(async (targetPage = page) => {
    const sequence = ++listSequence.current; setLoadingList(true);
    try { const result = await fetchRequirementReviews(targetPage); if (sequence === listSequence.current) { setItems(result.items); setTotal(result.total); setLoadError(""); } }
    catch (failure) { if (sequence === listSequence.current) setLoadError((failure as Error).message); }
    finally { if (sequence === listSequence.current) setLoadingList(false); }
  }, [page]);
  useEffect(() => { void loadConfiguration(); }, [loadConfiguration]);
  useEffect(() => { void loadList(); return () => { listSequence.current++; }; }, [loadList]);
  const backgroundReviewId = items.find((item) => active(item) && item.id !== selectedId)?.id;
  useEffect(() => {
    if (backgroundReviewId == null) return;
    const timer = window.setInterval(() => void loadList(), 5000);
    return () => window.clearInterval(timer);
  }, [backgroundReviewId, loadList]);
  useEffect(() => {
    if (selectedId == null) return;
    let alive = true; let timer: number | undefined;
    setSelected(null); setDetailError("");
    const poll = async () => {
      try {
        const result = await fetchRequirementReview(selectedId);
        if (!alive) return;
        setSelected(result); setDetailError("");
        setItems((previous) => previous.map((item) => item.id === result.id ? result : item));
        if (active(result)) timer = window.setTimeout(() => void poll(), 1800);
      } catch (failure) { if (alive) { setDetailError((failure as Error).message); timer = window.setTimeout(() => void poll(), 5000); } }
    };
    void poll();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [selectedId]);
  const activeItem = items.find((item) => active(item)) || (active(selected) ? selected : null);
  const report = selected?.result;

  const submit = async () => {
    if (!reviewTitle.trim() || !description.trim() || !files.length) { message.warning("请填写需求名称、简短需求描述并上传需求文档"); return; }
    if (reviewTitle.trim().length > 20) { message.warning("需求名称不能超过 20 个字"); return; }
    if (description.trim().length > 200) { message.warning("简短需求描述不能超过 200 个字"); return; }
    setSubmitting(true);
    try {
      const originalFiles = files.map((file) => (file.originFileObj || file) as File);
      const review = await createRequirementReview(description.trim(), originalFiles, reviewTitle.trim());
      setSelectedId(review.id); setPage(1); await loadList(1); message.success("已提交 AI 评审");
    } catch (failure) { message.error((failure as Error).message); }
    finally { setSubmitting(false); }
  };
  const cancel = async (id: number) => {
    setMutating(true);
    try { const review = await cancelRequirementReview(id); setSelectedId(id); setSelected(review); await loadList(); }
    catch (failure) { message.error((failure as Error).message); }
    finally { setMutating(false); }
  };
  const retry = async () => {
    if (!selected) return;
    setMutating(true);
    try { const review = await retryRequirementReview(selected.id); setSelectedId(review.id); setPage(1); await loadList(1); }
    catch (failure) { message.error((failure as Error).message); }
    finally { setMutating(false); }
  };
  const remove = async (id: number) => {
    if (deleting.current) return;
    deleting.current = true; setDeletingId(id);
    try {
      await deleteRequirementReview(id);
      ++listSequence.current;
      const current = viewState.current;
      if (current.selectedId === id) { setSelectedId(undefined); setSelected(null); }
      setItems(previous => previous.filter(item => item.id !== id)); setTotal(previous => Math.max(0, previous - 1));
      if (current.items.length === 1 && current.items[0].id === id && current.page > 1) setPage(current.page - 1);
      else await loadList(current.page);
      message.success("评审及关联资料已永久删除");
    }
    catch (failure) { message.error((failure as Error).message); }
    finally { deleting.current = false; setDeletingId(undefined); }
  };


  return <div className="requirement-review-page business-testing-page">
    <div className="business-heading"><p>上传需求文档，结合简短描述，让 AI 查找缺漏、歧义与风险</p><Button type="primary" icon={<PlusOutlined />} onClick={() => { setReviewTitle(""); setDescription(""); setFiles([]); setSelectedId(undefined); setSelected(null); }}>新建评审</Button></div>
    <div className="business-layout">
      <aside className="requirement-review-sidebar">
        {selectedId === undefined ? <section className="requirement-card requirement-submit-card page-card business-form">
          <label htmlFor="requirement-title">需求名称 <span>*</span></label>
          <Input id="requirement-title" aria-label="需求名称" placeholder="请输入需求名称" value={reviewTitle} onChange={event => setReviewTitle(event.target.value)} maxLength={20} disabled={submitting} />
          <label htmlFor="requirement-description">简短需求描述 <span>*</span></label>
          <Input.TextArea id="requirement-description" aria-label="简短需求描述" placeholder="请描述要实现的功能、目标或希望重点检查的问题" value={description} onChange={(event) => setDescription(event.target.value)} maxLength={200} showCount rows={4} disabled={submitting} />
          <label>需求文档 <span>*</span></label>
          <Upload.Dragger className="requirement-uploader" maxCount={1} showUploadList={false} accept=".pdf,.docx,.xlsx,.xls,.md,.txt,.csv" fileList={files} disabled={submitting}
            beforeUpload={(file) => {
              const extension = "." + file.name.split(".").pop()?.toLowerCase();
              if (!(capabilities?.extensions || [".pdf", ".docx", ".xlsx", ".xls", ".md", ".txt", ".csv"]).includes(extension)) { message.error("不支持该文件格式"); return Upload.LIST_IGNORE; }
              if (file.size > 10 * 1024 * 1024) { message.error("单个文件不能超过 10 MB"); return Upload.LIST_IGNORE; }
              return false;
            }} onChange={({ fileList }) => { if (fileList.reduce((sum, file) => sum + (file.size || 0), 0) > 30 * 1024 * 1024) { message.error("文件合计不能超过 30 MB"); return; } setFiles(fileList); }}>
            <BusinessUploadContent files={files} text="点击或拖拽文件到这里" hint="PDF、DOCX、Excel、Markdown、TXT、CSV" disabled={submitting} onRemove={uid => setFiles(previous => previous.filter(file => file.uid !== uid))} />
          </Upload.Dragger>
          <p className="requirement-upload-hint">仅限一个文件，不超过 10 MB、6 万字。文档中的流程图、原型图和截图会由多模态模型一起识别。</p>
          {configurationError ? <Alert type="error" message={configurationError} action={<Button size="small" onClick={() => void loadConfiguration()}>重试</Button>} /> : capabilities && !capabilities.model_ready ? <Alert type="warning" showIcon message={capabilities.error || "请先配置 AI 模型"} action={user?.role === "admin" ? <Button type="link" href="/settings">前往设置</Button> : undefined} /> : null}
          <Button type="primary" size="large" icon={<AuditOutlined />} loading={submitting} disabled={!capabilities?.model_ready || !reviewTitle.trim() || !description.trim() || !files.length} onClick={() => void submit()}>开始 AI 评审</Button>
          {activeItem ? <Button block size="small" type="link" onClick={() => setSelectedId(activeItem.id)}>查看进行中的评审</Button> : null}
        </section> : null}
        <section className="requirement-card requirement-history business-history page-card"><div className="business-section-heading"><strong>历史记录</strong><Button size="small" type="text" aria-label="刷新历史记录" icon={<ReloadOutlined />} onClick={() => void loadList()} /></div>
          {loadError ? <Alert type="error" message={loadError} /> : null}
          <div className="business-history-list"><Spin spinning={loadingList}><div>{items.map((item) => <div className="business-history-row" key={item.id} data-review-id={item.id}>
            <button type="button" aria-pressed={selectedId === item.id} className={`business-history-item${selectedId === item.id ? " selected" : ""}`} onClick={() => setSelectedId(item.id)}><div><strong title={item.title}>{item.title}</strong><Tag color={STATUS[item.status].color}>{STATUS[item.status].label}</Tag></div><span>{date(item.created_at)}{item.status === "completed" ? ` · ${item.issue_count} 个问题` : ""}</span></button>
            <Popconfirm title="永久删除该评审及关联资料？" okText="永久删除" cancelText="取消" onConfirm={() => remove(item.id)} disabled={active(item) || deletingId !== undefined || mutating}>
              <Button className="business-history-delete" size="small" type="text" danger aria-label={`删除历史记录：${item.title}`} title={active(item) ? "请先停止评审再删除" : "永久删除"} disabled={active(item) || deletingId !== undefined || mutating} loading={deletingId === item.id} icon={<DeleteOutlined />} />
            </Popconfirm>
          </div>)}{!items.length && !loadingList ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无历史记录" /> : null}</div></Spin></div>
          {total > BUSINESS_HISTORY_PAGE_SIZE ? <Pagination size="small" simple current={page} pageSize={BUSINESS_HISTORY_PAGE_SIZE} total={total} onChange={setPage} /> : null}
        </section>
      </aside>
      {selectedId !== undefined ? <main className="requirement-review-result">
        {detailError ? <Alert type="error" message={detailError} /> : null}
        {!selected ? selectedId != null ? <div className="requirement-empty"><Spin /></div> : <div className="requirement-card requirement-empty"><AuditOutlined /><h3>让需求问题在开发前暴露</h3><p>上传文件并填写描述后，评审会覆盖需求完整性、规则一致性、边界条件、异常流程、权限安全和验收标准。</p><div className="requirement-empty-tags">{["原文依据", "影响分析", "修改建议", "验收示例"].map((label) => <Tag key={label}>{label}</Tag>)}</div></div> : <>
          <section className="requirement-card requirement-result-heading"><div className="requirement-result-title"><div><Tag color={STATUS[selected.status].color}>{STATUS[selected.status].label}</Tag><h3>{selected.title}</h3></div><Space wrap>{!active(selected) ? <Button size="small" icon={<ReloadOutlined />} disabled={mutating || !capabilities?.model_ready} onClick={() => void retry()}>重新评审</Button> : <Button size="small" danger loading={mutating} disabled={selected.cancel_requested} onClick={() => void cancel(selected.id)}>{selected.cancel_requested ? "正在停止" : "停止评审"}</Button>}{selected.status === "completed" ? <Button size="small" icon={<DownloadOutlined />} onClick={() => exportReview(selected)}>导出详情报告</Button> : null}</Space></div>
            {selected.description ? <p>{selected.description}</p> : null}<small>{date(selected.created_at)}{selected.model_name ? ` · ${selected.model_name}` : ""} · {selected.files.length} 个文件 · {selected.files.reduce((sum, file) => sum + file.characters, 0).toLocaleString()} 字</small>
            {selected.files.flatMap((file) => file.warnings.map((warning) => `${file.name}：${warning}`)).map((warning, index) => <Alert type="warning" message={warning} key={index} />)}
          </section>
          <section className={`requirement-card requirement-processing requirement-processing-${selected.status}`}>
            {active(selected) ? <Spin size="large" /> : selected.status === "completed" ? <CheckCircleOutlined className="requirement-progress-icon" /> : <ExclamationCircleOutlined className="requirement-progress-icon" />}
            <h3>{selected.status === "queued" ? "资料已解析，等待 AI 评审" : selected.status === "running" ? "AI 正在检查需求资料" : selected.status === "completed" ? "AI 评审已完成" : selected.status === "failed" ? "AI 评审未完成" : "AI 评审已停止"}</h3>
            <p>{active(selected) ? selected.cancel_requested ? "已请求停止，当前模型请求结束后停止评审。" : "正在检查需求缺漏、规则歧义、异常流程及验收标准，请稍候。" : selected.status === "completed" ? "可导出详情报告查看问题、影响与修改建议。" : selected.error || "评审已停止，可重新评审。"}</p>
          </section>
          {selected.status === "completed" ? <>
            <section className="requirement-card requirement-summary"><div className="requirement-counts"><div><strong>{report?.issues?.length || 0}</strong><span>待完善问题</span></div>{(["high", "medium", "low"] as const).map((level) => <div className={`count-${level}`} key={level}><strong>{report?.counts?.[level] || 0}</strong><span>{SEVERITY[level].label}</span></div>)}</div></section>
          </> : null}
        </>}
      </main> : null}
    </div>
  </div>;
}
