import { useCallback, useEffect, useMemo, useState } from "react";
import { Button, Card, Drawer, Empty, Select, Spin, Table, Tag, Tooltip, message } from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import {
  fetchApiCaseRun,
  fetchApiCaseRuns,
  fetchCatalogRun,
  fetchCatalogRuns,
  fetchExecutions,
  type ApiCaseRunDetail,
  type ApiCaseRunItem,
  type CatalogRunFileItem,
  type CatalogRunListItem,
} from "../api";
import { CompareReportBlock, ReportDetailView, compareDiffCount } from "../pages/ReportDetail";
import { displayExecutionResult, taskTypeDisplay, type ExecutionListItem } from "../types";

interface BodyProps {
  taskId?: number;
  scheduleId?: number;
  target?: string | null;
}

const PAGE_SIZE = 5;

/** 断言结果筛选项：留空 = 全部 */
const RESULT_FILTER_OPTIONS = [
  { value: "pass", label: "通过" },
  { value: "fail", label: "失败" },
];

/** 客户端上传报告的对比结果筛选项：留空 = 全部 */
const COMPARE_RESULT_FILTER_OPTIONS = [
  { value: "通过", label: "通过" },
  { value: "不通过", label: "不通过" },
];

interface CaseRow {
  case_id: number;
  name: string;
  interface_name: string;
  url: string | null;
  passed: boolean;
  status_code: number | null;
  elapsed: number | null;
  error: string | null;
  checks: Array<{ path: string; op: string; pass: boolean; detail: string }>;
}

/** 接口自动化巡检的历史报告：与客户端上传报告同款的 page-card + 工具栏（历史报告轮次下拉），
 * 下方用例明细列表。 */
