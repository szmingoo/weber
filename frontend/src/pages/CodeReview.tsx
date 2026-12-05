import { useCallback, useEffect, useState } from "react";
import { Alert, Button, Card, Descriptions, Drawer, Empty, Form, Input, Modal, Popconfirm, Radio, Space, Spin, Table, Tabs, Tag, Typography } from "antd";
import type { TableColumnsType } from "antd";
import { DownloadOutlined, LinkOutlined, PlusOutlined } from "@ant-design/icons";
import { Link } from "react-router-dom";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { createCodeReview, deleteCodeReview, fetchCodeReview, fetchCodeReviewCapabilities, fetchCodeReviews, startCodeReview, stopCodeReview } from "../api";
import { buildReportDocx } from "../reportDocx";
import { useAuth } from "../auth";
import type { CodeReviewDetail, CodeReviewFinding, CodeReviewInput, CodeReviewStatus, CodeReviewSummary } from "../types";
import "./CodeReview.css";

const STATUS: Record<CodeReviewStatus, [string, string]> = {
  draft: ["待审查", "default"], queued: ["排队中", "processing"], pulling: ["准备容器 / 拉取代码", "processing"],
  reviewing: ["审查中", "processing"], completed: ["已完成", "success"],
  stopping: ["正在停止", "processing"], stopped: ["已停止", "default"],
  partial: ["部分完成", "warning"], skipped: ["无可审查变更", "default"], failed: ["失败", "error"],
};
const SEVERITY: Record<string, [string, string, number]> = {
  critical: ["严重", "red", 0], high: ["高", "volcano", 1], medium: ["中", "gold", 2], low: ["低", "blue", 3],
};
const ACTIVE = new Set<CodeReviewStatus>(["queued", "pulling", "reviewing", "stopping"]);
const STARTABLE = new Set<CodeReviewStatus>(["draft", "partial", "failed", "completed", "stopped"]);
const REVIEW_FAILURE_LABEL: Record<string, string> = {
  budget: "累计 Token 预算耗尽", provider: "模型请求失败", timeout: "审查超时",
  compression: "上下文压缩未完成", cancelled: "审查已中断",
  max_rounds: "缺陷审查达到工具调用轮次上限", empty_rounds: "模型重复返回无效结果",
  configuration: "审查配置无效", input: "审查输入不符合要求",
};
const IMPACT_STOP_LABEL: Record<string, string> = {
  token_budget: "累计 Token 预算耗尽", compression: "上下文压缩后仍超出限制",
  max_rounds: "分析达到轮次上限", empty_rounds: "模型未继续提交分析",
};
const PAGE_SIZE = 20;
type RowAction = "start" | "stop" | "delete" | "download";

function Status({ value, error }: { value: CodeReviewStatus; error?: string | null }) {
  const [label, color] = STATUS[value];
  return <Tag color={color} title={error || undefined}>{label}</Tag>;
}

async function downloadReport(review: CodeReviewDetail) {
  const blob = await buildReportDocx(review);
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `代码审查-${review.id}.docx`;
  link.click();
  URL.revokeObjectURL(url);
}

