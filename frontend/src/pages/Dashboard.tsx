import { useCallback, useEffect, useMemo, useState } from "react";
import { Table, Tag, Tooltip, message } from "antd";
import { QuestionCircleOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import { Link } from "react-router-dom";
import dayjs from "dayjs";
import { fetchDashboardStats } from "../api";
import type { DashboardStats, UpcomingSchedule } from "../types";

const EMPTY_STATS: DashboardStats = {
  current_total: 0,
  current_running: 0,
  current_completed: 0,
  current_failed: 0,
  history_total: 0,
  history_completed: 0,
  history_passed: 0,
  history_failed: 0,
  interface_total: 0,
  case_total: 0,
  task_total: 0,
  perf_total: 0,
  upcoming_schedules: [],
  trend_days: [],
  trend_recent: [],
};

function formatTime(value: string | null) {
  if (!value) return "—";
  const parsed = dayjs(value);
  return parsed.isValid() ? parsed.format("YYYY-MM-DD HH:mm") : value;
}

const scheduleColumns: ColumnsType<UpcomingSchedule> = [
  {
    title: "任务",
    dataIndex: "task_name",
    ellipsis: true,
  },
  {
    title: "规则",
    dataIndex: "rule",
    width: 140,
  },
  {
    title: "下次执行",
    key: "next_run_at",
    width: 200,
    render: (_, row) => {
      if (!row.next_run_at) return "—";
      if (row.overdue) {
        return (
          <span>
            <Tag color="orange" style={{ marginInlineEnd: 6 }}>
              已到期
            </Tag>
            即将触发
          </span>
        );
      }
      return formatTime(row.next_run_at);
    },
  },
  {
    title: (
      <span>
        上次执行
        <Tooltip title="变更定时规则会清空" getPopupContainer={() => document.body}>
          <QuestionCircleOutlined className="column-help-icon" />
        </Tooltip>
      </span>
    ),
    dataIndex: "last_run_at",
    width: 160,
    render: (value: string | null) => formatTime(value),
  },
];

function TrendBars({ days }: { days: DashboardStats["trend_days"] }) {
  const max = Math.max(1, ...days.map((item) => item.passed + item.failed));
  return (
    <div className="trend-days">
      {days.map((item) => {
        const passH = Math.round((item.passed / max) * 148);
        const failH = Math.round((item.failed / max) * 148);
        return (
          <div key={item.date} className="trend-day">
            <Tooltip title={`${item.date}  通过 ${item.passed}  /  不通过 ${item.failed}`}>
              <div className="trend-day-bars">
                <div
                  className={`trend-bar pass${item.passed === 0 ? " empty" : ""}`}
                  style={{ height: item.passed === 0 ? 4 : passH }}
                />
                <div
                  className={`trend-bar fail${item.failed === 0 ? " empty" : ""}`}
                  style={{ height: item.failed === 0 ? 4 : failH }}
                />
              </div>
            </Tooltip>
            <span className="trend-day-label">{dayjs(item.date).format("MM-DD")}</span>
          </div>
        );
      })}
    </div>
  );
}

export default function DashboardPage() {
  const [stats, setStats] = useState<DashboardStats>(EMPTY_STATS);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      setStats({ ...EMPTY_STATS, ...(await fetchDashboardStats()) });
    } catch (error) {
      message.error(error instanceof Error ? error.message : "加载运行总览失败");
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const shouldPoll = stats.current_running > 0 || stats.upcoming_schedules.length > 0;
    if (!shouldPoll) return undefined;
    const timer = window.setInterval(() => {
      void load(true);
    }, stats.current_running > 0 ? 3000 : 30000);
    return () => window.clearInterval(timer);
  }, [load, stats.current_running, stats.upcoming_schedules.length]);

  const periodPassed = useMemo(
    () => stats.trend_days.reduce((sum, item) => sum + item.passed, 0),
    [stats.trend_days],
  );
  const periodFailed = useMemo(
    () => stats.trend_days.reduce((sum, item) => sum + item.failed, 0),
    [stats.trend_days],
  );

  return (
    <div className="page-card">
      <div className="dash-panel dash-panel-trend">
        <div className="dash-panel-head">
          <span className="dash-panel-title">定时巡检通过 / 不通过趋势</span>
          <Link to="/reports">执行记录</Link>
        </div>
        <p className="dash-panel-hint">
          仅统计定时巡检（含接口定时巡检与数据对比巡检）。近 10 天通过 {periodPassed} 次、不通过{" "}
          {periodFailed} 次。
        </p>
        <TrendBars days={stats.trend_days} />
        <div className="trend-legend">
          <span>
            <i className="trend-dot pass" />
            通过
          </span>
          <span>
            <i className="trend-dot fail" />
            不通过
          </span>
          <span>
            <i className="trend-dot other" />
            无
          </span>
        </div>
      </div>

      <div className="dash-panel dash-panel-schedules">
        <div className="dash-panel-head">
          <span className="dash-panel-title">即将到来的定时巡检</span>
          <Link to="/schedules">全部定时</Link>
        </div>
        <p className="dash-panel-hint">仅展示已启用的定时巡检；下次执行时间即为系统实际触发时间。</p>
        <Table
          rowKey="id"
          size="small"
          loading={loading}
          pagination={false}
          columns={scheduleColumns}
          dataSource={stats.upcoming_schedules}
          locale={{ emptyText: "暂无已启用的定时巡检" }}
        />
      </div>
    </div>
  );
}