function ApiCaseRunHistory({ scheduleId }: { scheduleId?: number }) {
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<ApiCaseRunItem[]>([]);
  const [total, setTotal] = useState(0);
  const [nextPage, setNextPage] = useState(2);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [detail, setDetail] = useState<ApiCaseRunDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [page, setPage] = useState(1);
  const [resultFilter, setResultFilter] = useState<"" | "pass" | "fail">("");

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setItems([]);
    setTotal(0);
    setNextPage(2);
    setSelectedId(null);
    setDetail(null);
    fetchApiCaseRuns({ scheduleId, page: 1, pageSize: PAGE_SIZE })
      .then((data) => {
        if (cancelled) return;
        setItems(data.items);
        setTotal(data.total);
        setSelectedId(data.items[0] ? data.items[0].id : null);
      })
      .catch((e) => {
        if (!cancelled) message.error(e instanceof Error ? e.message : "加载历史报告失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [scheduleId]);

  useEffect(() => {
    if (selectedId == null) return;
    let cancelled = false;
    setDetailLoading(true);
    setPage(1);
    fetchApiCaseRun(selectedId)
      .then((d) => {
        if (!cancelled) setDetail(d);
      })
      .catch((e) => {
        if (!cancelled) message.error(e instanceof Error ? e.message : "加载明细失败");
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId]);

  const hasMore = items.length < total;
  const loadMore = useCallback(async () => {
    if (!hasMore) return;
    const data = await fetchApiCaseRuns({ scheduleId, page: nextPage, pageSize: PAGE_SIZE });
    setItems((prev) => [...prev, ...data.items]);
    setTotal(data.total);
    setNextPage((p) => p + 1);
  }, [hasMore, nextPage, scheduleId]);

  const options = items.map((it) => ({
    value: it.id,
    label: `${it.ran_at ? dayjs(it.ran_at).format("YYYY-MM-DD HH:mm:ss") : "--"} · 共${it.total} 通过${it.passed} 失败${it.failed}`,
  }));

  const rows = useMemo(() => (detail?.detail as unknown as CaseRow[]) || [], [detail]);
  // 按断言结果筛选（明细由后端一次性返回，本地过滤即可，无需后端介入）
  const filteredRows = useMemo(
    () => (resultFilter === "" ? rows : rows.filter((row) => (resultFilter === "pass" ? row.passed : !row.passed))),
    [rows, resultFilter],
  );

  const detailCols: ColumnsType<CaseRow> = [
    { title: "用例名", dataIndex: "name", width: 280, ellipsis: true },
    { title: "接口名", dataIndex: "interface_name", width: 220, ellipsis: true, render: (v: string) => v || "-" },
    {
      title: "响应时间",
      dataIndex: "elapsed",
      width: 130,
      align: "right",
      render: (v: number | null) =>
        v == null ? (
          "-"
        ) : (
          <span style={v > 200 ? { color: "var(--app-danger)", fontWeight: 600 } : undefined}>{v} ms</span>
        ),
      sorter: (a, b) => (a.elapsed ?? -1) - (b.elapsed ?? -1),
    },
    {
      title: "后置操作结果",
      dataIndex: "passed",
      width: 100,
      align: "center",
      render: (v: boolean, r) => {
        if (v) return <Tag color="success">通过</Tag>;
        const fails = (r.checks || []).filter((c) => !c.pass);
        const reason = r.error || (fails.length ? fails.map((c) => `${c.path}：${c.detail}`).join("；") : "");
        return (
          <Tooltip title={reason || "失败"}>
            <Tag color="error" style={{ cursor: "help" }}>
              失败
            </Tag>
          </Tooltip>
        );
      },
    },
  ];

  return (
    <>
      {loading ? (
        <div style={{ textAlign: "center", padding: 80 }}>
          <Spin />
        </div>
      ) : items.length === 0 ? (
        <Empty description="暂无历史运行记录" />
      ) : (
        <div className="page-card">
          <div className="toolbar">
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span>历史报告：</span>
              <Select
                style={{ width: 460 }}
                value={selectedId ?? undefined}
                onChange={(v) => setSelectedId(v)}
                options={options}
                listHeight={224}
                dropdownRender={(menu) => (
                  <>
                    {menu}
                    {hasMore ? (
                      <div
                        style={{ padding: "6px 12px", textAlign: "center", cursor: "pointer", color: "var(--app-primary)", borderTop: "1px solid var(--app-line)" }}
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => void loadMore()}
                      >
                        加载更多
                      </div>
                    ) : null}
                  </>
                )}
              />
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <Select
                allowClear
                style={{ width: 140 }}
                placeholder="断言结果"
                value={resultFilter || undefined}
                onChange={(v) => {
                  setResultFilter((v ?? "") as "" | "pass" | "fail");
                  setPage(1);
                }}
                options={RESULT_FILTER_OPTIONS}
              />
              <span style={{ color: "var(--app-muted)" }}>
                {resultFilter === "" ? `共 ${total} 条` : `筛选出 ${filteredRows.length} / ${rows.length} 条`}
              </span>
            </div>
          </div>
          <Table
            rowKey="case_id"
            loading={detailLoading}
            columns={detailCols}
            dataSource={filteredRows}
            pagination={{
              current: page,
              pageSize: CASE_PAGE_SIZE,
              showSizeChanger: false,
              showTotal: (count) => `共 ${count} 条 · 每页 ${CASE_PAGE_SIZE} 条`,
              onChange: (p) => setPage(p),
            }}
          />
        </div>
      )}
    </>
  );
}

const RUN_PAGE_SIZE = 5;
const FILE_PAGE_SIZE = 20;
const CASE_PAGE_SIZE = 20;

/** 定时数据对比巡检（客户端上传）报告：与定时巡检列表同款的 page-card + 工具栏（历史巡检轮次下拉），
 * 下方文件结果列表，点击行/查看报告打开详情抽屉。 */
function CatalogRunReport({ scheduleId }: { scheduleId: number }) {
  const [runsLoading, setRunsLoading] = useState(false);
  const [runs, setRuns] = useState<CatalogRunListItem[]>([]);
  const [runsTotal, setRunsTotal] = useState(0);
  const [runsNextPage, setRunsNextPage] = useState(2);
  const [loadingMoreRuns, setLoadingMoreRuns] = useState(false);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [items, setItems] = useState<CatalogRunFileItem[]>([]);
  const [detailTotal, setDetailTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [activeItem, setActiveItem] = useState<CatalogRunFileItem | null>(null);
  const [resultFilter, setResultFilter] = useState<"" | "通过" | "不通过">("");

  useEffect(() => {
    let cancelled = false;
    setRunsLoading(true);
    setRuns([]);
    setRunsTotal(0);
    setRunsNextPage(2);
    setSelectedRunId(null);
    setActiveItem(null);
    fetchCatalogRuns({ scheduleId, page: 1, pageSize: RUN_PAGE_SIZE })
      .then((data) => {
        if (cancelled) return;
        setRuns(data.items);
        setRunsTotal(data.total);
        setSelectedRunId(data.items[0] ? data.items[0].id : null);
      })
      .catch((error) => {
        if (!cancelled) message.error(error instanceof Error ? error.message : "加载历史报告失败");
      })
      .finally(() => {
        if (!cancelled) setRunsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [scheduleId]);

  useEffect(() => {
    if (selectedRunId == null) {
      setItems([]);
      setDetailTotal(0);
      return undefined;
    }
    let cancelled = false;
    setDetailLoading(true);
    // 对比结果筛选由后端下推到 SQL，保证跨页结果与总数一致
    fetchCatalogRun(selectedRunId, { page, pageSize: FILE_PAGE_SIZE, result: resultFilter || undefined })
      .then((data) => {
        if (cancelled) return;
        setItems(data.items);
        setDetailTotal(data.total);
      })
      .catch((error) => {
        if (!cancelled) message.error(error instanceof Error ? error.message : "加载报告明细失败");
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedRunId, page, resultFilter]);

  const runsHasMore = runs.length < runsTotal;
  const runsLoadMore = useCallback(async () => {
    if (loadingMoreRuns || !runsHasMore) return;
    setLoadingMoreRuns(true);
    try {
      const data = await fetchCatalogRuns({ scheduleId, page: runsNextPage, pageSize: RUN_PAGE_SIZE });
      setRuns((prev) => [...prev, ...data.items]);
      setRunsTotal(data.total);
      setRunsNextPage((p) => p + 1);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "加载更多失败");
    } finally {
      setLoadingMoreRuns(false);
    }
  }, [loadingMoreRuns, runsHasMore, runsNextPage, scheduleId]);

  const selectRun = (runId: number) => {
    setActiveItem(null);
    setPage(1);
    setSelectedRunId(runId);
  };

  const fileColumns: ColumnsType<CatalogRunFileItem> = [
    { title: "文件名称", dataIndex: "data_name", ellipsis: true, render: (v: string | null) => v || "--" },
    {
      title: "对比结果",
      dataIndex: "result",
      width: 130,
      align: "center",
      render: (v: string) => {
        const color = v === "通过" ? "success" : v === "不通过" ? "error" : "cyan";
        return <Tag color={color}>{v || "--"}</Tag>;
      },
    },
    {
      title: "不通过项",
      key: "diff",
      width: 110,
      align: "center",
      render: (_: unknown, row: CatalogRunFileItem) => {
        const diff = compareDiffCount(row.compare_json_result);
        if (diff == null) return "-";
        return diff > 0 ? <span style={{ color: "var(--app-danger)", fontWeight: 600 }}>{diff}</span> : 0;
      },
    },
    {
      title: "操作",
      key: "actions",
      width: 110,
      align: "center",
      render: (_: unknown, row: CatalogRunFileItem) => (
        <Button type="link" onClick={() => setActiveItem(row)}>
          查看报告
        </Button>
      ),
    },
  ];

  const onRunsPopupScroll = (event: React.UIEvent<HTMLDivElement>) => {
    const el = event.target as HTMLDivElement;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 24) {
      void runsLoadMore();
    }
  };

  const runOptions = runs.map((run) => ({
    value: run.id,
    label: `${dayjs(run.started_at).format("YYYY-MM-DD HH:mm:ss")} · 共${run.total} 通过${run.passed} 不通过${run.failed}${
      run.open > 0 ? ` · 进行中${run.open}` : ""
    }`,
  }));

  const dropdownRender = (menu: React.ReactNode) => (
    <>
      {menu}
      {runsHasMore ? (
        <div
          style={{ padding: "6px 12px", textAlign: "center", cursor: "pointer", color: "var(--app-primary)", borderTop: "1px solid var(--app-line)" }}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => void runsLoadMore()}
        >
          {loadingMoreRuns ? "加载中…" : "加载更多"}
        </div>
      ) : null}
    </>
  );

  if (runsLoading) {
    return (
      <div style={{ textAlign: "center", padding: 80 }}>
        <Spin />
      </div>
    );
  }
  // 旧数据没有轮次记录，回退到单条执行记录视图
  if (runs.length === 0) {
    return <ExecutionPicker scheduleId={scheduleId} />;
  }

  return (
    <>
      <div className="page-card">
        <div className="toolbar">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span>历史巡检：</span>
            <Select
              style={{ width: 460 }}
              value={selectedRunId ?? undefined}
              onChange={selectRun}
              onPopupScroll={onRunsPopupScroll}
              options={runOptions}
              listHeight={224}
              dropdownRender={dropdownRender}
            />
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Select
              allowClear
              style={{ width: 140 }}
              placeholder="对比结果"
              value={resultFilter || undefined}
              onChange={(v) => {
                setResultFilter((v ?? "") as "" | "通过" | "不通过");
                setPage(1);
              }}
              options={COMPARE_RESULT_FILTER_OPTIONS}
            />
            <span style={{ color: "var(--app-muted)" }}>共 {runsTotal} 次巡检</span>
          </div>
        </div>
        <Table
          rowKey="id"
          loading={detailLoading}
          columns={fileColumns}
          dataSource={items}
          locale={{ emptyText: <Empty description="本轮暂无数据对比记录" /> }}
          onRow={(row) => ({ onClick: () => setActiveItem(row), style: { cursor: "pointer" } })}
          pagination={{
            current: page,
            pageSize: FILE_PAGE_SIZE,
            total: detailTotal,
            showSizeChanger: false,
            showTotal: (count) => `共 ${count} 条 · 每页 ${FILE_PAGE_SIZE} 条`,
            onChange: (p) => setPage(p),
          }}
        />
      </div>
      <Drawer
        title={`数据对比报告 · ${activeItem?.data_name || "--"}`}
        open={activeItem != null}
        width={920}
        onClose={() => setActiveItem(null)}
        destroyOnClose
      >
        {activeItem ? (
          <div className="report-page">
            <CompareReportBlock
              onlineId={activeItem.online_engineering_id}
              offlineId={activeItem.offline_engineering_id}
              compareJsonResult={activeItem.compare_json_result}
              typeCounts={activeItem.type_counts}
              status={activeItem.result}
            />
          </div>
        ) : null}
      </Drawer>
    </>
  );
}

/** 单条执行记录报告：手工任务等沿用旧逻辑（定时数据对比见 CatalogRunReport）。 */
function ExecutionPicker({ taskId, scheduleId }: { taskId?: number; scheduleId?: number }) {
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [items, setItems] = useState<ExecutionListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [nextPage, setNextPage] = useState(2);
  const [selectedId, setSelectedId] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setItems([]);
    setTotal(0);
    setNextPage(2);
    setSelectedId(null);
    fetchExecutions({ taskId, scheduleId, page: 1, pageSize: PAGE_SIZE })
      .then((data) => {
        if (cancelled) return;
        setItems(data.items);
        setTotal(data.total);
        setSelectedId(data.items[0] ? data.items[0].id : null);
      })
      .catch((error) => {
        if (!cancelled) message.error(error instanceof Error ? error.message : "加载历史报告失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [taskId, scheduleId]);

  const hasMore = items.length < total;

  const loadMore = useCallback(async () => {
    if (loadingMore || !hasMore) return;
    setLoadingMore(true);
    try {
      const data = await fetchExecutions({ taskId, scheduleId, page: nextPage, pageSize: PAGE_SIZE });
      setItems((prev) => [...prev, ...data.items]);
      setTotal(data.total);
      setNextPage((p) => p + 1);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "加载更多失败");
    } finally {
      setLoadingMore(false);
    }
  }, [loadingMore, hasMore, nextPage, taskId, scheduleId]);

  const onPopupScroll = (event: React.UIEvent<HTMLDivElement>) => {
    const el = event.target as HTMLDivElement;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 24) {
      void loadMore();
    }
  };

  const options = items.map((item) => {
    const result = displayExecutionResult(item.compare_result);
    return {
      value: item.id,
      label: `${item.execution_time || "--"} · ${item.data_name || "未知测试文件"} · ${taskTypeDisplay(item)} · ${result}`,
    };
  });

  const dropdownRender = (menu: React.ReactNode) => (
    <>
      {menu}
      {hasMore ? (
        <div
          style={{ padding: "6px 12px", textAlign: "center", cursor: "pointer", color: "var(--app-primary)", borderTop: "1px solid var(--app-line)" }}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => void loadMore()}
        >
          {loadingMore ? "加载中…" : "加载更多"}
        </div>
      ) : null}
    </>
  );

  if (loading) {
    return (
      <div style={{ textAlign: "center", padding: 80 }}>
        <Spin />
      </div>
    );
  }
  if (items.length === 0) {
    return <Empty description="暂无历史运行记录" />;
  }

  return (
    <>
      <Card size="small" style={{ marginBottom: 12 }}>
        <span style={{ marginRight: 8 }}>历史报告：</span>
        <Select
          style={{ width: 460 }}
          value={selectedId ?? undefined}
          onChange={(value) => setSelectedId(value)}
          onPopupScroll={onPopupScroll}
          options={options}
          listHeight={224}
          dropdownRender={dropdownRender}
        />
        <span style={{ marginLeft: 12, color: "var(--app-muted)" }}>共 {total} 条{hasMore ? "，可加载更多" : ""}</span>
      </Card>
      <ReportDetailView executionId={selectedId} />
    </>
  );
}

export function ExecutionHistoryBody({ taskId, scheduleId, target }: BodyProps) {
  if (target === "api_cases") {
    return <ApiCaseRunHistory scheduleId={scheduleId} />;
  }
  if (target === "client_upload" && scheduleId) {
    return <CatalogRunReport scheduleId={scheduleId} />;
  }
  return <ExecutionPicker taskId={taskId} scheduleId={scheduleId} />;
}

interface Props {
  open: boolean;
  title: string;
  taskId?: number;
  scheduleId?: number;
  target?: string | null;
  onClose: () => void;
}

/** 抽屉模式（保留兼容，定时巡检已改为新标签页打开） */
export default function ExecutionHistory({ open, title, taskId, scheduleId, target, onClose }: Props) {
  return (
    <Drawer title={title} open={open} onClose={onClose} width={920} destroyOnClose>
      {open ? <ExecutionHistoryBody taskId={taskId} scheduleId={scheduleId} target={target} /> : null}
    </Drawer>
  );
}
