import { useCallback, useEffect, useState } from "react";
import { Alert, Button, Card, Col, Descriptions, Drawer, Empty, Form, Input, Popconfirm, Row, Select, Space, Statistic, Steps, Table, Tag, Typography, message } from "antd";
import { DeleteOutlined, DownloadOutlined, GlobalOutlined, KeyOutlined, RedoOutlined, SafetyCertificateOutlined, SearchOutlined } from "@ant-design/icons";
import { cancelSecurityRun, createSecurityRun, deleteSecurityRun, rescanSecurityRun, securityRun, securityRuns, verifySecurityAuth, type SecurityFinding, type SecurityRun, type SecurityStatus, type Severity } from "../securityTestingApi";
import "./SecurityTest.css";

const STATUS: Record<SecurityStatus, { label: string; color: string }> = {
  queued: { label: "等待启动", color: "default" }, login: { label: "旧任务待重建", color: "gold" },
  scanning: { label: "扫描中", color: "processing" }, completed: { label: "已完成", color: "success" },
  failed: { label: "失败", color: "error" }, cancelled: { label: "已取消", color: "default" },
};
const LEVEL: Record<Severity, { label: string; color: string }> = {
  high: { label: "高风险", color: "red" }, medium: { label: "中风险", color: "orange" },
  low: { label: "低风险", color: "blue" }, info: { label: "提示", color: "default" },
};
const active = (item: SecurityRun) => ["queued", "login", "scanning"].includes(item.status);
const time = (value: string | null) => value?.replace("T", " ").split(".")[0] || "—";
interface AuthFields {
  url: string; auth_header_key?: string; auth_header_value?: string;
}