function normalizeCodeFences(markdown: string) {
  const lines = markdown.split("\n");
  return lines.map((line, index) => {
    const match = line.match(/^(\s*)(```+)/);
    if (!match) return line;
    const indent = match[1];
    if (!indent) return line;
    const fence = match[2];
    const rest = line.slice(indent.length + fence.length);
    const isOpening = rest.trim().length > 0;
    const contentLine = lines[index + 1] ?? "";
    const contentIndent = (contentLine.match(/^\s*/) ?? [""])[0];
    const closingLine = lines.slice(index + 1).find(l => /^\s*```+\s*$/.test(l)) ?? "";
    const closingIndent = (closingLine.match(/^\s*/) ?? [""])[0];
    if (isOpening && contentIndent.length < indent.length && closingIndent.length < indent.length) {
      return `${fence}${rest}`;
    }
    if (!isOpening && indent.length > 0 && closingIndent.length === 0) return line;
    return line;
  }).join("\n");
}

function repositoryUrl(item: CodeReviewSummary) {
  const marker = item.mr_url.lastIndexOf("/-/");
  return marker > 0 ? item.mr_url.slice(0, marker) : item.mr_url || item.project;
}

function Markdown({ children }: { children: string }) {
  return <div className="code-review-markdown">
    <ReactMarkdown skipHtml remarkPlugins={[remarkGfm]} disallowedElements={["img"]}
      components={{ a: ({ children: text }) => <span>{text}</span> }}>
      {normalizeCodeFences(children)}
    </ReactMarkdown>
  </div>;
}

function Finding({ review, finding }: { review: CodeReviewDetail; finding: CodeReviewFinding }) {
  const [label, color] = SEVERITY[finding.severity] ?? ["未评级", "default"];
  const segments = finding.path.split("/");
  const validPath = finding.path && segments.every(part => part && part !== "." && part !== "..");
  const line = finding.start_line || 0;
  const location = line ? `${finding.path}:${line}${finding.end_line && finding.end_line > line ? `–${finding.end_line}` : ""}` : finding.path;
  const base = review.mr_url.slice(0, review.mr_url.lastIndexOf("/-/"));
  const file = validPath ? `${base}/-/blob/${review.head_sha}/${segments.map(encodeURIComponent).join("/")}${line ? `#L${line}` : ""}` : null;
  return <article className="code-review-finding">
    <Space wrap>
      <Tag color={color}>{label}</Tag>
      {finding.category && <Typography.Text type="secondary">{finding.category}</Typography.Text>}
      {file ? <a href={file} target="_blank" rel="noreferrer">{location}</a> : <code>{location}</code>}
    </Space>
    <Markdown>{finding.content}</Markdown>
    {finding.suggestion && <details><summary>修改建议</summary><pre>{finding.suggestion}</pre></details>}
  </article>;
}

function Report({ review }: { review: CodeReviewDetail }) {
  const { result } = review;
  const findings = [...(result.findings || [])].sort((a, b) =>
    (SEVERITY[a.severity]?.[2] ?? 4) - (SEVERITY[b.severity]?.[2] ?? 4));
  const reviewComplete = ["success", "complete", "completed"].includes(result.review_status || "");
  const impactComplete = ["success", "complete", "completed"].includes(result.impact_status || "");
  const impactIncomplete = !impactComplete || ["partial", "incomplete"].includes(result.impact_completion || "");
  const reviewFailures = (result.review_failure_reasons || []).map(value => REVIEW_FAILURE_LABEL[value]).filter(Boolean);
  const impactStop = IMPACT_STOP_LABEL[result.impact_stop_reason || ""];
  const failureDetails = [...reviewFailures, impactStop].filter(Boolean).join("，") || undefined;
  const partialReasons = [
    !reviewComplete && result.review_status && (result.review_status === "failed" ? "缺陷审查失败" : "缺陷审查未全部完成"),
    result.impact_status === "failed" ? "变更影响分析失败" :
      result.impact_status === "skipped" ? "变更影响分析已跳过" :
      result.impact_status && (impactIncomplete || !result.impact) && "变更影响报告不完整",
    result.truncated && "报告超出展示上限，已截断",
  ].filter(Boolean);
  return <>
    <Space wrap className="code-review-meta">
      <Status value={review.status} />
      <a href={review.mr_url} target="_blank" rel="noreferrer">{review.mode === "commit" ? "打开 GitLab 单提交" : "打开 GitLab MR"}</a>
      {review.branch && <Tag>{review.branch}</Tag>}
      {review.head_sha && <Typography.Text code title={`${review.base_sha || "空树"} → ${review.head_sha}`}>
        {review.base_sha.slice(0, 8) || "空树"} → {review.head_sha.slice(0, 8)}
      </Typography.Text>}
    </Space>
    {review.error && <Alert type="error" showIcon message={review.error}
      description={review.status === "failed" ? failureDetails : undefined} />}
    {review.status === "partial" && <Alert type="warning" showIcon message={
      partialReasons.join("；") || "执行器返回了部分结果"
    } description={failureDetails} />}
    <Tabs items={[
      {
        key: "findings", label: `缺陷发现（${findings.length}）`,
        children: <>
          {result.completed_files != null ? (
            <Typography.Text type="secondary">完成 {result.completed_files} 个文件，失败 {result.failed_files ?? 0} 个文件</Typography.Text>
          ) : result.reviewed_files != null && (
            <Typography.Text type="secondary">本次审查涉及 {result.reviewed_files} 个文件</Typography.Text>
          )}
          {!!result.recovered_files && <div><Typography.Text type="secondary">
            其中 {result.recovered_files} 个文件根据同一提交区间的 Git 差异补审
          </Typography.Text></div>}
          {findings.length ? findings.map((finding, index) => <Finding key={index} review={review} finding={finding} />)
            : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={reviewComplete ? "未发现问题" : review.status === "skipped" ? "无可审查变更" : "本次未取得缺陷审查结果"} />}
        </>,
      },
      {
        key: "impact", label: "变更影响",
        children: result.impact ? <>
          {result.impact_source === "diff" && <Typography.Text type="secondary">根据本次提交的完整 Git 差异生成</Typography.Text>}
          {impactIncomplete &&
            <Alert type="warning" showIcon message="影响分析未完整覆盖本次变更" />}
          <Markdown>{result.impact}</Markdown>
        </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="本次未取得变更影响报告" />,
      },
    ]} />
  </>;
}

export default function CodeReviewPage() {
  const { user } = useAuth();
  const [capability, setCapability] = useState<{ ready: boolean; error: string | null }>();
  const [items, setItems] = useState<CodeReviewSummary[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [selectedId, setSelectedId] = useState<number>();
  const [detail, setDetail] = useState<CodeReviewDetail>();
  const [loadingList, setLoadingList] = useState(true);
  const [listError, setListError] = useState("");
  const [detailError, setDetailError] = useState("");
  const [actionError, setActionError] = useState("");
  const [submissionError, setSubmissionError] = useState("");
  const [creating, setCreating] = useState(false);
  const [targetItem, setTargetItem] = useState<CodeReviewSummary>();
  const [submitting, setSubmitting] = useState(false);
  const [pending, setPending] = useState<{ id: number; action: RowAction }>();
  const [listRevision, setListRevision] = useState(0);
  const [form] = Form.useForm<CodeReviewInput>();
  const mode = Form.useWatch("mode", form);

  const enabled = user?.role === "admin" || !!user?.modules.includes("/code-reviews");
  const loadCapability = useCallback((signal?: AbortSignal) => {
    void fetchCodeReviewCapabilities(signal).then(data => {
      if (!signal?.aborted) setCapability(data);
    }).catch(error => {
      if (!signal?.aborted) setCapability({ ready: false, error: (error as Error).message });
    });
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    loadCapability(controller.signal);
    return () => controller.abort();
  }, [enabled, loadCapability]);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    let timer: number | undefined;
    setLoadingList(true);
    async function poll() {
      try {
        const data = await fetchCodeReviews(page, controller.signal);
        if (controller.signal.aborted) return;
        setItems(data.items);
        setTotal(data.total);
        setListError("");
        const lastPage = Math.max(1, Math.ceil(data.total / PAGE_SIZE));
        if (page > lastPage) {
          setPage(lastPage);
          return;
        }
        if (data.items.some(item => ACTIVE.has(item.status))) timer = window.setTimeout(poll, 4500);
      } catch (error) {
        if (!controller.signal.aborted) setListError((error as Error).message);
      } finally {
        if (!controller.signal.aborted) setLoadingList(false);
      }
    }
    void poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [enabled, page, listRevision]);

  useEffect(() => {
    if (!enabled || selectedId == null) return;
    const controller = new AbortController();
    void fetchCodeReview(selectedId, controller.signal).then(data => {
      if (!controller.signal.aborted) setDetail(data);
    }).catch(error => {
      if (!controller.signal.aborted) setDetailError((error as Error).message);
    });
    return () => controller.abort();
  }, [enabled, selectedId]);

  async function submit(values: CodeReviewInput) {
    setSubmitting(true);
    setSubmissionError("");
    try {
      await createCodeReview(values.mode === "commit"
        ? { mode: "commit", repository_url: values.repository_url.trim(), branch: values.branch.trim(), sha: values.sha.trim() }
        : { mode: "mr", mr_url: values.mr_url.trim() });
      setCreating(false);
      setPage(1);
      setListRevision(value => value + 1);
      form.resetFields();
    } catch (error) {
      setSubmissionError((error as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  async function updateRow(item: CodeReviewSummary, action: RowAction) {
    setPending({ id: item.id, action });
    setActionError("");
    try {
      if (action === "start") {
        const review = await startCodeReview(item.id);
        if (review.id === item.id) {
          setItems(previous => previous.map(row => row.id === item.id ? review : row));
        } else {
          setPage(1);
        }
      } else if (action === "stop") {
        const review = await stopCodeReview(item.id);
        setItems(previous => previous.map(row => row.id === item.id ? review : row));
      } else {
        await deleteCodeReview(item.id);
        setItems(previous => previous.filter(row => row.id !== item.id));
      }
    } catch (error) {
      setActionError((error as Error).message);
    } finally {
      setPending(undefined);
      setListRevision(value => value + 1);
    }
  }

  function openReport(id: number) {
    setDetail(undefined);
    setDetailError("");
    setSelectedId(id);
  }

  async function handleDownload(id: number) {
    setPending({ id, action: "download" });
    try {
      const data = await fetchCodeReview(id);
      await downloadReport(data);
      setActionError("");
    } catch (error) {
      setActionError((error as Error).message);
    } finally {
      setPending(undefined);
    }
  }

  if (!enabled) return <Alert type="warning" showIcon message="没有代码审查模块的访问权限" />;
  const hasActiveReview = items.some(item => ACTIVE.has(item.status));
  const columns: TableColumnsType<CodeReviewSummary> = [
    {
      title: "审查目标", dataIndex: "mr_url",
      render: (url: string, item) => <><Tag>{item.mode === "commit" ? "单提交" : "MR"}</Tag>
        <a className="code-review-link" href={url} target="_blank" rel="noreferrer" title={item.title}>
          {item.project.split("/").pop()} {item.mode === "commit" ? item.head_sha.slice(0, 8) : `!${item.mr_iid}`}
        </a>{item.branch && <Typography.Text type="secondary"> · {item.branch}</Typography.Text>}</>,
    },
    { title: "状态", dataIndex: "status", width: 155, render: (value: CodeReviewStatus, item) => <Status value={value} error={item.error} /> },
    {
      title: "创建时间", dataIndex: "created_at", width: 165,
      render: (value: string) => <span className="code-review-created-at">{value.replace("T", " ").slice(0, 16)}</span>,
    },
    {
      title: "操作", key: "actions", width: 435,
      render: (_, item) => <Space size={4}>
        <Button type="link" size="small" onClick={() => setTargetItem(item)}>查看目标</Button>
        {ACTIVE.has(item.status) ? (
          <Button type="link" size="small" danger disabled={item.status === "stopping" || !!pending}
            loading={pending?.id === item.id && pending.action === "stop"} onClick={() => void updateRow(item, "stop")}>停止审查</Button>
        ) : (
          <Button type="link" size="small" disabled={!STARTABLE.has(item.status) || hasActiveReview || !capability?.ready || !!pending}
            loading={pending?.id === item.id && pending.action === "start"} onClick={() => void updateRow(item, "start")}>
            {item.status === "partial" ? "再次审查" : "开始审查"}
          </Button>
        )}
        <Popconfirm title="删除这条审查记录？" okText="删除" cancelText="取消"
          disabled={ACTIVE.has(item.status) || !!pending} onConfirm={() => updateRow(item, "delete")}>
          <Button type="link" size="small" danger disabled={ACTIVE.has(item.status) || !!pending}
            loading={pending?.id === item.id && pending.action === "delete"}>删除</Button>
        </Popconfirm>
        <Button type="link" size="small" disabled={item.status === "draft" || item.status === "stopped" || ACTIVE.has(item.status)}
          onClick={() => openReport(item.id)}>查看报告</Button>
        <Button type="link" size="small" icon={<DownloadOutlined />}
          disabled={item.status === "draft" || item.status === "stopped" || ACTIVE.has(item.status) || !!pending}
          loading={pending?.id === item.id && pending.action === "download"} onClick={() => void handleDownload(item.id)}>
          下载报告
        </Button>
      </Space>,
    },
  ];
  return <>
    <Card title="审查列表" extra={<Space wrap>
      {user?.role === "admin" && <Link to="/project-config/gitlab">GitLab 配置</Link>}
      <Button type="primary" icon={<PlusOutlined />} onClick={() => {
        form.resetFields();
        setSubmissionError("");
        setCreating(true);
      }}>新建审查</Button>
    </Space>}>
      {capability?.error && <Alert className="code-review-notice" type="warning" showIcon message={capability.error}
        action={<Button size="small" onClick={() => loadCapability()}>重新检查</Button>} />}
      {listError && <Alert className="code-review-notice" type="error" showIcon message={listError}
        action={<Button size="small" onClick={() => setListRevision(value => value + 1)}>重试</Button>} />}
      {actionError && <Alert className="code-review-notice" type="error" showIcon message={actionError} />}
      <Table rowKey="id" dataSource={items} columns={columns} loading={loadingList} scroll={{ x: 800 }}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无审查记录" /> }}
        pagination={{ current: page, pageSize: PAGE_SIZE, total, showSizeChanger: false, onChange: setPage }} />
    </Card>
    <Modal title="新建审查" open={creating} forceRender okText="保存" cancelText="取消" confirmLoading={submitting}
      maskClosable={!submitting} onOk={() => form.submit()} onCancel={() => { if (!submitting) setCreating(false); }}>
      <Form form={form} layout="vertical" onFinish={submit} initialValues={{ mode: "mr" }}
        onValuesChange={() => setSubmissionError("")}>
        <Form.Item label="审查模式" name="mode">
          <Radio.Group disabled={submitting} options={[{ label: "合并请求（MR）", value: "mr" }, { label: "单提交", value: "commit" }]} />
        </Form.Item>
        {mode === "commit" ? <>
          <Form.Item label="GitLab 仓库链接" name="repository_url" preserve={false}
            rules={[{ required: true, whitespace: true, message: "请输入 GitLab 仓库链接" }]}>
            <Input prefix={<LinkOutlined />} disabled={submitting} maxLength={1024}
              placeholder="https://gitlab.example.com/group/project" />
          </Form.Item>
          <Form.Item label="分支名" name="branch" preserve={false}
            rules={[{ required: true, whitespace: true, message: "请输入 GitLab 分支名" }]}>
            <Input disabled={submitting} maxLength={255} placeholder="main 或 feature/login" autoComplete="off" spellCheck={false} />
          </Form.Item>
          <Form.Item label="提交 SHA" name="sha" preserve={false}
            extra="点击「开始审查」时，将校验分支和提交。"
            rules={[{ required: true, whitespace: true, message: "请输入提交 SHA" },
              { transform: value => value?.trim(), pattern: /^[0-9a-f]{7,40}$/i, message: "请输入 7 至 40 位十六进制 SHA" }]}>
            <Input disabled={submitting} placeholder="完整 SHA 或至少 7 位短 SHA" autoComplete="off" spellCheck={false} />
          </Form.Item>
        </> : <Form.Item label="GitLab MR 链接" name="mr_url" preserve={false} rules={[{ required: true, whitespace: true, message: "请输入 GitLab MR 链接" }]}>
          <Input prefix={<LinkOutlined />} disabled={submitting} maxLength={1024}
            placeholder="https://gitlab.example.com/group/project/-/merge_requests/123" />
        </Form.Item>}
      </Form>
      {submissionError && <Alert type="error" showIcon message={submissionError} />}
    </Modal>
    <Modal title="审查目标" open={targetItem != null} forceRender footer={null} width={640}
      onCancel={() => setTargetItem(undefined)}>
      {targetItem && <Descriptions column={1} bordered size="small" labelStyle={{ width: 130 }} contentStyle={{ wordBreak: "break-all" }}>
        <Descriptions.Item label="审查模式">{targetItem.mode === "commit" ? "单提交" : "合并请求（MR）"}</Descriptions.Item>
        <Descriptions.Item label="GitLab 仓库">
          <a className="code-review-link" href={repositoryUrl(targetItem)} target="_blank" rel="noreferrer">{repositoryUrl(targetItem)}</a>
        </Descriptions.Item>
        {targetItem.mode === "commit" ? <>
          <Descriptions.Item label="分支名">{targetItem.branch || "-"}</Descriptions.Item>
          <Descriptions.Item label="提交 SHA"><Typography.Text code>{targetItem.head_sha || "-"}</Typography.Text></Descriptions.Item>
        </> : <>
          <Descriptions.Item label="MR 编号">!{targetItem.mr_iid}</Descriptions.Item>
          <Descriptions.Item label="MR 链接">
            <a className="code-review-link" href={targetItem.mr_url} target="_blank" rel="noreferrer">{targetItem.mr_url}</a>
          </Descriptions.Item>
        </>}
        <Descriptions.Item label="标题">{targetItem.title || "-"}</Descriptions.Item>
      </Descriptions>}
    </Modal>
    <Drawer title={detail?.id === selectedId ? detail?.title : "审查报告"} open={selectedId != null}
      width="min(880px, 100vw)" onClose={() => setSelectedId(undefined)}>
      {detailError ? <Alert type="error" showIcon message={detailError} />
        : detail && detail.id === selectedId ? <Report review={detail} />
          : <div className="code-review-processing" role="status"><Spin />加载报告</div>}
    </Drawer>
  </>;
}
