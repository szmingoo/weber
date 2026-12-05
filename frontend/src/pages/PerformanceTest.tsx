import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Button,
  Card,
  Checkbox,
  Col,
  Drawer,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Radio,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Tooltip,
  message,
} from "antd";
import {
  BugOutlined,
  DeleteOutlined,
  EditOutlined,
  FileTextOutlined,
  PlusOutlined,
  PlayCircleOutlined,
  SearchOutlined,
  StopOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import { useSearchParams } from "react-router-dom";
import {
  createApiInterface,
  deleteApiInterface,
  fetchInterfaces,
  getPerfRun,
  listPerfReports,
  startPerfRun,
  stopPerfRun,
  updateApiInterface,
  type ApiTestPair,
  type PerfReport,
  type PerfRunView,
  type PerfSseMetrics,
  type PerfStepStats,
} from "../api";
import {
  HTTP_METHOD_COLOR,
  type ApiInterface,
  type ApiKeyValue,
  type ApiRequestConfig,
  type HttpMethod,
} from "../types";
import { parseCurl, RequestTester } from "./ApiTest";

interface PerfRequestDef {
  method: string;
  url: string;
  headers: ApiTestPair[];
  params: ApiTestPair[];
  body: string | null;
}

/** 把接口保存的请求配置转换成压测请求定义（方法/地址/头/参/体） */
function configToRequest(item: ApiInterface): PerfRequestDef {
  const cfg: ApiRequestConfig = item.config ?? {};
  const toPairs = (pairs: ApiKeyValue[] | undefined): ApiTestPair[] =>
    (pairs ?? []).map((p) => ({ key: p.key, value: p.value, enabled: p.enabled !== false }));
  const getFormPairs = () => (cfg.form ?? [])
    .filter((field) => field.enabled !== false && field.key.trim())
    .flatMap((field) => {
      if (field.type === "file") throw new Error("性能压测暂不支持 file 类型请求体字段");
      const values = field.type === "array" ? (field.values?.length ? field.values : [field.value]) : [field.value];
      return values.map((value) => ({ key: field.key, value, enabled: true }));
    });

  const headers = [...toPairs(cfg.headers)];
  const hasCT = headers.some((h) => h.enabled && h.key.trim().toLowerCase() === "content-type");
  if (cfg.body_mode === "form" && !hasCT) {
    headers.push({ key: "Content-Type", value: "application/x-www-form-urlencoded", enabled: true });
  }
  if (cfg.body_mode === "json" && (cfg.body_text ?? "").trim() && !hasCT) {
    headers.push({ key: "Content-Type", value: "application/json", enabled: true });
  }
  if (cfg.body_mode === "xml" && (cfg.body_text ?? "").trim() && !hasCT) {
    headers.push({ key: "Content-Type", value: "application/xml", enabled: true });
  }

  let body: string | null = null;
  if (cfg.body_mode === "form") {
    body = getFormPairs()
      .map((field) => `${encodeURIComponent(field.key)}=${encodeURIComponent(field.value)}`)
      .join("&");
  } else if (cfg.body_mode === "multipart") {
    const boundary = `----PerfBoundary${Math.random().toString(16).slice(2)}${Date.now().toString(16)}`;
    const parts = getFormPairs()
      .map((field) => `--${boundary}\r\nContent-Disposition: form-data; name="${field.key}"\r\n\r\n${field.value}\r\n`);
    body = `${parts.join("")}--${boundary}--\r\n`;
    if (!hasCT) {
      headers.push({ key: "Content-Type", value: `multipart/form-data; boundary=${boundary}`, enabled: true });
    }
  } else if (cfg.body_mode === "json" || cfg.body_mode === "text" || cfg.body_mode === "xml") {
    body = cfg.body_text ?? "";
  }

  return {
    method: cfg.method ?? item.method,
    url: cfg.url ?? item.url,
    headers,
    params: toPairs(cfg.params),
    body,
  };
}

const fmtMs = (ms: number | null | undefined) => (ms == null ? "-" : `${ms.toFixed ? ms.toFixed(1) : ms} ms`);

function SseMetricCards({ sse }: { sse: PerfSseMetrics }) {
  const ms = (title: string, value: number | null | undefined) => (
    <Col span={6}>
      <Card size="small">
        <Statistic title={title} value={value ?? 0} suffix="ms" precision={1} valueStyle={{ whiteSpace: "nowrap" }} />
      </Card>
    </Col>
  );
  return (
    <Card size="small" title="SSE 指标">
      <Row gutter={[16, 16]}>
        {ms("TTFT 平均", sse.ttft?.avg)}
        {ms("TPOT 平均", sse.tpot?.avg)}
        <Col span={6}>
          <Card size="small">
            <Statistic title="QPS" value={sse.qps} precision={1} valueStyle={{ whiteSpace: "nowrap" }} />
          </Card>
        </Col>
        <Col span={6}>
          <Card size="small">
            <Statistic title="错误数" value={sse.error_count} valueStyle={{ whiteSpace: "nowrap" }} />
          </Card>
        </Col>
        <Col span={6}>
          <Card size="small">
            <Statistic title="错误率" value={(sse.error_rate * 100).toFixed(1)} suffix="%" precision={1} valueStyle={{ whiteSpace: "nowrap" }} />
          </Card>
        </Col>
        {ms("E2E 平均", sse.e2e?.avg)}
        {ms("E2E 最小", sse.e2e?.min)}
        {ms("E2E 最大", sse.e2e?.max)}
        {ms("E2E P95", sse.e2e?.p95)}
        {ms("E2E P99", sse.e2e?.p99)}
      </Row>
    </Card>
  );
}

const fmtNum = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(1));