export default function SecurityTestPage() {
  const [form] = Form.useForm<AuthFields>();
  const [items, setItems] = useState<SecurityRun[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [report, setReport] = useState<SecurityRun | null>(null);
  const [severity, setSeverity] = useState<Severity | "all">("all");
  const watching = items.some(active) || !!(report && active(report));
  const hasActive = items.some(active);
  const reportId = report && active(report) ? report.id : undefined;
  const load = useCallback(async () => {
    try { const result = await securityRuns(page); setItems(result.items); setTotal(result.total); setError(""); }
    catch (reason) { setError((reason as Error).message); }
  }, [page]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (!watching) return;
    let disposed = false;
    let timer: number;
    const poll = async () => {
      await load();
      try { if (reportId) { const value = await securityRun(reportId); if (!disposed) setReport(value); } }
      catch (reason) { if (!disposed) setError((reason as Error).message); }
      if (!disposed) timer = window.setTimeout(() => void poll(), 2000);
    };
    timer = window.setTimeout(() => void poll(), 2000);
    return () => { disposed = true; window.clearTimeout(timer); };
  }, [watching, reportId, load]);
  // 第一步先校验鉴权是否有效，失效即时提示，不创建扫描记录。
  const start = async (input: { url: string; auth_header_key?: string; auth_header_value?: string }, clearFields: boolean) => {
    setBusy(true);
    try {
      await verifySecurityAuth(input);
      const run = await createSecurityRun(input);
      // 凭据由后端加密保存，前端不保留、不回填历史鉴权。
      if (clearFields) form.setFieldsValue({ auth_header_key: "", auth_header_value: "" });
      setPage(1); setSeverity("all"); setReport(run); await load();
      message.success("鉴权校验通过，已发起全站扫描");
    } catch (reason) { message.error((reason as Error).message); }
    finally { setBusy(false); }
  };
  const submit = async (values: AuthFields) => {
    await start({ url: values.url.trim(), auth_header_key: values.auth_header_key?.trim() || "", auth_header_value: values.auth_header_value?.trim() || "" }, true);
  };
  const rescan = async (run: SecurityRun) => {
    if (active(run) || hasActive) return;
    setBusy(true);
    try {
      // 复用历史记录中加密保存的鉴权；后端会先校验有效性，失效则拒绝扫描。
      const next = await rescanSecurityRun(run.id);
      setPage(1); setSeverity("all"); setReport(next); await load();
      message.success("鉴权校验通过，已按原鉴权重新发起扫描");
    } catch (reason) {
      message.error((reason as Error).message);
      // 鉴权失效或未保存：回填网址并引导用户重新填写后开始扫描。
      form.setFieldsValue({ url: run.target_url, auth_header_key: "", auth_header_value: "" });
      document.querySelector(".security-intro")?.scrollIntoView({ behavior: "smooth", block: "start" });
    } finally { setBusy(false); }
  };
  const cancel = async (run: SecurityRun) => {
    setBusy(true);
    try { const value = await cancelSecurityRun(run.id); if (report?.id === run.id) setReport(value); await load(); }
    catch (reason) { message.error((reason as Error).message); }
    finally { setBusy(false); }
  };
  const remove = async (run: SecurityRun) => {
    setBusy(true);
    try {
      await deleteSecurityRun(run.id);
      if (report?.id === run.id) setReport(null);
      await load();
      message.success("已删除测试记录");
    } catch (reason) { message.error((reason as Error).message); }
    finally { setBusy(false); }
  };
  const exportReport = () => {
    if (!report) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json;charset=utf-8" }));
    const link = document.createElement("a"); link.href = url; link.download = `security-report-${report.id}.json`; link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const findings = report?.result.findings || [];
  return <div className="security-page">
    <Card className="security-intro">
      <div className="security-heading">
        <Typography.Text type="secondary">输入网址，由 OWASP ZAP 扫描全站；需要认证时可填写鉴权 Header。</Typography.Text>
        <Tag color="blue">OWASP ZAP 全站扫描</Tag>
      </div>
      <Steps size="small" current={hasActive ? 2 : 0} items={[
        { title: "输入网址", icon: <GlobalOutlined /> }, { title: "鉴权 Header键值对（可选）", icon: <KeyOutlined /> }, { title: "全站爬取与漏洞扫描", icon: <SafetyCertificateOutlined /> },
      ]} />
      <Form form={form} onFinish={submit} layout="vertical" className="security-auth-form" autoComplete="off">
        <Form.Item name="url" label="待测试网址" rules={[{ required: true, message: "请输入待测试网址" }, { validator: (_, value: string) => {
          try { const url = new URL(value); if (!["http:", "https:"].includes(url.protocol) || !url.hostname || url.username || url.password) throw new Error(); return Promise.resolve(); }
          catch { return Promise.reject(new Error("请输入完整的 HTTP / HTTPS 网址")); }
        } }]}><Input size="large" type="url" autoComplete="url" prefix={<GlobalOutlined />} placeholder="https://example.com" maxLength={2000} /></Form.Item>
        <Typography.Paragraph className="security-header-label">鉴权 Header键值对（可选）</Typography.Paragraph>
        <div className="security-header-fields">
          <Form.Item name="auth_header_key" dependencies={["auth_header_value"]} rules={[({ getFieldValue }) => ({ validator: (_, value?: string) => getFieldValue("auth_header_value")?.trim() && !value?.trim() ? Promise.reject(new Error("请填写鉴权 Header key")) : Promise.resolve() })]}>
            <Input size="large" aria-label="鉴权 Header key" placeholder="key，例如 Authorization" maxLength={80} autoComplete="off" /></Form.Item>
          <Form.Item name="auth_header_value" dependencies={["auth_header_key"]} rules={[({ getFieldValue }) => ({ validator: (_, value?: string) => getFieldValue("auth_header_key")?.trim() && !value?.trim() ? Promise.reject(new Error("请填写鉴权 Header value")) : Promise.resolve() })]}>
            <Input.Password size="large" aria-label="鉴权 Header value" placeholder="value，例如 Bearer xxx" maxLength={32000} autoComplete="new-password" /></Form.Item>
        </div>
        <div className="security-start-row"><Typography.Text type="secondary">鉴权 Header 可留空；填写后按 key 和 value 原值发送。开始前会先校验鉴权，失效即时提示；再次扫描复用该记录保存的鉴权。</Typography.Text>
          <Button size="large" type="primary" htmlType="submit" icon={<SafetyCertificateOutlined />} loading={busy} disabled={hasActive}>开始全站扫描</Button>
        </div>
      </Form>
    </Card>
    {error && <Alert type="error" showIcon message={error} action={<Button onClick={() => void load()}>重试</Button>} />}
    <Card title="测试记录" extra={<Button icon={<SearchOutlined />} onClick={() => void load()}>刷新</Button>}>
      <Table<SecurityRun> rowKey="id" dataSource={items} scroll={{ x: 850 }} locale={{ emptyText: <Empty description="暂无安全测试，填写网址与认证信息即可开始" /> }}
        pagination={{ current: page, pageSize: 20, total, onChange: setPage, showSizeChanger: false }} columns={[
          { title: "目标站点", dataIndex: "target_url", ellipsis: true, render: value => <Typography.Text title={value}>{value}</Typography.Text> },
          { title: "状态", width: 120, render: (_, run) => <Tag color={STATUS[run.status].color}>{STATUS[run.status].label}</Tag> },
          { title: "风险项", width: 160, render: (_, run) => Object.entries(LEVEL).map(([level, meta]) => run.result.counts?.[level as Severity] ? <Tag key={level} color={meta.color}>{meta.label} {run.result.counts[level as Severity]}</Tag> : null) },
          { title: "创建时间", width: 180, render: (_, run) => time(run.created_at) },
          { title: "操作", width: 290, fixed: "right", render: (_, run) => <Space>
            <Button type="link" onClick={async () => { try { setSeverity("all"); setReport(await securityRun(run.id)); } catch (reason) { message.error((reason as Error).message); } }}>查看报告</Button>
            {!active(run) && <Button type="link" icon={<RedoOutlined />} disabled={busy || hasActive} onClick={() => void rescan(run)}>再次扫描</Button>}
            {active(run) && <Button type="link" danger disabled={busy} onClick={() => void cancel(run)}>取消</Button>}
            <Popconfirm
              title="删除测试记录"
              description={active(run) ? "该测试正在扫描，删除会同时停止任务。确定继续？" : "删除后不可恢复，确定继续？"}
              okText="删除" cancelText="取消" okButtonProps={{ danger: true, loading: busy }}
              onConfirm={() => void remove(run)}
            >
              <Button type="link" danger icon={<DeleteOutlined />} disabled={busy}>删除</Button>
            </Popconfirm>
          </Space> },
        ]} />
    </Card>
    <Drawer open={!!report} width="min(1180px, 96vw)" title="安全测试报告" onClose={() => setReport(null)} extra={<Button icon={<DownloadOutlined />} disabled={!report?.result.findings} onClick={exportReport}>导出报告</Button>}>
      {report && <Space direction="vertical" size="large" style={{ width: "100%" }}>
        <Descriptions bordered column={2} size="small" items={[
          { key: "url", label: "目标网址", children: report.target_url, span: 2 },
          { key: "status", label: "状态", children: <Tag color={STATUS[report.status].color}>{STATUS[report.status].label}</Tag> },
          { key: "time", label: "创建时间", children: time(report.created_at) },
          { key: "progress", label: "执行进度", children: report.progress, span: 2 },
          { key: "auth", label: "认证方式", children: report.result.auth_method || "—", span: 2 },
          { key: "engine", label: "扫描引擎", children: `${report.result.engine || "OWASP ZAP"} ${report.result.engine_version || ""}` },
          { key: "scope", label: "全站范围", children: report.result.scope || "待初始化" },
          { key: "pages", label: "已发现 URL", children: report.result.pages?.length || 0 },
          { key: "responses", label: "请求记录数", children: report.result.response_count || 0 },
        ]} />
        {!!report.result.stages?.length && <Card size="small" title="扫描阶段"><Space direction="vertical" style={{ width: "100%" }}>{report.result.stages.map(stage => <div key={stage.key}>
          <Space><Tag color={stage.status === "completed" ? "success" : stage.status === "failed" ? "error" : stage.status === "cancelled" ? "default" : "processing"}>{stage.status === "completed" ? "完成" : stage.status === "failed" ? "失败" : stage.status === "cancelled" ? "已取消" : "执行中"}</Tag>
            <Typography.Text>{stage.label}{stage.status === "running" ? ` · ${stage.progress}%` : ""}</Typography.Text></Space>
          {stage.error && <Typography.Paragraph type="danger">{stage.error}</Typography.Paragraph>}
        </div>)}</Space></Card>}
        {report.error && <Alert showIcon type="error" message={report.error} />}
        {active(report) && <Alert showIcon type="info" message={report.status === "login" ? "旧任务需取消后重新提交" : report.progress} action={<Button danger onClick={() => void cancel(report)}>取消测试</Button>} />}
        {!!report.result.findings && <>
          <Row gutter={[12, 12]}>{Object.entries(LEVEL).map(([level, meta]) => <Col key={level} xs={12} md={6}><Card size="small"><Statistic title={meta.label} value={report.result.counts?.[level as Severity] || 0} /></Card></Col>)}</Row>
          {report.status === "completed" && !findings.length && <Alert showIcon type="success" message="本次扫描未报告风险项" description="请结合实际覆盖范围评估，未发现风险不代表网站不存在漏洞。" />}
          {report.result.warnings?.map((warning, i) => <Alert key={i} type="warning" showIcon message={warning} />)}
          <Space><Typography.Text strong>风险详情</Typography.Text><Select value={severity} onChange={setSeverity} style={{ width: 130 }} options={[{ value: "all", label: "全部风险" }, ...Object.entries(LEVEL).map(([value, meta]) => ({ value, label: meta.label }))]} /></Space>
          <Table<SecurityFinding> rowKey="id" size="small" dataSource={findings.filter(item => severity === "all" || item.severity === severity)} pagination={{ pageSize: 10 }}
            expandable={{ expandedRowRender: finding => <Descriptions column={1} size="small" items={[
              { key: "evidence", label: "发现依据", children: finding.evidence }, { key: "suggestion", label: "修复建议", children: finding.suggestion },
              { key: "description", label: "风险描述", children: finding.description || "—" },
              { key: "parameter", label: "请求 / 参数", children: `${finding.method || ""} ${finding.parameter || "—"}` },
              { key: "cwe", label: "CWE / 置信度", children: `${finding.cwe_id || "—"} / ${finding.confidence || "—"}` },
              { key: "reference", label: "参考资料", children: finding.reference || "—" },
              { key: "rule", label: "检查规则", children: finding.rule },
            ]} /> }} columns={[
              { title: "风险等级", dataIndex: "severity", width: 110, render: (level: Severity) => <Tag color={LEVEL[level].color}>{LEVEL[level].label}</Tag> },
              { title: "风险项", dataIndex: "title", width: 240 }, { title: "位置", dataIndex: "url", ellipsis: true },
            ]} />
          <Card size="small" title="检查范围与限制"><Space direction="vertical">
            <Typography.Text>{report.result.coverage?.join("；")}</Typography.Text>
            {report.result.limitations?.map((text, index) => <Typography.Text type="secondary" key={index}>{text}</Typography.Text>)}
          </Space></Card>
          <Card size="small" title="已发现页面与接口"><Table rowKey="url" size="small" dataSource={report.result.pages?.map(url => ({ url }))} pagination={{ pageSize: 20 }} columns={[{ title: "URL", dataIndex: "url", render: url => <Typography.Text className="security-page-url">{url}</Typography.Text> }]} /></Card>
        </>}
      </Space>}
    </Drawer>
  </div>;
}
