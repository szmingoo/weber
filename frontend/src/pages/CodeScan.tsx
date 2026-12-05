import { useEffect, useState } from "react";
import { Alert, Button, Card, Descriptions, Drawer, Empty, Form, Input, Modal, Popconfirm, Space, Table, Tag, Typography } from "antd";
import type { TableColumnsType } from "antd";
import { DownloadOutlined, PlusOutlined } from "@ant-design/icons";
import { Link } from "react-router-dom";
import { scanApi } from "../api";
import { useAuth } from "../auth";
import { activeScan, scanLabels, scanStatuses, type ScanDetail, type ScanInput, type ScanKind, type ScanRow } from "../codeScan";
import { buildScanReport, scanReportTitle, type ReportText } from "../scanReport";
import "./CodeReview.css";

function ReportValue({ value }: { value: ReportText }) {
  if (typeof value === "string") return <>{value}</>;
  return <>{value.map(link => <span className="scan-report-location" key={link.text}>
    {link.href ? <a href={link.href} target="_blank" rel="noreferrer">{link.text}</a> : link.text}
  </span>)}</>;
}

function Report({ scan }: { scan: ScanDetail }) {
  return <article className="scan-report">{buildScanReport(scan).sections.map((section, index) =>
    <section key={section.title}>
      <Typography.Title level={4}>{index + 1}. {section.title}</Typography.Title>
      {section.blocks.map((block, i) => {
        if (block.kind === "heading") return <Typography.Title level={5} key={i}>{block.text}</Typography.Title>;
        if (block.kind === "paragraph") return <div className="scan-report-paragraph" key={i}>
          {block.label && <strong>{block.label}　</strong>}<ReportValue value={block.text} /></div>;
        return <table key={i}><colgroup>{block.widths.map((size, col) => <col key={col} style={{ width: size + "%" }} />)}</colgroup>
          <thead><tr>{block.headers.map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
          <tbody>{block.rows.map((row, n) => <tr key={n}>{row.map((value, col) =>
            <td key={col}><ReportValue value={value} /></td>)}</tr>)}</tbody></table>;
      })}
    </section>)}</article>;
}

export default function CodeScanPage({ kind }: { kind: ScanKind }) {
  const label = scanLabels[kind];
  const { user } = useAuth();
  const enabled = user?.role === "admin" || !!user?.modules.includes(`/code-scans/${kind}`);
  const [form] = Form.useForm<ScanInput>();
  const [items, setItems] = useState<ScanRow[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [ready, setReady] = useState(false);
  const [configError, setConfigError] = useState("");
  const [listError, setListError] = useState("");
  const [actionError, setActionError] = useState("");
  const [createError, setCreateError] = useState("");
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState("");
  const [target, setTarget] = useState<ScanRow>();
  const [report, setReport] = useState<ScanDetail>();
  const refresh = () => setRevision(n => n + 1);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    void scanApi.capabilities(kind, signal).then(data => {
      if (!signal.aborted) { setReady(data.ready); setConfigError(data.error || ""); }
    }).catch(e => { if (!signal.aborted) { setConfigError(e.message); setReady(false); } });
    return () => controller.abort();
  }, [kind, enabled, revision]);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    setLoading(true);
    async function load() {
      try {
        const data = await scanApi.list(kind, page, signal);
        if (signal.aborted) return;
        setItems(data.items); setTotal(data.total); setListError("");
        const last = Math.max(1, Math.ceil(data.total / 20));
        if (page > last) setPage(last);
        else if (data.items.some(item => activeScan(item.status))) timer = window.setTimeout(load, 4000);
      } catch (e) {
        if (!signal.aborted) setListError((e as Error).message);
      } finally {
        if (!signal.aborted) setLoading(false);
      }
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [kind, page, revision, enabled]);

  async function create(values: ScanInput) {
    setBusy("create"); setCreateError("");
    try {
      await scanApi.create(kind, { repository_url: values.repository_url.trim(), branch: values.branch.trim() });
      setCreating(false); setPage(1); refresh();
    } catch (e) { setCreateError((e as Error).message); }
    finally { setBusy(""); }
  }

  async function action(row: ScanRow, name: "start" | "remove" | "report" | "download") {
    setBusy(`${name}-${row.id}`); setActionError("");
    try {
      if (name === "start") {
        await scanApi.start(kind, row.id); setPage(1); refresh();
      } else if (name === "remove") {
        await scanApi.remove(kind, row.id); refresh();
      } else {
        const detail = await scanApi.detail(kind, row.id);
        if (name === "report") setReport(detail);
        else {
          const { buildScanDocx } = await import("../reportDocx");
          const url = URL.createObjectURL(await buildScanDocx(detail));
          const link = document.createElement("a");
          link.href = url; link.download = `${label}-${row.id}.docx`; link.click();
          window.setTimeout(() => URL.revokeObjectURL(url), 1000);
        }
      }
    } catch (e) { setActionError((e as Error).message); }
    finally { setBusy(""); }
  }
  if (!enabled) return <Alert type="warning" message={`没有${label}模块的访问权限`} showIcon />;
  const columns: TableColumnsType<ScanRow> = [
    { title: "GitLab 仓库", key: "repository", render: (_, row) =>
      <a className="code-review-link" href={row.repository_url} target="_blank" rel="noreferrer"
        title={row.repository_url}>{new URL(row.repository_url).pathname.split("/").filter(Boolean).pop()}</a> },
    { title: "分支", dataIndex: "branch", render: (branch: string) => <Typography.Text code>{branch}</Typography.Text> },
    { title: "状态", key: "status", render: (_, row) =>
      <Tag title={row.error || undefined} color={scanStatuses[row.status][1]}>{scanStatuses[row.status][0]}</Tag> },
    { title: "创建时间", dataIndex: "created_at", render: (v: string) => <span className="code-review-created-at">{v.replace("T", " ").slice(0, 16)}</span> },
    { title: "操作", key: "actions", render: (_, row) => {
      const active = activeScan(row.status);
      const hasReport = !active && row.status !== "draft";
      return <Space size={2} wrap>
        <Button type="link" size="small" onClick={() => setTarget(row)}>查看目标</Button>
        <Button type="link" size="small" disabled={!ready || active || !!busy} loading={busy === `start-${row.id}`}
          onClick={() => action(row, "start")}>开始扫描</Button>
        <Button type="link" size="small" disabled={!hasReport || !!busy} loading={busy === `report-${row.id}`}
          onClick={() => action(row, "report")}>查看报告</Button>
        <Button type="link" size="small" icon={<DownloadOutlined />} title="下载 Word 报告" disabled={!hasReport || !!busy}
          loading={busy === `download-${row.id}`} onClick={() => action(row, "download")}>下载报告</Button>
        <Popconfirm title="删除这条检查记录？" okText="删除" cancelText="取消" disabled={active || !!busy}
          onConfirm={() => action(row, "remove")}><Button type="link" size="small" danger disabled={active || !!busy}>删除</Button></Popconfirm>
      </Space>;
    } },
  ];
  return <>
    <Card title={label} extra={<Space wrap>{user?.role === "admin" && <Link to="/project-config/gitlab">GitLab 配置</Link>}
      <Button type="primary" icon={<PlusOutlined />} onClick={() => { form.resetFields(); setCreateError(""); setCreating(true); }}>新增检查</Button>
    </Space>}>
      {configError && <Alert className="code-review-notice" type="warning" message={configError} showIcon action={<Button onClick={refresh} size="small">重新检查</Button>} />}
      {listError && <Alert className="code-review-notice" type="error" message={listError} showIcon action={<Button onClick={refresh} size="small">重试</Button>} />}
      {actionError && <Alert className="code-review-notice" type="error" message={actionError} showIcon />}
      <Table rowKey="id" columns={columns} dataSource={items} loading={loading} scroll={{ x: 930 }}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无检查记录" /> }}
        pagination={{ current: page, pageSize: 20, total, showSizeChanger: false, onChange: setPage }} />
    </Card>
    <Modal title={`新增${label}`} open={creating} forceRender okText="保存" cancelText="取消" confirmLoading={busy === "create"}
      onOk={() => form.submit()} onCancel={() => { if (!busy) setCreating(false); }}>
      <Form form={form} layout="vertical" onFinish={create} disabled={busy === "create"}>
        <Form.Item label="GitLab 仓库链接" name="repository_url" rules={[{ required: true, whitespace: true, message: "请输入 GitLab 仓库链接" },
          { pattern: /^https:\/\//i, message: "请输入 HTTPS 仓库链接" }]}>
          <Input maxLength={1024} placeholder="https://gitlab.example.com/group/project" /></Form.Item>
        <Form.Item label="分支名称" name="branch" rules={[{ required: true, whitespace: true, message: "请输入分支名称" }]}>
          <Input maxLength={255} placeholder="例如 main 或 feature/login" /></Form.Item>
        {createError && <Alert type="error" message={createError} showIcon />}
      </Form>
    </Modal>
    <Modal title="查看目标" open={!!target} footer={null} onCancel={() => setTarget(undefined)}>
      {target && <Descriptions column={1} size="small" bordered>
        <Descriptions.Item label="GitLab 仓库"><a className="code-review-link" href={target.repository_url}
          target="_blank" rel="noreferrer">{target.repository_url}</a></Descriptions.Item>
        <Descriptions.Item label="分支名称">{target.branch}</Descriptions.Item>
        <Descriptions.Item label="提交 SHA">{target.head_sha
          ? <a href={`${target.repository_url}/-/commit/${target.head_sha}`} target="_blank" rel="noreferrer">{target.head_sha}</a>
          : "开始扫描时锁定"}</Descriptions.Item>
      </Descriptions>}
    </Modal>
    <Drawer title={scanReportTitle(kind)} open={!!report} width="min(880px, 100vw)" onClose={() => setReport(undefined)}>
      {report && <Report scan={report} />}
    </Drawer>
  </>;
}