/** 阶梯压力示意图：X 轴时间（分钟），Y 轴并发数（VU），按阶梯参数动态绘制 */
function PressureDiagram({ start, stepMin, increment, steps }: { start: number; stepMin: number; increment: number; steps: number }) {
  const W = 640;
  const H = 280;
  const L = 60;
  const R = 24;
  const T = 36;
  const B = 44;
  const plotW = W - L - R;
  const plotH = H - T - B;
  const totalMin = steps * stepMin || 1;
  const maxC = start + Math.max(0, steps - 1) * increment;
  const yTop = maxC * 1.25 || 1;
  const xOf = (t: number) => L + (t / totalMin) * plotW;
  const yOf = (v: number) => T + plotH - (v / yTop) * plotH;

  const pts: [number, number][] = [[0, start]];
  for (let i = 0; i < steps; i++) {
    const c = start + i * increment;
    const tEnd = (i + 1) * stepMin;
    pts.push([tEnd, c]);
    if (i < steps - 1) pts.push([tEnd, start + (i + 1) * increment]);
  }
  const poly = pts.map(([t, v]) => `${xOf(t).toFixed(1)},${yOf(v).toFixed(1)}`).join(" ");
  const area = `${xOf(0).toFixed(1)},${yOf(0).toFixed(1)} ${poly} ${xOf(totalMin).toFixed(1)},${yOf(0).toFixed(1)}`;

  const ticks: number[] = [];
  for (let i = 0; i <= steps; i++) ticks.push(i * stepMin);

  return (
    <Card size="small" title="压力示意图">
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" style={{ display: "block" }}>
        {[0.25, 0.5, 0.75, 1].map((f) => (
          <line key={f} x1={L} x2={W - R} y1={T + plotH * (1 - f)} y2={T + plotH * (1 - f)} stroke="rgba(70, 143, 177, 0.28)" />
        ))}
        <polygon points={area} fill="#20d8ff" opacity={0.1} />
        <polyline points={poly} fill="none" stroke="#20d8ff" strokeWidth={3} strokeLinejoin="round" strokeLinecap="round" />
        <line x1={L} x2={W - R} y1={T + plotH} y2={T + plotH} stroke="#315a71" />
        <text x={L - 12} y={yOf(maxC) - 12} textAnchor="end" fontSize={13} fill="#8fb5c8">
          {fmtNum(maxC)}VU
        </text>
        {Math.abs(yOf(maxC) - yOf(start)) >= 18 ? (
          <text x={L - 12} y={yOf(start) + 16} textAnchor="end" fontSize={13} fill="#8fb5c8">
            {fmtNum(start)}
          </text>
        ) : null}
        {ticks.map((t, i) => (
          <g key={i}>
            <line x1={xOf(t)} x2={xOf(t)} y1={T + plotH} y2={T + plotH + 4} stroke="#315a71" />
            <text x={xOf(t)} y={T + plotH + 20} textAnchor="middle" fontSize={12} fill="#8fb5c8">
              {i === ticks.length - 1 ? `${fmtNum(t)}mins` : fmtNum(t)}
            </text>
          </g>
        ))}
      </svg>
    </Card>
  );
}

