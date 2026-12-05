import { useEffect, useState } from "react";
import { Button, Descriptions, Empty, Spin, Table, Tag, message } from "antd";
import { ArrowLeftOutlined } from "@ant-design/icons";
import { useNavigate, useParams } from "react-router-dom";
import { fetchExecutionReport } from "../api";
import {
  TASK_TYPE_COUNT_ROWS,
  comparisonLabels,
  displayExecutionResult,
  isModelUpload,
  resultFromCompareJson,
  taskTypeDisplay,
  type TaskReportResponse,
  type TypeCounts,
} from "../types";

type CompareFailedItem = {
  path?: string;
  reason?: string;
  online?: unknown;
  offline?: unknown;
};

type CompareJsonResult = {
  result?: string;
  diffCount?: number;
  failed?: Array<string | CompareFailedItem>;
  error?: string;
};

const FAIL_PREVIEW_LIMIT = 50;

function parseCompareJsonResult(raw: string | null): CompareJsonResult | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      return parsed as CompareJsonResult;
    }
  } catch {
    return null;
  }
  return null;
}

/** 不通过项数：取 compare_json_result 的 diffCount（兜底 failed 列表长度）；还没有对比结果时返回 null */
export function compareDiffCount(raw: string | null): number | null {
  const parsed = parseCompareJsonResult(raw);
  if (!parsed) return null;
  const failedCount = Array.isArray(parsed.failed) ? parsed.failed.length : 0;
  return typeof parsed.diffCount === "number" ? parsed.diffCount : failedCount;
}

function formatPreview(value: unknown): string {
  if (value === undefined || value === null) return "null";
  if (typeof value === "string") return value;
  try {
    const text = JSON.stringify(value);
    return text.length > 200 ? `${text.slice(0, 200)}…` : text;
  } catch {
    return String(value);
  }
}

function typeCountOrDash(typeCounts: TypeCounts | undefined, side: "online" | "offline", taskType: string): number | "--" {
  const value = typeCounts?.[side]?.[taskType];
  return typeof value === "number" ? value : "--";
}

