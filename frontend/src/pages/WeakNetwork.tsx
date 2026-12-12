import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Descriptions, Select, Space, Spin, Table, Tag, Typography, theme } from "antd";
import { startWeakNetwork, weakNetworkOptions, weakNetworkRuns, type AutomationRun } from "../businessAutomationApi";

const statusNames = { queued: "排队中", running: "执行中", completed: "通过", failed: "失败", pending: "待执行", passed: "通过" };
const showError = (error: unknown) => error instanceof Error ? error.message : "请求失败";
type CaseOptions = Awaited<ReturnType<typeof weakNetworkOptions>> & { page: number };

export default function WeakNetworkPage() {
  const { token } = theme.useToken();
  const [options, setOptions] = useState<CaseOptions>();
  const [optionsLoading, setOptionsLoading] = useState(true);
  const optionsRequest = useRef<AbortController>();
  const [caseId, setCaseId] = useState<number>();
  const [profileId, setProfileId] = useState<string>();
  const [history, setHistory] = useState<{ items: AutomationRun[]; total: number }>({ items: [], total: 0 });
  const [page, setPage] = useState(1);
  const [refresh, setRefresh] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [optionsError, setOptionsError] = useState("");
  const [historyError, setHistoryError] = useState("");
  const [submitError, setSubmitError] = useState("");
  const profile = options?.profiles.find(item => item.id === profileId);

  const loadCases = useCallback(async (casePage: number) => {
    if (optionsRequest.current) return;
    const controller = new AbortController();
    optionsRequest.current = controller;
    setOptionsLoading(true);
    setOptionsError("");
    try {
      const data = await weakNetworkOptions("", casePage, controller.signal);
      if (controller.signal.aborted) return;
      setOptions(previous => {
        if (!previous || casePage === 1) return { ...data, page: casePage };
        const existing = new Set(previous.cases.map(item => item.id));
        return {
          ...data,
          page: casePage,
          cases: [...previous.cases, ...data.cases.filter(item => !existing.has(item.id))],
        };
      });
    } catch (error) {
      if (!controller.signal.aborted) setOptionsError(showError(error));
    } finally {
      if (!controller.signal.aborted) {
        optionsRequest.current = undefined;
        setOptionsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadCases(1);
    return () => {
      optionsRequest.current?.abort();
      optionsRequest.current = undefined;
    };
  }, [loadCases]);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const data = await weakNetworkRuns(page, controller.signal);
        if (controller.signal.aborted) return;
        setHistory(data);
        setHistoryError("");
      } catch (error) {
        if (!controller.signal.aborted) setHistoryError(showError(error));
      }
      if (!controller.signal.aborted) timer = setTimeout(load, 3000);
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [page, refresh]);

  async function submit() {
    if (!caseId || !profileId) return;
    setSubmitting(true);
    setSubmitError("");
    try {
      await startWeakNetwork(caseId, profileId);
      setPage(1);
      setRefresh(value => value + 1);
    } catch (error) {
      setSubmitError(showError(error));
    } finally {
      setSubmitting(false);
    }
  }

  return <Space direction="vertical" size="large" style={{ width: "100%" }}>
    <Typography.Title level={3}>弱网测试</Typography.Title>
    <Card title="发起测试">
      <Space direction="vertical" style={{ width: "100%" }}>
        {optionsError && <Alert type="error" message={optionsError}
          action={<Button size="small" onClick={() => void loadCases((options?.page ?? 0) + 1)}>重试</Button>} />}
        {submitError && <Alert type="error" message={submitError} />}
        <Space wrap>
          <Select aria-label="自动化用例" placeholder="选择自动化用例" value={caseId} onChange={setCaseId}
            style={{ width: 260 }} listHeight={token.controlHeight * 5} loading={optionsLoading}
            options={options?.cases.map(item => ({ value: item.id, label: item.title }))}
            notFoundContent={optionsLoading ? <Spin size="small" /> : "暂无自动化用例"}
            onPopupScroll={({ currentTarget }) => {
              const { scrollHeight, scrollTop, clientHeight } = currentTarget;
              if (options?.has_more && !optionsLoading && scrollHeight - scrollTop - clientHeight <= token.controlHeight) {
                void loadCases(options.page + 1);
              }
            }} />
          <Select aria-label="弱网环境" placeholder="选择弱网环境" value={profileId} onChange={setProfileId}
            style={{ width: 180 }} options={options?.profiles.map(item => ({ value: item.id, label: item.label }))} />
          <Button type="primary" disabled={!caseId || !profileId} loading={submitting} onClick={submit}>开始测试</Button>
        </Space>
        {profile && <Descriptions size="small" items={[
          { key: "delay", label: "额外延迟", children: `${profile.delay_ms} ms` },
          { key: "upload", label: "上行", children: `${profile.upload_kbit} kbit/s` },
          { key: "download", label: "下行", children: `${profile.download_kbit} kbit/s` },
          { key: "loss", label: "上行随机丢包", children: `${profile.loss_pct}%` },
        ]} />}
      </Space>
    </Card>
    <Card title="运行报告">
      {historyError && <Alert type="error" message={historyError} />}
      <Table rowKey="id" dataSource={history.items}
        pagination={{ current: page, total: history.total, pageSize: 20, showSizeChanger: false, onChange: setPage }}
        expandable={{ expandedRowRender: run => <>
          {run.error && <Alert type="error" message={run.error} />}
          <Table rowKey="index" size="small" pagination={false} dataSource={run.steps} columns={[
            { title: "步骤", dataIndex: "name" },
            { title: "状态", render: (_, step) => statusNames[step.status] },
            { title: "详情", dataIndex: "detail" },
          ]} />
        </> }}
        columns={[
          { title: "用例", dataIndex: "title" },
          { title: "环境", render: (_, run) => options?.profiles.find(item => item.id === run.network_profile)?.label ?? run.network_profile },
          { title: "状态", render: (_, run) => <Tag color={run.status === "failed" ? "red" : run.status === "completed" ? "green" : "blue"}>{statusNames[run.status]}</Tag> },
          { title: "创建时间", render: (_, run) => run.created_at.replace("T", " ").slice(0, 19) },
          { title: "报告", render: (_, run) => run.finished_at && <Button type="link"
            href={`/api/business-automation/weak-network/runs/${run.id}/report`}>下载 HTML</Button> },
        ]}
      />
    </Card>
  </Space>;
}