export default function PerformanceTestPage() {
  const [searchParams] = useSearchParams();
  const isPerfPage = Boolean(searchParams.get("interfaceId"));
  const [keyword, setKeyword] = useState("");
  const [searchName, setSearchName] = useState("");
  const [urlKeyword, setUrlKeyword] = useState("");
  const [searchUrl, setSearchUrl] = useState("");
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<ApiInterface[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  const [curlOpen, setCurlOpen] = useState(false);
  const [curlText, setCurlText] = useState("");
  const [curlUseCommonToken, setCurlUseCommonToken] = useState(true);
  const [parsed, setParsed] = useState<{ method: HttpMethod; url: string; config: ApiRequestConfig; nameHint: string } | null>(null);
  const [nameValue, setNameValue] = useState("");
  const [manualCreateOpen, setManualCreateOpen] = useState(false);
  const [manualName, setManualName] = useState("");
  const [manualSaving, setManualSaving] = useState(false);

  // 压测抽屉
  const [perfOpen, setPerfOpen] = useState(false);
  const [perfTarget, setPerfTarget] = useState<ApiInterface | null>(null);
  const [mode, setMode] = useState<"fixed" | "staircase">("staircase");
  const [concurrency, setConcurrency] = useState(10);
  const [durationMin, setDurationMin] = useState(1);
  const [startConcurrency, setStartConcurrency] = useState(1);
  const [stepMin, setStepMin] = useState(1);
  const [stepIncrement, setStepIncrement] = useState(1);
  const [totalSteps, setTotalSteps] = useState(3);

  const [runId, setRunId] = useState<string | null>(null);
  const [view, setView] = useState<PerfRunView | null>(null);
  const [starting, setStarting] = useState(false);
  const pollRef = useRef<number | null>(null);

  // 报告抽屉
  const [reportOpen, setReportOpen] = useState(false);
  const [reportTarget, setReportTarget] = useState<ApiInterface | null>(null);
  const [reports, setReports] = useState<PerfReport[]>([]);
  const [reportsTotal, setReportsTotal] = useState(0);
  const [reportsNextPage, setReportsNextPage] = useState(2);
  const [reportsLoadingMore, setReportsLoadingMore] = useState(false);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  // 调试抽屉
  const [debugOpen, setDebugOpen] = useState(false);
  const [debugTarget, setDebugTarget] = useState<ApiInterface | null>(null);
  const [debugName, setDebugName] = useState("");
  const [editingDebugName, setEditingDebugName] = useState(false);
  const [debugNameSaving, setDebugNameSaving] = useState(false);

  const load = useCallback(async (nextPage: number, nextPageSize: number, name: string, url: string) => {
    setLoading(true);
    try {
      const data = await fetchInterfaces({ name, url, page: nextPage, pageSize: nextPageSize });
      setItems(data.items);
      setTotal(data.total);
      setPage(data.page);
      setPageSize(data.page_size);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "加载接口失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(1, pageSize, searchName, searchUrl);
  }, [load, pageSize, searchName, searchUrl]);

  // 轮询压测进度
  useEffect(() => {
    if (!runId) {
      setView(null);
      return;
    }
    let alive = true;
    const tick = async () => {
      try {
        const data = await getPerfRun(runId);
        if (!alive) return;
        setView(data);
        if (data.status !== "running") {
          if (pollRef.current) {
            window.clearInterval(pollRef.current);
            pollRef.current = null;
          }
        }
      } catch (error) {
        if (!alive) return;
        message.error(error instanceof Error ? error.message : "获取压测状态失败");
      }
    };
    void tick();
    pollRef.current = window.setInterval(() => void tick(), 1000);
    return () => {
      alive = false;
      if (pollRef.current) {
        window.clearInterval(pollRef.current);
        pollRef.current = null;
      }
    };
  }, [runId]);

  const openCreate = () => {
    setCurlText("");
    setCurlOpen(true);
  };

  const openManualCreate = () => {
    setManualName("");
    setManualCreateOpen(true);
  };

  const handleManualCreate = async (config: ApiRequestConfig) => {
    const name = manualName.trim();
    if (!name) {
      message.warning("请输入接口名称");
      return;
    }
    const url = (config.url ?? "").trim();
    if (!url) {
      message.warning("请输入请求地址");
      return;
    }
    if (!/^https?:\/\//i.test(url)) {
      message.warning("地址需以 http:// 或 https:// 开头");
      return;
    }
    setManualSaving(true);
    try {
      await createApiInterface({
        name,
        method: config.method ?? "GET",
        url,
        config: { ...config },
      });
      message.success("已新建接口");
      setManualCreateOpen(false);
      await load(1, pageSize, searchName, searchUrl);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "保存失败");
    } finally {
      setManualSaving(false);
    }
  };

  const handleCurlConfirm = () => {
    if (!curlText.trim()) {
      message.warning("请粘贴 cURL 命令");
      return false;
    }
    try {
      const p = parseCurl(curlText, { useCommonToken: curlUseCommonToken });
      setParsed(p);
      setNameValue(p.nameHint);
      setCurlOpen(false);
      return undefined;
    } catch (error) {
      message.error(error instanceof Error ? error.message : "cURL 解析失败");
      return false;
    }
  };

  const handleNameConfirm = async () => {
    if (!parsed) return;
    const name = nameValue.trim();
    if (!name) {
      message.warning("请输入接口名称");
      return false;
    }
    try {
      await createApiInterface({
        name,
        method: parsed.method,
        url: parsed.url,
        config: parsed.config as unknown as Record<string, unknown>,
      });
      message.success("已新建接口");
      setParsed(null);
      setNameValue("");
      await load(1, pageSize, searchName, searchUrl);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "保存失败");
      return false;
    }
    return undefined;
  };

  const onDelete = async (item: ApiInterface) => {
    try {
      await deleteApiInterface(item.id);
      message.success("已删除");
      await load(page, pageSize, searchName, searchUrl);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "删除失败");
    }
  };

  const openPerf = (item: ApiInterface) => {
    localStorage.setItem(`perf-interface:${item.id}`, JSON.stringify(item));
    window.open(`/performancetest?interfaceId=${encodeURIComponent(item.id)}`, "_blank", "noopener,noreferrer");
  };

  useEffect(() => {
    const targetId = searchParams.get("interfaceId");
    if (!targetId || perfOpen) return;
    const target = items.find((item) => String(item.id) === targetId) ?? (() => {
      try {
        const raw = localStorage.getItem(`perf-interface:${targetId}`);
        return raw ? (JSON.parse(raw) as ApiInterface) : null;
      } catch {
        return null;
      }
    })();
    if (!target) return;
    setPerfTarget(target);
    setRunId(null);
    setView(null);
    setPerfOpen(true);
  }, [items, perfOpen, searchParams]);

  const openDebug = (item: ApiInterface) => {
    setDebugTarget(item);
    setDebugName(item.name);
    setEditingDebugName(false);
    setDebugOpen(true);
  };

  const saveDebugName = async () => {
    if (!debugTarget) return;
    const name = debugName.trim();
    if (!name) {
      message.warning("接口名称不能为空");
      setDebugName(debugTarget.name);
      setEditingDebugName(false);
      return;
    }
    if (name === debugTarget.name) {
      setEditingDebugName(false);
      return;
    }
    setDebugNameSaving(true);
    try {
      const updated = await updateApiInterface(debugTarget.id, { name });
      setDebugTarget(updated);
      setDebugName(updated.name);
      setEditingDebugName(false);
      setItems((previous) => previous.map((item) => (item.id === updated.id ? updated : item)));
      message.success("接口名称已更新");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "更新接口名称失败");
      setDebugName(debugTarget.name);
      setEditingDebugName(false);
    } finally {
      setDebugNameSaving(false);
    }
  };

  const handleViewReport = async (item: ApiInterface) => {
    try {
      const data = await listPerfReports(item.id, { page: 1, pageSize: 5 });
      if (!data.items.length) {
        message.info("该接口还未压测过");
        return;
      }
      setReportTarget(item);
      setReports(data.items);
      setReportsTotal(data.total);
      setReportsNextPage(2);
      setSelectedRunId(data.items[0].run_id);
      setReportOpen(true);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "获取报告失败");
    }
  };

  const hasMoreReports = reports.length < reportsTotal;

  const loadMoreReports = useCallback(async () => {
    if (reportsLoadingMore || !hasMoreReports || !reportTarget) return;
    setReportsLoadingMore(true);
    try {
      const data = await listPerfReports(reportTarget.id, { page: reportsNextPage, pageSize: 5 });
      setReports((prev) => [...prev, ...data.items]);
      setReportsTotal(data.total);
      setReportsNextPage((p) => p + 1);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "加载更多失败");
    } finally {
      setReportsLoadingMore(false);
    }
  }, [reportsLoadingMore, hasMoreReports, reportsNextPage, reportTarget]);

  const onReportPopupScroll = (event: React.UIEvent<HTMLDivElement>) => {
    const el = event.target as HTMLDivElement;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 24) {
      void loadMoreReports();
    }
  };

  const reportDropdownRender = (menu: React.ReactNode) => (
    <>
      {menu}
      {hasMoreReports ? (
        <div
          style={{
            padding: "6px 12px",
            textAlign: "center",
            cursor: "pointer",
            color: "var(--app-primary)",
            borderTop: "1px solid var(--app-line)",
          }}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => void loadMoreReports()}
        >
          {reportsLoadingMore ? "加载中…" : "加载更多"}
        </div>
      ) : null}
    </>
  );

  const resetRunView = () => {
    if (pollRef.current) {
      window.clearInterval(pollRef.current);
      pollRef.current = null;
    }
    setRunId(null);
    setView(null);
    setStarting(false);
  };

  // 切换负载模式：清空当前页面数据，回到初始状态（仅前端）。
  const handleModeChange = (next: "fixed" | "staircase") => {
    setMode(next);
    setConcurrency(10);
    setDurationMin(1);
    setStartConcurrency(1);
    setStepMin(1);
    setStepIncrement(1);
    setTotalSteps(3);
    resetRunView();
  };

  const handleStart = async () => {
    if (!perfTarget) return;
    setStarting(true);
    try {
      const req = configToRequest(perfTarget);
      const res = await startPerfRun({
        ...req,
        interface_id: perfTarget.id,
        timeout: 30,
        verify_ssl: false,
        mode,
        concurrency,
        duration_seconds: Math.round(durationMin * 60),
        start_concurrency: startConcurrency,
        step_seconds: Math.round(stepMin * 60),
        step_increment: stepIncrement,
        total_steps: totalSteps,
      });
      setRunId(res.id);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "启动压测失败");
    } finally {
      setStarting(false);
    }
  };

  const handleStop = async () => {
    if (!runId) return;
    try {
      await stopPerfRun(runId);
      message.success("已发送停止指令");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "停止失败");
    }
  };

  const columns: ColumnsType<ApiInterface> = useMemo(
    () => [
      { title: "接口名称", dataIndex: "name", key: "name" },
      {
        title: "接口方法",
        dataIndex: "method",
        key: "method",
        width: 130,
        render: (m: HttpMethod) => <Tag color={HTTP_METHOD_COLOR[m]}>{m}</Tag>,
      },
      {
        title: "接口地址",
        dataIndex: "url",
        key: "url",
        ellipsis: true,
        render: (url: string) => {
          let display = url;
          try {
            const u = new URL(url);
            display = `${u.pathname}${u.search}` || url;
          } catch {
            /* 非标准 URL 回退原值 */
          }
          return (
            <Tooltip title={url}>
              <span style={{ fontFamily: "monospace" }}>{display}</span>
            </Tooltip>
          );
        },
      },
      {
        title: "操作",
        key: "actions",
        width: 320,
        render: (_, item) => (
          <Space size={4}>
            <Button type="link" icon={<BugOutlined />} onClick={() => openDebug(item)}>
              调试
            </Button>
            <Button type="link" icon={<ThunderboltOutlined />} onClick={() => openPerf(item)}>
              压测
            </Button>
            <Button type="link" icon={<FileTextOutlined />} onClick={() => void handleViewReport(item)}>
              查看报告
            </Button>
            <Popconfirm title="确认删除该接口？" onConfirm={() => void onDelete(item)}>
              <Button type="link" danger icon={<DeleteOutlined />}>
                删除
              </Button>
            </Popconfirm>
          </Space>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [page, pageSize, searchName],
  );

  const running = view?.status === "running";
  const percent = view ? Math.min(100, Math.round((view.elapsed_ms / Math.max(view.duration_ms, 1)) * 100)) : 0;

  const getStepColumns = (mode?: string | null): ColumnsType<PerfStepStats> => [
    { title: "阶梯", dataIndex: "step", key: "step", width: 70, render: (s: number) => (mode === "staircase" ? `第 ${s} 档` : "整体") },
    { title: "并发数", dataIndex: "concurrency", key: "concurrency", width: 90 },
    { title: "总请求数", dataIndex: "total_requests", key: "total_requests", width: 100 },
    { title: "QPS", dataIndex: "qps", key: "qps", width: 90, render: (v: number) => v.toFixed(1) },
    { title: "平均耗时", dataIndex: "avg", key: "avg", render: (v: number) => fmtMs(v) },
    { title: "P50 耗时", dataIndex: "p50", key: "p50", render: (v: number) => fmtMs(v) },
    { title: "P99 耗时", dataIndex: "p99", key: "p99", render: (v: number) => fmtMs(v) },
    { title: "最小耗时", dataIndex: "min", key: "min", render: (v: number) => fmtMs(v) },
    { title: "最大耗时", dataIndex: "max", key: "max", render: (v: number) => fmtMs(v) },
    {
      title: "成功率",
      dataIndex: "success_rate",
      key: "success_rate",
      width: 90,
      render: (v: number) => `${(v * 100).toFixed(1)}%`,
    },
    { title: "错误数", dataIndex: "error_count", key: "error_count", width: 90 },
    { title: "TTFT 平均", key: "sse-ttft", render: (_: unknown, row) => fmtMs(row.sse?.ttft?.avg) },
    { title: "TPOT 平均", key: "sse-tpot", render: (_: unknown, row) => fmtMs(row.sse?.tpot?.avg) },
    { title: "E2E 平均", key: "sse-e2e", render: (_: unknown, row) => fmtMs(row.sse?.e2e?.avg) },
  ];

  return (
    <div className="page-card">
      <div style={isPerfPage ? { display: "none" } : undefined}>
      <div className="toolbar toolbar-filters">
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索接口名"
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          onPressEnter={() => setSearchName(keyword.trim())}
          style={{ width: 260 }}
        />
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索接口地址"
          value={urlKeyword}
          onChange={(e) => setUrlKeyword(e.target.value)}
          onPressEnter={() => setSearchUrl(urlKeyword.trim())}
          style={{ width: 300 }}
        />
        <Space style={{ marginLeft: "auto" }}>
          <Button type="primary" icon={<PlusOutlined />} onClick={openManualCreate}>
            新建接口
          </Button>
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
            导入 cURL
          </Button>
        </Space>
      </div>

      <Table
        rowKey="id"
        loading={loading}
        columns={columns}
        dataSource={items}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: false,
          showTotal: (count) => `共 ${count} 条 · 每页 ${pageSize} 条`,
          onChange: (nextPage) => void load(nextPage, pageSize, searchName, searchUrl),
        }}
      />
      </div>

      <Modal
        title="导入 cURL"
        open={curlOpen}
        onCancel={() => setCurlOpen(false)}
        onOk={handleCurlConfirm}
        destroyOnClose
        okText="确定"
        cancelText="取消"
        width={640}
      >
        <div style={{ marginBottom: 8 }}>
          <span>粘贴 cURL 数据（Bash cURL）</span>
          <Tooltip title="浏览器 F12 → Network → 右键请求 → Copy → Copy as cURL（bash），粘贴到此处即可自动识别方法、地址、参数、请求头和请求体。">
            <a style={{ marginLeft: 8 }}>使用帮助</a>
          </Tooltip>
        </div>
        <Input.TextArea
          value={curlText}
          onChange={(e) => setCurlText(e.target.value)}
          placeholder={"curl --request GET \\\n  --url http://www.google.com"}
          autoSize={{ minRows: 10, maxRows: 20 }}
          className="apitest-textarea"
        />
        <Checkbox
          checked={curlUseCommonToken}
          onChange={(e) => setCurlUseCommonToken(e.target.checked)}
          style={{ marginTop: 8 }}
        >
          是否用固定token
        </Checkbox>
      </Modal>

      <Modal
        title="输入接口名称"
        open={!!parsed}
        onCancel={() => setParsed(null)}
        onOk={() => void handleNameConfirm()}
        destroyOnClose
        okText="确定"
        cancelText="取消"
      >
        <div style={{ marginBottom: 12 }}>
          <span>将导入：</span>
          {parsed ? (
            <Tooltip title={parsed.url}>
              <Tag color={HTTP_METHOD_COLOR[parsed.method]} style={{ marginLeft: 8 }}>
                {parsed.method}
              </Tag>
            </Tooltip>
          ) : null}
          {parsed ? (
            <Tooltip title={parsed.url}>
              <span style={{ fontFamily: "monospace", maxWidth: 470, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", display: "inline-block", verticalAlign: "middle" }}>
                {parsed.url}
              </span>
            </Tooltip>
          ) : null}
        </div>
        <Input value={nameValue} onChange={(e) => setNameValue(e.target.value)} placeholder="请输入接口名称" />
      </Modal>

      <Drawer title="新增接口" open={manualCreateOpen} onClose={() => setManualCreateOpen(false)} width={820} destroyOnClose>
        <div style={{ marginBottom: 16 }}>
          <Input
            value={manualName}
            onChange={(event) => setManualName(event.target.value)}
            placeholder="请输入接口名称"
            maxLength={128}
          />
        </div>
        <RequestTester
          initial={{ body_mode: "json" }}
          defaultMethod="GET"
          defaultUrl=""
          onSave={(config) => void handleManualCreate(config)}
          saveLabel="保存接口"
          saving={manualSaving}
          urlPlaceholder="请输入接口地址url"
        />
      </Drawer>

      <Drawer
        title={perfTarget ? <Space><span>压测：{perfTarget.name}</span>{isPerfPage ? <><Tag>{perfTarget.method}</Tag><span style={{ color: "var(--app-muted)", fontWeight: 400 }}>{perfTarget.url}</span></> : null}</Space> : "性能测试"}
        open={perfOpen}
        onClose={() => setPerfOpen(false)}
        closable={!isPerfPage}
        width={isPerfPage ? "100%" : 900}
        height={isPerfPage ? "calc(100vh - 150px)" : undefined}
        placement={isPerfPage ? "top" : "right"}
        getContainer={isPerfPage ? false : undefined}
        mask={!isPerfPage}
        styles={
          isPerfPage
            ? {
                wrapper: { height: "calc(100vh - 150px)", maxHeight: "none" },
                content: { height: "100%" },
                body: { overflowY: "visible", overflowX: "hidden" },
              }
            : undefined
        }
        rootStyle={
          isPerfPage
            ? { position: "relative", minHeight: "calc(100vh - 150px)", overflow: "visible" }
            : undefined
        }
        destroyOnClose
      >
        <Space direction="vertical" size={16} style={{ width: "100%" }}>
          <Card size="small" title="负载模式">
            <Radio.Group
              value={mode}
              onChange={(e) => handleModeChange(e.target.value)}
              disabled={running}
              optionType="button"
              buttonStyle="solid"
            >
              <Radio.Button value="staircase">阶梯模式</Radio.Button>
              <Radio.Button value="fixed">固定模式</Radio.Button>
            </Radio.Group>

            {mode === "staircase" ? (
              <Row gutter={16} style={{ marginTop: 16 }}>
                <Col span={6}>
                  <div>开始并发数</div>
                  <InputNumber min={1} max={500} value={startConcurrency} onChange={(v) => setStartConcurrency(v ?? 1)} disabled={running} style={{ width: "100%" }} />
                </Col>
                <Col span={6}>
                  <div>每档分钟数</div>
                  <InputNumber min={0.1} step={0.5} value={stepMin} onChange={(v) => setStepMin(v ?? 1)} disabled={running} style={{ width: "100%" }} />
                </Col>
                <Col span={6}>
                  <div>每档增加并发数</div>
                  <InputNumber min={1} max={500} value={stepIncrement} onChange={(v) => setStepIncrement(v ?? 1)} disabled={running} style={{ width: "100%" }} />
                </Col>
                <Col span={6}>
                  <div>总档数</div>
                  <InputNumber min={1} max={100} value={totalSteps} onChange={(v) => setTotalSteps(v ?? 1)} disabled={running} style={{ width: "100%" }} />
                </Col>
              </Row>
            ) : (
              <Row gutter={16} style={{ marginTop: 16 }}>
                <Col span={12}>
                  <div>并发数</div>
                  <InputNumber min={1} max={500} value={concurrency} onChange={(v) => setConcurrency(v ?? 1)} disabled={running} style={{ width: "100%" }} />
                </Col>
                <Col span={12}>
                  <div>持续分钟数</div>
                  <InputNumber min={0.1} step={0.5} value={durationMin} onChange={(v) => setDurationMin(v ?? 1)} disabled={running} style={{ width: "100%" }} />
                </Col>
              </Row>
            )}

            <Space style={{ marginTop: 16 }}>
              {!running ? (
                <Button type="primary" icon={<PlayCircleOutlined />} loading={starting} onClick={() => void handleStart()}>
                  开始压测
                </Button>
              ) : (
                <Button danger icon={<StopOutlined />} onClick={() => void handleStop()}>
                  停止
                </Button>
              )}
              {runId && !running ? (
                <Button
                  onClick={() => {
                    setRunId(null);
                    setView(null);
                  }}
                >
                  清空结果
                </Button>
              ) : null}
            </Space>
          </Card>

          {mode === "staircase" ? (
            <PressureDiagram start={startConcurrency} stepMin={stepMin} increment={stepIncrement} steps={totalSteps} />
          ) : null}

          {view ? (
            <>
              <Card size="small">
                <Space size={12} align="center" style={{ width: "100%" }}>
                  <Tag color={running ? "processing" : view.status === "done" ? "green" : view.status === "stopped" ? "orange" : "red"}>
                    {running ? "运行中" : view.status === "done" ? "已完成" : view.status === "stopped" ? "已停止" : "异常"}
                  </Tag>
                  <Progress percent={percent} style={{ flex: 1, marginBottom: 0 }} />
                  <span style={{ fontFamily: "monospace", color: "var(--app-muted)" }}>
                    {(view.elapsed_ms / 1000).toFixed(1)}s / {(view.duration_ms / 1000).toFixed(0)}s
                    {running && view.current_target != null ? ` · 并发 ${view.current_concurrency}/${view.current_target}` : ""}
                  </span>
                </Space>
              </Card>

              {mode !== "staircase" ? (
                <>
                  <Row gutter={16}>
                    <Col span={4}>
                      <Card size="small"><Statistic title="总请求" value={view.total_requests} /></Card>
                    </Col>
                    <Col span={4}>
                      <Card size="small"><Statistic title="QPS" value={view.qps} precision={1} /></Card>
                    </Col>
                    <Col span={4}>
                      <Card size="small"><Statistic title="平均耗时" value={view.stats?.avg ?? 0} suffix="ms" precision={1} /></Card>
                    </Col>
                    <Col span={4}>
                      <Card size="small"><Statistic title="P95 耗时" value={view.stats?.p95 ?? 0} suffix="ms" precision={1} /></Card>
                    </Col>
                    <Col span={4}>
                      <Card size="small"><Statistic title="P99 耗时" value={view.stats?.p99 ?? 0} suffix="ms" precision={1} /></Card>
                    </Col>
                    <Col span={4}>
                      <Card size="small"><Statistic title="成功率" value={(view.success_rate * 100).toFixed(1)} suffix="%" precision={1} /></Card>
                    </Col>
                  </Row>
                  {view.stats ? (
                    <Row gutter={16}>
                      <Col span={6}><Card size="small"><Statistic title="P50 耗时" value={view.stats.p50} suffix="ms" precision={1} /></Card></Col>
                      <Col span={6}><Card size="small"><Statistic title="最小耗时" value={view.stats.min} suffix="ms" /></Card></Col>
                      <Col span={6}><Card size="small"><Statistic title="最大耗时" value={view.stats.max} suffix="ms" /></Card></Col>
                      <Col span={6}><Card size="small"><Statistic title="错误数" value={view.error_count} /></Card></Col>
                    </Row>
                  ) : null}
                </>
              ) : null}

              {view.sse ? <SseMetricCards sse={view.sse} /> : null}

              <Card size="small" title={view.mode === "staircase" ? "阶梯指标数据统计" : "整体统计"}>
                <Table
                  rowKey="step"
                  size="small"
                  columns={getStepColumns(view?.mode)}
                  dataSource={view.steps}
                  pagination={false}
                  scroll={{ x: 1100 }}
                />
              </Card>

              {view.errors.length ? (
                <Card size="small" title="错误信息（最近 20 条）">
                  {view.errors.map((e, i) => (
                    <div key={i} style={{ color: "var(--app-danger)", fontFamily: "monospace", fontSize: 12 }}>
                      {e}
                    </div>
                  ))}
                </Card>
              ) : null}
            </>
          ) : null}
        </Space>
      </Drawer>

      {reportOpen && reportTarget ? (
        <Drawer
          title={`压测报告：${reportTarget.name}`}
          open={reportOpen}
          width={920}
          onClose={() => setReportOpen(false)}
          destroyOnClose
        >
          <Space direction="vertical" size={12} style={{ width: "100%" }}>
            {reports.length > 0 ? (
              <Card size="small">
                <span style={{ marginRight: 8 }}>历史报告：</span>
                <Select
                  style={{ width: 460 }}
                  value={selectedRunId ?? undefined}
                  onChange={(v) => setSelectedRunId(v)}
                  onPopupScroll={onReportPopupScroll}
                  listHeight={224}
                  dropdownRender={reportDropdownRender}
                  options={reports.map((r) => ({
                    value: r.run_id,
                    label: `${r.created_at} · ${r.mode === "staircase" ? "阶梯" : "固定"}`,
                  }))}
                />
                <span style={{ marginLeft: 12, color: "var(--app-muted)" }}>
                  共 {reportsTotal} 条{hasMoreReports ? "，下拉加载更多" : ""}
                </span>
              </Card>
            ) : null}
            {(() => {
              const rp = reports.find((r) => r.run_id === selectedRunId) ?? reports[0];
              if (!rp) return null;
              const cfg = rp.config || {};
              const pct = Math.min(100, Math.round((rp.elapsed_ms / Math.max(rp.duration_ms, 1)) * 100));
              const stColor = rp.status === "done" ? "green" : rp.status === "stopped" ? "orange" : "red";
              const stLabel = rp.status === "done" ? "已完成" : rp.status === "stopped" ? "已停止" : "异常";
              return (
                <>
                  <Card size="small">
                    <Space size={12} align="center" style={{ width: "100%" }}>
                      <Tag color={stColor}>{stLabel}</Tag>
                      <Progress percent={pct} style={{ flex: 1, marginBottom: 0 }} />
                      <span style={{ fontFamily: "monospace", color: "var(--app-muted)" }}>
                        {(rp.elapsed_ms / 1000).toFixed(1)}s / {(rp.duration_ms / 1000).toFixed(0)}s
                      </span>
                    </Space>
                  </Card>
                  {rp.mode === "staircase" ? (
                    <PressureDiagram
                      start={Number(cfg.start_concurrency ?? 1)}
                      stepMin={Number(cfg.step_seconds ?? 60) / 60}
                      increment={Number(cfg.step_increment ?? 1)}
                      steps={Number(cfg.total_steps ?? 1)}
                    />
                  ) : (
                    <>
                      <Row gutter={16}>
                        <Col span={4}><Card size="small"><Statistic title="总请求" value={rp.total_requests} /></Card></Col>
                        <Col span={4}><Card size="small"><Statistic title="QPS" value={rp.qps} precision={1} /></Card></Col>
                        <Col span={4}><Card size="small"><Statistic title="平均耗时" value={rp.stats?.avg ?? 0} suffix="ms" precision={1} /></Card></Col>
                        <Col span={4}><Card size="small"><Statistic title="P95 耗时" value={rp.stats?.p95 ?? 0} suffix="ms" precision={1} /></Card></Col>
                        <Col span={4}><Card size="small"><Statistic title="P99 耗时" value={rp.stats?.p99 ?? 0} suffix="ms" precision={1} /></Card></Col>
                        <Col span={4}><Card size="small"><Statistic title="成功率" value={(rp.success_rate * 100).toFixed(1)} suffix="%" precision={1} /></Card></Col>
                      </Row>
                      {rp.stats ? (
                        <Row gutter={16}>
                          <Col span={6}><Card size="small"><Statistic title="P50 耗时" value={rp.stats.p50} suffix="ms" precision={1} /></Card></Col>
                          <Col span={6}><Card size="small"><Statistic title="最小耗时" value={rp.stats.min} suffix="ms" /></Card></Col>
                          <Col span={6}><Card size="small"><Statistic title="最大耗时" value={rp.stats.max} suffix="ms" /></Card></Col>
                          <Col span={6}><Card size="small"><Statistic title="错误数" value={rp.error_count} /></Card></Col>
                        </Row>
                      ) : null}
                    </>
                  )}
                  {rp.stats?.sse ? <SseMetricCards sse={rp.stats.sse} /> : null}
                  {rp.mode === "staircase" ? (
                    <Card size="small" title="阶梯指标数据统计">
                      <Table
                        rowKey="step"
                        size="small"
                        columns={getStepColumns("staircase")}
                        dataSource={rp.steps}
                        pagination={false}
                        scroll={{ x: 1100 }}
                      />
                    </Card>
                  ) : null}
                </>
              );
            })()}
          </Space>
        </Drawer>
      ) : null}

      <Drawer
        title={
          debugTarget ? (
            <Space size={8}>
              <span>接口名称：</span>
              {editingDebugName ? (
                <Input
                  value={debugName}
                  onChange={(event) => setDebugName(event.target.value)}
                  onPressEnter={(event) => event.currentTarget.blur()}
                  onBlur={() => void saveDebugName()}
                  disabled={debugNameSaving}
                  maxLength={128}
                  autoFocus
                  aria-label="接口名称"
                  style={{ width: 240 }}
                />
              ) : (
                <>
                  <span>{debugTarget.name}</span>
                  <Button
                    type="text"
                    size="small"
                    icon={<EditOutlined />}
                    aria-label="编辑接口名称"
                    title="编辑接口名称"
                    onClick={() => {
                      setDebugName(debugTarget.name);
                      setEditingDebugName(true);
                    }}
                  />
                </>
              )}
            </Space>
          ) : "调试接口"
        }
        open={debugOpen}
        onClose={() => setDebugOpen(false)}
        width={820}
        destroyOnClose
      >
        {debugTarget ? (
          <RequestTester
            initial={debugTarget.config ?? {}}
            defaultMethod={debugTarget.method}
            defaultUrl={debugTarget.url}
            interfaceId={debugTarget.id}
            onInterfaceUpdated={(updated) => {
              setDebugTarget(updated);
              setItems((previous) => previous.map((item) => (item.id === updated.id ? updated : item)));
            }}
          />
        ) : null}
      </Drawer>
    </div>
  );
}
