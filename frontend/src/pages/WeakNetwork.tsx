import { useEffect, useState } from "react";
import { Alert, Button, Card, Descriptions, Input, Select, Space, Table, Tag, Typography } from "antd";
import { startWeakNetwork, weakNetworkOptions, weakNetworkRuns, type AutomationRun } from "../businessAutomationApi";

const statusNames = { queued: "排队中", running: "执行中", completed: "通过", failed: "失败", pending: "待执行", passed: "通过" };
const showError = (error: unknown) => error instanceof Error ? error.message : "请求失败";

export default function WeakNetworkPage() {
  const [title, setTitle] = useState("");
  const [casePage, setCasePage] = useState(1);
  const [options, setOptions] = useState<Awaited<ReturnType<typeof weakNetworkOptions>>>();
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

  useEffect(() => {
    const controller = new AbortController();
    weakNetworkOptions(title, casePage, controller.signal).then(data => {
      setOptions(data);
      setOptionsError("");
    }).catch(error => {
      if (!controller.signal.aborted) setOptionsError(showError(error));
    });
    return () => controller.abort();
  }, [title, casePage]);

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
        {optionsError && <Alert type="error" message={optionsError} />}
        {submitError && <Alert type="error" message={submitError} />}
        <Space wrap>
          <Input.Search aria-label="搜索自动化用例" placeholder="搜索自动化用例" maxLength={80}
            onSearch={value => { setCaseId(undefined); setCasePage(1); setTitle(value); }} />
          <Select aria-label="自动化用例" placeholder="选择自动化用例" value={caseId} onChange={setCaseId}
            style={{ width: 260 }} options={options?.cases.map(item => ({ value: item.id, label: item.title }))} />
          <Button disabled={casePage === 1} onClick={() => { setCaseId(undefined); setCasePage(casePage - 1); }}>上一批</Button>
          <Button disabled={!options?.has_more} onClick={() => { setCaseId(undefined); setCasePage(casePage + 1); }}>下一批</Button>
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
