import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Alert, Button, Card, Drawer, Progress, Select, Space, Table, Tag, Tooltip, message } from "antd";
import { PlayCircleOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import {
  fetchApiCaseRun,
  fetchLatestAllApiCasesJob,
  startAllApiCases,
  type AllApiCasesJob,
  type ApiCaseRunDetail,
} from "../api";

interface CaseResult {
  case_id: number;
  name: string;
  interface_name: string;
  status_code: number | null;
  elapsed: number | null;
  passed: boolean;
  error: string | null;
  checks?: Array<{ path: string; pass: boolean; detail: string }>;
}

const labels = { queued: "排队中", running: "执行中", completed: "已完成", failed: "执行异常" };
const columns: ColumnsType<CaseResult> = [
  { title: "接口名称", dataIndex: "interface_name", width: 220, ellipsis: true },
  { title: "用例名称", dataIndex: "name", width: 280, ellipsis: true },
  { title: "状态码", dataIndex: "status_code", width: 90, render: (v) => v ?? "—" },
  { title: "耗时", dataIndex: "elapsed", width: 110, render: (v) => v == null ? "—" : `${v} ms` },
  {
    title: "后置操作结果", dataIndex: "passed", width: 120,
    render: (passed: boolean) => <Tag color={passed ? "success" : "error"}>{passed ? "通过" : "失败"}</Tag>,
  },
  {
    title: "失败原因", key: "reason", width: 300,
    render: (_, row) => {
      const reason = row.error || row.checks?.filter((check) => !check.pass).map((check) => `${check.path}：${check.detail}`).join("；");
      return row.passed ? "—" : <Tooltip title={reason || "状态码不符合预期"}>{reason || "状态码不符合预期"}</Tooltip>;
    },
  },
];

/** 独立于列表筛选/分页，刷新页面后从服务端恢复同一轮全量执行。 */
export default function AllApiCasesRun({ renderToolbar }: { renderToolbar?: (runButton: ReactNode) => ReactNode }) {
  const [job, setJob] = useState<AllApiCasesJob | null>(null);
  const [busy, setBusy] = useState(false);
  const [starting, setStarting] = useState(false);
  const [statusError, setStatusError] = useState("");
  const [detail, setDetail] = useState<ApiCaseRunDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailOpen, setDetailOpen] = useState(false);
  const [resultFilter, setResultFilter] = useState("all");
  const submitting = useRef(false);
  const mounted = useRef(true);
  const statusRequest = useRef(0);
  const running = job?.status === "queued" || job?.status === "running";

  const loadStatus = useCallback(async () => {
    const requestId = ++statusRequest.current;
    try {
      const state = await fetchLatestAllApiCasesJob();
      if (mounted.current && !submitting.current && requestId === statusRequest.current) {
        setJob(state.job);
        setBusy(state.busy);
        setStatusError("");
      }
    } catch (error) {
      if (mounted.current && requestId === statusRequest.current) setStatusError(error instanceof Error ? error.message : "加载执行状态失败");
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    let cancelled = false;
    let timer: number | undefined;
    const poll = async () => {
      await loadStatus();
      if (!cancelled) timer = window.setTimeout(() => void poll(), 3000);
    };
    void poll();
    return () => { cancelled = true; mounted.current = false; window.clearTimeout(timer); };
  }, [loadStatus]);

  const onRun = async () => {
    if (submitting.current) return;
    submitting.current = true;
    statusRequest.current += 1;
    setStarting(true);
    try {
      const state = await startAllApiCases();
      setJob(state);
      setBusy(true);
      setStatusError("");
      message.success("已提交全部用例，执行进度将自动更新");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "启动全部用例失败");
    } finally {
      submitting.current = false;
      setStarting(false);
      void loadStatus();
    }
  };

  const openDetail = async () => {
    if (!job?.run_id) return;
    setDetail(null);
    setResultFilter("all");
    setDetailOpen(true);
    setDetailLoading(true);
    try {
      setDetail(await fetchApiCaseRun(job.run_id));
    } catch (error) {
      message.error(error instanceof Error ? error.message : "加载执行结果失败");
    } finally {
      setDetailLoading(false);
    }
  };

  const rows = (detail?.detail ?? []) as unknown as CaseResult[];
  const filtered = rows.filter((row) => resultFilter === "all" || row.passed === (resultFilter === "passed"));
  const runButton = <Button type="primary" icon={<PlayCircleOutlined />} loading={starting || running} disabled={busy || running || !!statusError} onClick={() => void onRun()}>
    {running ? "全部用例执行中" : "运行全部用例"}
  </Button>;
  return (
    <>
      {(job || busy || statusError || !renderToolbar) && <Card size="small" style={{ marginBottom: 20 }}>
        {(job?.run_id || !renderToolbar) && <div style={{ display: "flex", justifyContent: "flex-end", alignItems: "center", gap: 16, flexWrap: "wrap" }}>
          <Space wrap>
            {job?.run_id ? <Button onClick={() => void openDetail()}>查看本轮结果</Button> : null}
            {!renderToolbar && runButton}
          </Space>
        </div>}
        {job ? (
          <div style={{ marginTop: job.run_id || !renderToolbar ? 16 : 0 }} aria-live="polite">
            <Space wrap>
              <Tag color={job.status === "failed" ? "error" : running ? "processing" : "success"}>{labels[job.status]}</Tag>
              <span>已执行 {job.completed} / {job.total} 条</span>
              <span style={{ color: "var(--app-success)" }}>通过 {job.passed}</span>
              <span style={{ color: "var(--app-danger)" }}>失败 {job.failed}</span>
              {job.interface_name && running ? <span style={{ color: "var(--app-muted)" }}>当前接口：{job.interface_name}</span> : null}
            </Space>
            <Progress percent={job.total ? Math.round(job.completed / job.total * 100) : job.status === "completed" ? 100 : 0} status={job.status === "failed" ? "exception" : running ? "active" : "normal"} />
            {job.status === "completed" && job.total === 0 ? <Alert type="info" showIcon message="暂无可运行的测试用例，请先创建或生成用例。" /> : null}
            {job.error ? <Alert type="error" showIcon message={job.error} /> : null}
          </div>
        ) : null}
        {busy && !running ? <Alert style={{ marginTop: 12 }} type="info" showIcon message="其他接口用例任务正在运行，完成后可再次提交。" /> : null}
        {statusError ? <Alert style={{ marginTop: 12 }} type="warning" showIcon message={`无法确认任务状态：${statusError}，正在自动重试。`} /> : null}
      </Card>}
      {renderToolbar?.(runButton)}
      <Drawer title="全部接口用例运行结果" open={detailOpen} onClose={() => setDetailOpen(false)} width={1180} destroyOnClose>
        <Space wrap style={{ marginBottom: 16 }}>
          <span>共 {detail?.total ?? 0} 条，通过 {detail?.passed ?? 0}，失败 {detail?.failed ?? 0}</span>
          <Select value={resultFilter} onChange={setResultFilter} style={{ width: 140 }} options={[{ value: "all", label: "全部结果" }, { value: "passed", label: "仅通过" }, { value: "failed", label: "仅失败" }]} />
        </Space>
        <Table rowKey="case_id" loading={detailLoading} columns={columns} dataSource={filtered} scroll={{ x: 1100 }} pagination={{ pageSize: 20, showSizeChanger: false, showTotal: (count) => `共 ${count} 条` }} />
      </Drawer>
    </>
  );
}