export function CompareResultView({ raw }: { raw: string | null }) {
  const parsed = parseCompareJsonResult(raw);
  if (!parsed) return <>--</>;

  const passed = parsed.result === "通过";
  const failed = parsed.failed ?? [];
  const shown = failed.slice(0, FAIL_PREVIEW_LIMIT);
  const diffCount = parsed.diffCount ?? failed.length;

  return (
    <div className="report-compare-result">
      <Tag color={passed ? "success" : "error"}>{parsed.result || "不通过"}</Tag>
      {parsed.error ? <div className="report-fail-summary">{parsed.error}</div> : null}
      {!passed && failed.length > 0 ? (
        <>
          {typeof diffCount === "number" && diffCount > 0 ? (
            <div className="report-fail-summary">共 {diffCount} 处不通过</div>
          ) : null}
          <ul className="report-fail-list">
            {shown.map((item, index) => (
              <li key={index}>
                {typeof item === "string" ? (
                  item
                ) : (
                  <>
                    <div className="report-fail-path">{item.path || item.reason || "未知字段"}</div>
                    <div className="report-fail-side is-online">
                      <span>{isTaskRecordIdDiff(item) ? "online任务ID：" : "online"}</span>
                      {formatPreview(item.online)}
                    </div>
                    <div className="report-fail-side is-offline">
                      <span>{isTaskRecordIdDiff(item) ? "offline任务ID：" : "offline"}</span>
                      {formatPreview(item.offline)}
                    </div>
                  </>
                )}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  );
}

function isTaskRecordIdDiff(item: CompareFailedItem): boolean {
  return item.reason === "unmatched_online_record" || item.reason === "unmatched_offline_record";
}

type ReportRow = { key: string; name: string; online: number | "--"; offline: number | "--" };

/** 根据 type_counts 生成「任务数量统计」数据（固定类型 + 结果里出现的新类型） */
function buildReportRows(typeCounts: TypeCounts | undefined): ReportRow[] {
  const knownTypes = new Set<string>(TASK_TYPE_COUNT_ROWS.map((row) => row.taskType));
  const extraTypes = Object.keys({
    ...(typeCounts?.online ?? {}),
    ...(typeCounts?.offline ?? {}),
  }).filter((taskType) => taskType && !knownTypes.has(taskType));
  return [
    ...TASK_TYPE_COUNT_ROWS.map((row) => ({
      key: row.taskType,
      name: row.name,
      online: typeCountOrDash(typeCounts, "online", row.taskType),
      offline: typeCountOrDash(typeCounts, "offline", row.taskType),
    })),
    ...extraTypes.map((taskType) => ({
      key: taskType,
      name: taskType,
      online: typeCountOrDash(typeCounts, "online", taskType),
      offline: typeCountOrDash(typeCounts, "offline", taskType),
    })),
  ];
}

/** 「任务数量统计」表头（单条报告页与分块报告复用） */
const compareCountColumns = [
  {
    title: "任务数量统计",
    children: [
      {
        title: "",
        dataIndex: "name",
        key: "name",
        width: 220,
        onCell: () => ({ className: "report-subtask-cell" }),
      },
      {
        title: "online",
        key: "online",
        onCell: () => ({ className: "report-count-cell" }),
        render: (_: unknown, row: ReportRow) => row.online,
      },
      {
        title: "offline",
        key: "offline",
        onCell: () => ({ className: "report-count-cell" }),
        render: (_: unknown, row: ReportRow) => row.offline,
      },
    ],
  },
];

export function ReportDetailView({
  executionId,
  onBack,
}: {
  executionId: number | null;
  onBack?: () => void;
}) {
  const [loading, setLoading] = useState(true);
  const [data, setData] = useState<TaskReportResponse | null>(null);

  useEffect(() => {
    if (executionId == null || !Number.isFinite(executionId) || executionId <= 0) {
      setLoading(false);
      setData(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setData(null);
    fetchExecutionReport(executionId)
      .then((report) => {
        if (!cancelled) setData(report);
      })
      .catch((error) => {
        if (cancelled) return;
        message.error(error instanceof Error ? error.message : "无法查看报告");
        setData(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [executionId]);

  if (executionId == null) {
    return (
      <div className="page-card" style={{ textAlign: "center", padding: 80 }}>
        <Empty description="请选择一条运行记录查看报告" />
      </div>
    );
  }
  if (loading) {
    return (
      <div className="page-card" style={{ textAlign: "center", padding: 80 }}>
        <Spin />
      </div>
    );
  }
  if (!data) {
    return (
      <div className="page-card" style={{ textAlign: "center", padding: 80 }}>
        <Empty description="暂无报告" />
      </div>
    );
  }

  const showClientCompare = isModelUpload(data.task);
  const rows = buildReportRows(data.execution.type_counts);

  const testResult = displayExecutionResult(resultFromCompareJson(data.execution.compare_json_result));

  return (
    <div className="page-card report-page">
      {onBack ? (
        <Button className="report-back" type="link" icon={<ArrowLeftOutlined />} onClick={onBack}>
          返回报告列表
        </Button>
      ) : null}
      {showClientCompare ? (
        /* 客户端上传类报告：单列两行数模ID + JSON对比结果，任务信息不展示 */
        <Descriptions className="report-meta" bordered column={1} labelStyle={{ width: 220 }}>
          {data.execution.comparison_environment ? <Descriptions.Item label="对比环境">{comparisonLabels(data.execution.comparison_environment, data.execution.environment_labels).offline} ↔ {comparisonLabels(data.execution.comparison_environment, data.execution.environment_labels).online}</Descriptions.Item> : null}
          <Descriptions.Item label={`${comparisonLabels(data.execution.comparison_environment || "", data.execution.environment_labels).offline}数模ID`}>{data.execution.offline_engineering_id || "--"}</Descriptions.Item>
          <Descriptions.Item label={`${comparisonLabels(data.execution.comparison_environment || "", data.execution.environment_labels).online}数模ID`}>{data.execution.online_engineering_id || "--"}</Descriptions.Item>
          <Descriptions.Item className="report-compare-item" label="JSON对比结果">
            <CompareResultView raw={data.execution.compare_json_result} />
          </Descriptions.Item>
        </Descriptions>
      ) : (
        <Descriptions className="report-meta" bordered column={2} labelStyle={{ width: 220 }}>
          <Descriptions.Item label="任务名称">{data.task.name}</Descriptions.Item>
          <Descriptions.Item label="任务类型">{taskTypeDisplay(data.task)}</Descriptions.Item>
          <Descriptions.Item label="本次执行">{data.execution.execution_time || "--"}</Descriptions.Item>
          <Descriptions.Item label="执行结果">
            <Tag color={testResult === "通过" ? "success" : testResult === "不通过" ? "error" : "default"}>
              {testResult}
            </Tag>
          </Descriptions.Item>
        </Descriptions>
      )}
      {showClientCompare ? (
      <section className="report-panel">
        <Table
          className="report-table"
          columns={compareCountColumns}
          dataSource={rows}
          pagination={false}
          locale={{ emptyText: <Empty description="暂无报告数据" /> }}
          tableLayout="fixed"
        />
      </section>
      ) : null}
    </div>
  );
}

/** 定时巡检-数据对比：单个录入数据的报告块。
 * 内容：线上/线下数模ID + JSON对比结果 + 任务数量统计（录入数据已在抽屉标题展示，不再重复）。 */
export function CompareReportBlock({
  onlineId,
  offlineId,
  compareJsonResult,
  typeCounts,
  status,
}: {
  onlineId: string | null;
  offlineId: string | null;
  compareJsonResult: string | null;
  typeCounts?: TypeCounts;
  status?: string;
}) {
  const rows = buildReportRows(typeCounts);
  return (
    <section className="report-file-block">
      <Descriptions className="report-meta" bordered column={1} labelStyle={{ width: 220 }}>
        <Descriptions.Item label="线上数模ID">{onlineId || "--"}</Descriptions.Item>
        <Descriptions.Item label="线下数模ID">{offlineId || "--"}</Descriptions.Item>
        <Descriptions.Item className="report-compare-item" label="JSON对比结果">
          {compareJsonResult ? (
            <CompareResultView raw={compareJsonResult} />
          ) : (
            <Tag color="cyan">{status || "--"}</Tag>
          )}
        </Descriptions.Item>
      </Descriptions>
      <section className="report-panel">
        <Table
          className="report-table"
          columns={compareCountColumns}
          dataSource={rows}
          pagination={false}
          locale={{ emptyText: <Empty description="暂无报告数据" /> }}
          tableLayout="fixed"
        />
      </section>
    </section>
  );
}

export default function ReportDetailPage() {
  const { executionId } = useParams();
  const navigate = useNavigate();
  const id = Number(executionId);
  const valid = Number.isFinite(id) && id > 0;
  useEffect(() => {
    if (!valid) {
      message.error("无效的执行记录");
      navigate("/reports", { replace: true });
    }
  }, [valid, navigate]);
  return <ReportDetailView executionId={valid ? id : null} onBack={() => navigate("/reports")} />;
}
