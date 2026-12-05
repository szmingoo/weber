import { useCallback, useEffect, useState } from "react";
import { Button, DatePicker, Input, Select, Table, Tag, Tooltip, message } from "antd";
import { SearchOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import type { Dayjs } from "dayjs";
import dayjs from "dayjs";
import { useNavigate } from "react-router-dom";
import { fetchExecutions } from "../api";
import {
  EXECUTION_SOURCE_FILTER_OPTIONS,
  EXECUTION_TARGET_FILTER_OPTIONS,
  displayExecutionResult,
  isExecutionInProgress,
  taskTypeDisplay,
  type ExecutionListItem,
} from "../types";

const { RangePicker } = DatePicker;

function compareColor(result: string) {
  if (result === "通过") return "success";
  if (result === "不通过") return "error";
  return "cyan";
}

const RESULT_FILTER_OPTIONS = [
  { value: "通过", label: "通过" },
  { value: "不通过", label: "不通过" },
  { value: "执行中", label: "执行中" },
];

type ExecutionFilters = {
  name: string;
  result: string;
  target: string;
  source: string;
  startDate: string;
  endDate: string;
};

function rangeFromDates(startDate: string, endDate: string): [Dayjs, Dayjs] | null {
  if (!startDate || !endDate) return null;
  return [dayjs(startDate), dayjs(endDate)];
}

export default function ReportsPage() {
  const navigate = useNavigate();
  const [keyword, setKeyword] = useState("");
  const [searchName, setSearchName] = useState("");
  const [resultFilter, setResultFilter] = useState("");
  const [targetFilter, setTargetFilter] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<ExecutionListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  const filters: ExecutionFilters = {
    name: searchName,
    result: resultFilter,
    target: targetFilter,
    source: sourceFilter,
    startDate,
    endDate,
  };

  const load = useCallback(
    async (nextPage: number, nextPageSize: number, nextFilters: ExecutionFilters, silent = false) => {
      if (!silent) setLoading(true);
      try {
        const data = await fetchExecutions({
          name: nextFilters.name,
          result: nextFilters.result,
          target: nextFilters.target,
          source: nextFilters.source,
          startDate: nextFilters.startDate || undefined,
          endDate: nextFilters.endDate || undefined,
          page: nextPage,
          pageSize: nextPageSize,
        });
        setItems(data.items);
        setTotal(data.total);
        setPage(data.page);
        setPageSize(data.page_size);
      } catch (error) {
        if (!silent) message.error(error instanceof Error ? error.message : "加载执行记录失败");
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [],
  );

  const hasRunning = items.some((item) => isExecutionInProgress(item.compare_result));
  const waitingSummary = items.some((item) => !item.has_report && !isExecutionInProgress(item.compare_result));

  useEffect(() => {
    void load(1, pageSize, {
      name: searchName,
      result: resultFilter,
      target: targetFilter,
      source: sourceFilter,
      startDate,
      endDate,
    });
  }, [load, searchName, pageSize, resultFilter, targetFilter, sourceFilter, startDate, endDate]);

  useEffect(() => {
    if (!hasRunning && !waitingSummary) return undefined;
    const timer = window.setInterval(() => {
      void load(
        page,
        pageSize,
        {
          name: searchName,
          result: resultFilter,
          target: targetFilter,
          source: sourceFilter,
          startDate,
          endDate,
        },
        true,
      );
    }, hasRunning ? 1000 : 3000);
    return () => window.clearInterval(timer);
  }, [
    hasRunning,
    waitingSummary,
    load,
    page,
    pageSize,
    searchName,
    resultFilter,
    targetFilter,
    sourceFilter,
    startDate,
    endDate,
  ]);

  const columns: ColumnsType<ExecutionListItem> = [
    { title: "任务名称", dataIndex: "task_name", key: "task_name" },
    {
      title: "任务类型",
      key: "type",
      width: 140,
      render: (_, row) => taskTypeDisplay(row),
    },
    {
      title: "录入数据",
      dataIndex: "data_name",
      key: "data_name",
      ellipsis: true,
      render: (value: string | null) => value || "--",
    },
    {
      title: "执行时间",
      dataIndex: "execution_time",
      key: "execution_time",
      width: 180,
      render: (value: string | null) => value || "--",
    },
    {
      title: "执行结果",
      dataIndex: "compare_result",
      key: "compare_result",
      width: 130,
      render: (value: string) => {
        const shown = displayExecutionResult(value);
        return <Tag color={compareColor(shown)}>{shown}</Tag>;
      },
    },
    {
      title: "操作",
      key: "actions",
      width: 100,
      render: (_, row) => {
        const running = isExecutionInProgress(row.compare_result);
        const disabled = !row.has_report;
        const button = (
          <Button type="link" disabled={disabled} onClick={() => navigate(`/reports/${row.id}`)}>
            查看
          </Button>
        );
        if (!disabled) return button;
        const tip = running ? "执行中，暂不能查看报告" : "暂不能查看报告";
        return (
          <Tooltip title={tip}>
            <span>{button}</span>
          </Tooltip>
        );
      },
    },
  ];

  return (
    <div className="page-card">
      <div className="toolbar toolbar-filters">
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索任务名称"
          value={keyword}
          onChange={(event) => setKeyword(event.target.value)}
          onPressEnter={() => setSearchName(keyword.trim())}
        />
        <Select
          allowClear
          placeholder="任务来源"
          value={sourceFilter || undefined}
          options={[...EXECUTION_SOURCE_FILTER_OPTIONS]}
          onChange={(value) => setSourceFilter(value ?? "")}
        />
        <Select
          allowClear
          placeholder="任务类型"
          value={targetFilter || undefined}
          options={[...EXECUTION_TARGET_FILTER_OPTIONS]}
          onChange={(value) => setTargetFilter(value ?? "")}
        />
        <Select
          allowClear
          placeholder="执行结果"
          value={resultFilter || undefined}
          options={RESULT_FILTER_OPTIONS}
          onChange={(value) => setResultFilter(value ?? "")}
        />
        <RangePicker
          allowClear
          value={rangeFromDates(startDate, endDate)}
          onChange={(value) => {
            setStartDate(value?.[0]?.format("YYYY-MM-DD") ?? "");
            setEndDate(value?.[1]?.format("YYYY-MM-DD") ?? "");
          }}
        />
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
          onChange: (nextPage) => {
            void load(nextPage, pageSize, filters);
          },
        }}
      />
    </div>
  );
}
