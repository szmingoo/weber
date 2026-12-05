import { useCallback, useEffect, useState } from "react";
import { Alert, App, Button, Descriptions, Drawer, Dropdown, Empty, Form, Grid, Image, Input, Modal, Pagination, Select, Space, Spin, Table, Tag } from "antd";
import {
  CodeOutlined, DeleteOutlined, EditOutlined, EllipsisOutlined, FileTextOutlined, PlayCircleOutlined, ReloadOutlined, SearchOutlined, VideoCameraOutlined,
} from "@ant-design/icons";
import {
  automationCase,
  automationCaseRuns,
  automationCases,
  automationRun,
  automationScreenshot,
  deleteAutomationCase,
  recordAutomationCase,
  recordNewAutomationCase,
  renameAutomationCase,
  replayAutomationCase,
  updateAutomationScript,
  type AutomationCase,
  type AutomationRun,
  type AutomationStatus,
  type AutomationStepStatus,
  type RecordStatus,
} from "../businessAutomationApi";
import BusinessAutomationRecorder, { recordingUrl } from "./BusinessAutomationRecorder";
import "./BusinessAutomation.css";

const RECORD: Record<RecordStatus, { label: string; color: string }> = {
  idle: { label: "未录制", color: "default" },
  recording: { label: "录制中", color: "processing" },
  recorded: { label: "已录制", color: "success" },
  failed: { label: "录制失败", color: "error" },
};
const RUN: Record<AutomationStatus, { label: string; color: string }> = {
  queued: { label: "排队中", color: "default" },
  running: { label: "回放中", color: "processing" },
  completed: { label: "成功", color: "success" },
  failed: { label: "失败", color: "error" },
};
const STEP: Record<AutomationStepStatus, { label: string; color: string }> = {
  pending: { label: "等待", color: "default" },
  running: { label: "执行中", color: "processing" },
  passed: { label: "成功", color: "success" },
  failed: { label: "失败", color: "error" },
};
const PAGE_SIZE = 20;
const stamp = (value: string) => value.replace("T", " ").split(".")[0];
const active = (status?: AutomationStatus) => status === "queued" || status === "running";
const titleRules = [{ required: true, whitespace: true, message: "请输入任务名称" }, { max: 80, message: "任务名称不能超过 80 个字" }];

function ReplayStatus({ status }: { status?: AutomationStatus }) {
  const run = status ? RUN[status] : undefined;
  return <Tag color={run?.color}>{run?.label ?? "未回放"}</Tag>;
}

function ReplayReport({ run }: { run: AutomationRun }) {
  return <div className="automation-report">
    <Descriptions bordered column={1} size="small">
      <Descriptions.Item label="执行时名称">{run.title}</Descriptions.Item>
      <Descriptions.Item label="回放状态"><ReplayStatus status={run.status} /></Descriptions.Item>
      <Descriptions.Item label="执行时间">{stamp(run.started_at || run.created_at)}</Descriptions.Item>
    </Descriptions>
    {run.error ? <Alert type="error" showIcon message={run.error} /> : null}
    <section className="automation-report-section">
      <h3>执行明细</h3>
      <Table
        size="small"
        pagination={false}
        rowKey="index"
        dataSource={run.steps}
        scroll={{ x: 480 }}
        locale={{ emptyText: "暂无执行明细" }}
        columns={[
          { title: "序号", dataIndex: "index", width: 64 },
          { title: "操作", dataIndex: "name" },
          { title: "结果", dataIndex: "status", width: 88, render: (value: AutomationStepStatus) => <Tag color={STEP[value].color}>{STEP[value].label}</Tag> },
          { title: "详情", dataIndex: "detail" },
        ]}
      />
    </section>
    {run.screenshot_version > 0 ? <section className="automation-report-section">
      <h3>结果截图</h3>
      <Image className="automation-report-image" alt="回放结束时的页面截图" src={automationScreenshot(run.id, run.screenshot_version)} />
    </section> : null}
  </div>;
}

export default function BusinessAutomationPage() {
  const { message, modal } = App.useApp();
  const compact = Grid.useBreakpoint().md === false;
  const [recordForm] = Form.useForm<{ title?: string; url: string }>();
  const [renameForm] = Form.useForm<{ title: string }>();
  const [items, setItems] = useState<AutomationCase[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [keyword, setKeyword] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<RecordStatus>();
  const [listVersion, setListVersion] = useState(0);
  const [listError, setListError] = useState("");
  const [loading, setLoading] = useState(true);
  const [recordingId, setRecordingId] = useState<number | null>(null);
  const [replayActive, setReplayActive] = useState(false);
  const [starting, setStarting] = useState(false);
  const [setup, setSetup] = useState<{ item?: AutomationCase } | null>(null);
  const [setupError, setSetupError] = useState("");
  const [recording, setRecording] = useState<{ item: AutomationCase; url: string } | null>(null);
  const [renameItem, setRenameItem] = useState<AutomationCase | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [replayingId, setReplayingId] = useState<number>();
  const [reportItem, setReportItem] = useState<AutomationCase | null>(null);
  const [runs, setRuns] = useState<AutomationRun[]>([]);
  const [runId, setRunId] = useState<number>();
  const [reportLoading, setReportLoading] = useState(false);
  const [reportError, setReportError] = useState("");
  const [reportVersion, setReportVersion] = useState(0);
  const [scriptItem, setScriptItem] = useState<AutomationCase | null>(null);
  const [editingScript, setEditingScript] = useState(false);
  const [script, setScript] = useState("");
  const [scriptError, setScriptError] = useState("");
  const [savingScript, setSavingScript] = useState(false);

  const refresh = useCallback(() => setListVersion(value => value + 1), []);
  const applySearch = useCallback((text: string) => {
    const next = text.trim();
    if (next === query) return;
    setQuery(next);
    setPage(1);
  }, [query]);
  useEffect(() => {
    const timer = window.setTimeout(() => applySearch(keyword), 250);
    return () => window.clearTimeout(timer);
  }, [applySearch, keyword]);

  useEffect(() => {
    let cancelled = false;
    let timer: number;
    setLoading(true);
    const load = async (keepPolling = false) => {
      try {
        const result = await automationCases(page, query, filter);
        if (cancelled) return;
        const lastPage = Math.max(1, Math.ceil(result.total / PAGE_SIZE));
        if (page > lastPage) {
          setPage(lastPage);
          return;
        }
        setItems(result.items);
        setTotal(result.total);
        setRecordingId(result.recording_id ?? null);
        setReplayActive(!!result.replay_active);
        setListError("");
        if (result.replay_active || result.recording_id != null) {
          timer = window.setTimeout(() => void load(true), 2000);
        }
      } catch (reason) {
        if (cancelled) return;
        setListError((reason as Error).message);
        if (keepPolling) timer = window.setTimeout(() => void load(true), 4000);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void load();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [page, query, filter, listVersion]);

  const openSetup = (item?: AutomationCase) => {
    setSetup({ item });
    setSetupError("");
    recordForm.setFieldsValue({ title: item?.title || "", url: recordingUrl(item?.start_url || "") || window.location.origin });
  };

  const startRecording = async ({ title, url }: { title?: string; url: string }) => {
    if (!setup || starting) return;
    const target = recordingUrl(url);
    const name = title?.trim() || "";
    if (!target || (!setup.item && !name)) return;
    setStarting(true);
    setSetupError("");
    try {
      const started = setup.item ? await recordAutomationCase(setup.item.id, target) : await recordNewAutomationCase(name, target);
      setRecordingId(started.id);
      setRecording({ item: started, url: target });
      setSetup(null);
    } catch (reason) {
      setSetupError((reason as Error).message);
    } finally {
      refresh();
      setStarting(false);
    }
  };

  const resumeRecording = async (id: number) => {
    setStarting(true);
    try {
      const item = await automationCase(id);
      if (item.record_status !== "recording") {
        message.info("录制已结束，请查看历史记录");
        refresh();
        return;
      }
      setRecording({ item, url: item.start_url || "" });
    } catch (reason) {
      message.error((reason as Error).message);
      refresh();
    } finally {
      setStarting(false);
    }
  };

  const closeRecording = () => {
    setRecording(null);
    refresh();
  };

  const showSavedRecording = (saved: AutomationCase) => {
    if (recording?.item.is_draft) {
      setKeyword("");
      setQuery("");
      setFilter(undefined);
      setPage(1);
    } else if (!items.some(item => item.id === saved.id) || (filter !== undefined && filter !== saved.record_status)) {
      setKeyword(saved.title);
      setQuery(saved.title);
      setFilter(undefined);
      setPage(1);
    }
    setItems(current => current.map(item => item.id === saved.id ? saved : item));
    setRecordingId(null);
    closeRecording();
  };

  const openReport = (item: AutomationCase, run?: AutomationRun) => {
    setReportItem(item);
    setRuns(run ? [run] : []);
    setRunId(run?.id);
    setReportError("");
    setReportLoading(true);
    setReportVersion(value => value + 1);
  };

  useEffect(() => {
    if (!reportItem) return;
    let cancelled = false;
    setReportLoading(true);
    setReportError("");
    void automationCaseRuns(reportItem.id).then(history => {
      if (cancelled) return;
      setRuns(previous => {
        const byId = new Map(history.items.map(run => [run.id, run]));
        return [...history.items, ...previous.filter(run => !byId.has(run.id))];
      });
      setRunId(id => id ?? history.items[0]?.id);
    }).catch((reason: Error) => {
      if (!cancelled) setReportError(reason.message);
    }).finally(() => {
      if (!cancelled) setReportLoading(false);
    });
    return () => { cancelled = true; };
  }, [reportItem, reportVersion]);

  const pollingRunId = runs.find(run => active(run.status))?.id;
  useEffect(() => {
    if (!reportItem || pollingRunId === undefined) return;
    let cancelled = false;
    let timer: number;
    const poll = async () => {
      try {
        const run = await automationRun(pollingRunId);
        if (cancelled) return;
        setRuns(previous => previous.map(item => item.id === run.id ? run : item));
        if (active(run.status)) timer = window.setTimeout(() => void poll(), 1000);
        else refresh();
      } catch {
        if (!cancelled) timer = window.setTimeout(() => void poll(), 4000);
      }
    };
    timer = window.setTimeout(() => void poll(), 1000);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [pollingRunId, refresh, reportItem]);

  const replay = async (item: AutomationCase) => {
    setReplayingId(item.id);
    try {
      const run = await replayAutomationCase(item.id);
      setReplayActive(active(run.status));
      openReport(item, run);
    } catch (reason) {
      message.error((reason as Error).message);
    } finally {
      setReplayingId(undefined);
      refresh();
    }
  };

  const saveName = async ({ title }: { title: string }) => {
    if (!renameItem) return;
    setRenaming(true);
    try {
      await renameAutomationCase(renameItem.id, title.trim());
      setRenameItem(null);
      refresh();
      message.success("名称已更新");
    } catch (reason) {
      message.error((reason as Error).message);
    } finally {
      setRenaming(false);
    }
  };

  const remove = (item: AutomationCase) => {
    modal.confirm({
      title: "删除这条历史记录？",
      content: <>「{item.title}」的脚本和回放报告将一并删除。</>,
      okText: "删除",
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          await deleteAutomationCase(item.id);
          refresh();
          message.success("记录已删除");
        } catch (reason) {
          message.error((reason as Error).message);
          refresh();
          throw reason;
        }
      },
    });
  };

  const openScript = (item: AutomationCase) => {
    setScriptItem(item);
    setScript(item.script);
    setEditingScript(!item.script);
    setScriptError("");
  };
  const scriptLocked = !!scriptItem && (recordingId === scriptItem.id || items.some(item => item.id === scriptItem.id && active(item.latest_run?.status)));
  const discardScript = () => {
    if (savingScript) return;
    if (editingScript && script !== scriptItem?.script) {
      modal.confirm({ title: "放弃未保存的脚本修改？", okText: "放弃修改", onOk: () => setScriptItem(null) });
    } else setScriptItem(null);
  };
  const saveScript = async () => {
    if (!scriptItem || scriptLocked) return;
    setSavingScript(true);
    setScriptError("");
    try {
      const updated = await updateAutomationScript(scriptItem.id, script);
      setScriptItem(updated);
      setScript(updated.script);
      setEditingScript(false);
      refresh();
      message.success("脚本已保存");
    } catch (reason) {
      setScriptError((reason as Error).message);
    } finally {
      setSavingScript(false);
    }
  };

  const renderActions = (item: AutomationCase) => {
    const isRecording = item.record_status === "recording";
    const isRunning = active(item.latest_run?.status);
    const anotherRecording = recordingId !== null && recordingId !== item.id;
    return <Space className="automation-actions" wrap={compact} size={compact ? 4 : 8}>
      {isRecording ? <Button size="small" icon={<VideoCameraOutlined />} loading={starting} onClick={() => void resumeRecording(item.id)}>继续录制</Button>
        : item.script ? <Button size="small" aria-label={`回放 · ${item.title}`} icon={<PlayCircleOutlined />} loading={replayingId === item.id}
          disabled={replayActive || replayingId !== undefined} onClick={() => void replay(item)}>回放</Button>
        : <Button size="small" icon={<VideoCameraOutlined />} disabled={anotherRecording || starting} onClick={() => openSetup(item)}>录制</Button>}
      <Button type="link" size="small" aria-label={`查看报告 · ${item.title}`} disabled={!item.latest_run} onClick={() => openReport(item)}>查看报告</Button>
      <Button type="link" size="small" aria-label={`${item.script || isRecording ? "查看脚本" : "编辑脚本"} · ${item.title}`}
        onClick={() => openScript(item)}>{item.script || isRecording ? "查看脚本" : "编辑脚本"}</Button>
      <Dropdown trigger={["click"]} menu={{
        items: [
          ...(item.script ? [{ key: "record", label: "重新录制", icon: <VideoCameraOutlined />, disabled: isRecording || isRunning || anotherRecording || starting }] : []),
          { key: "rename", label: "更名", icon: <EditOutlined />, disabled: isRecording },
          { type: "divider" },
          { key: "delete", label: "删除", icon: <DeleteOutlined />, danger: true, disabled: isRecording || isRunning || replayingId === item.id },
        ],
        onClick: ({ key }) => {
          if (key === "record") openSetup(item);
          else if (key === "rename") {
            renameForm.setFieldsValue({ title: item.title });
            setRenameItem(item);
          } else if (key === "delete") remove(item);
        },
      }}>
        <Button type="text" size="small" aria-label={`更多操作 · ${item.title}`} icon={<EllipsisOutlined />} />
      </Dropdown>
    </Space>;
  };

  const selectedRun = runs.find(run => run.id === runId);
  const emptyRecords = <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
    description={listError ? "无法加载记录" : query || filter ? "没有匹配的记录" : "暂无已保存的录制"} />;

  return <div className="page-card automation-page">
    <header className="automation-heading">
      <div className="automation-heading-title"><h2>测试列表</h2><span>{total} 条</span></div>
      {recordingId === null
        ? <Button type="primary" icon={<VideoCameraOutlined />} onClick={() => openSetup()}>新建录制</Button>
        : <Button type="primary" icon={<VideoCameraOutlined />} loading={starting} onClick={() => void resumeRecording(recordingId)}>继续录制</Button>}
    </header>
    <div className="automation-filters">
      <div className="automation-filter-fields">
        <Input allowClear aria-label="搜索任务名称" prefix={<SearchOutlined />} maxLength={80} placeholder="搜索任务名称" value={keyword}
          onChange={event => {
            setKeyword(event.target.value);
            if (!event.target.value) applySearch("");
          }}
          onPressEnter={() => applySearch(keyword)} />
        <Select<RecordStatus> allowClear aria-label="筛选录制状态" placeholder="全部录制状态" value={filter}
          options={Object.entries(RECORD).filter(([value]) => value !== "idle").map(([value, status]) => ({ value, label: status.label }))}
          onChange={value => { setFilter(value); setPage(1); }} />
      </div>
      <Button icon={<ReloadOutlined />} aria-label="刷新测试列表" title="刷新测试列表" onClick={refresh} />
    </div>
    {listError ? <Alert className="automation-list-error" type="error" showIcon message="测试列表加载失败" description={listError} /> : null}
    {compact ? <Spin spinning={loading}>
      {items.length > 0 ? <ul className="automation-mobile-list">
        {items.map(item => <li key={item.id}>
          <div className="automation-mobile-title">
            <strong className="automation-case-title">{item.title}</strong>
            <Tag color={RECORD[item.record_status].color} title={item.record_error || undefined}>{RECORD[item.record_status].label}</Tag>
          </div>
          <div className="automation-mobile-meta">
            <span>回放状态 <ReplayStatus status={item.latest_run?.status} /></span>
            <time className="automation-muted" dateTime={item.updated_at}>{stamp(item.updated_at)}</time>
          </div>
          {renderActions(item)}
        </li>)}
      </ul> : emptyRecords}
      {total > PAGE_SIZE ? <Pagination simple current={page} total={total} pageSize={PAGE_SIZE} onChange={setPage} /> : null}
    </Spin> : <Table<AutomationCase>
      rowKey="id"
      loading={loading}
      dataSource={items}
      scroll={{ x: 810 }}
      pagination={{ current: page, pageSize: PAGE_SIZE, total, onChange: setPage, hideOnSinglePage: true, showSizeChanger: false }}
      locale={{ emptyText: emptyRecords }}
      columns={[
        { title: "任务名称", dataIndex: "title", render: (title: string) => <strong className="automation-case-title">{title}</strong> },
        { title: "录制状态", dataIndex: "record_status", width: 120, render: (status: RecordStatus, item) =>
          <Tag color={RECORD[status].color} title={item.record_error || undefined}>{RECORD[status].label}</Tag> },
        { title: "回放状态", dataIndex: "latest_run", width: 118, render: (run: AutomationCase["latest_run"]) =>
          <ReplayStatus status={run?.status} /> },
        { title: "更新时间", dataIndex: "updated_at", width: 176, render: (value: string) => <time className="automation-muted" dateTime={value}>{stamp(value)}</time> },
        { title: "操作", key: "actions", width: 282, render: (_value, item) => renderActions(item) },
      ]}
    />}

    <Modal title={setup?.item ? `录制 · ${setup.item.title}` : "新建录制"} open={setup !== null}
      okText="开始录制" confirmLoading={starting} closable={!starting} maskClosable={!starting}
      onOk={() => recordForm.submit()} onCancel={() => { if (!starting) setSetup(null); }}>
      <Form form={recordForm} layout="vertical" disabled={starting} onFinish={startRecording}>
        {!setup?.item ? <Form.Item label="任务名称" name="title" rules={titleRules}>
          <Input maxLength={80} placeholder="例如，登录后查看订单列表" />
        </Form.Item> : null}
        <Form.Item label="起始网址" name="url" rules={[{
          validator: (_rule, value: string) => recordingUrl(value || "") ? Promise.resolve() : Promise.reject(new Error("请输入有效的 HTTP 或 HTTPS 网址")),
        }]}>
          <Input placeholder="https://example.com" />
        </Form.Item>
        {setupError ? <Alert type="error" message={setupError} showIcon /> : null}
      </Form>
    </Modal>

    <Modal title="更名" open={renameItem !== null} okText="保存名称" confirmLoading={renaming} closable={!renaming}
      onOk={() => renameForm.submit()} onCancel={() => { if (!renaming) setRenameItem(null); }}>
      <Form form={renameForm} layout="vertical" disabled={renaming} onFinish={saveName}>
        <Form.Item label="任务名称" name="title" rules={titleRules}><Input maxLength={80} /></Form.Item>
      </Form>
    </Modal>

    {recording ? <BusinessAutomationRecorder key={recording.item.id} item={recording.item} startUrl={recording.url}
      onClose={closeRecording} onSaved={showSavedRecording} /> : null}

    <Drawer
      title={<Space><CodeOutlined /><span className="automation-dialog-title">脚本 · {scriptItem?.title}</span></Space>}
      open={scriptItem !== null} width="min(860px, 100vw)" destroyOnClose onClose={discardScript}
      extra={editingScript && !scriptLocked
        ? <Space><Button disabled={savingScript} onClick={() => { setScript(scriptItem?.script || ""); setScriptError(""); setEditingScript(false); }}>取消编辑</Button>
          <Button type="primary" loading={savingScript} disabled={!script.trim() || script.trim() === scriptItem?.script.trim()} onClick={() => void saveScript()}>保存脚本</Button></Space>
        : <Button icon={<EditOutlined />} disabled={scriptLocked} onClick={() => setEditingScript(true)}>编辑脚本</Button>}
    >
      {scriptLocked ? <Alert className="automation-drawer-alert" type="info" showIcon message="当前任务执行中，结束后即可编辑脚本" /> : null}
      {scriptError ? <Alert className="automation-drawer-alert" type="error" showIcon message={scriptError} /> : null}
      {script || (editingScript && !scriptLocked) ? <Input.TextArea className="automation-script-editor" aria-label="Playwright 脚本"
        value={script} onChange={event => setScript(event.target.value)} autoSize={{ minRows: 18, maxRows: 29 }} spellCheck={false}
        readOnly={!editingScript || scriptLocked || savingScript} placeholder="粘贴包含 replay(page) 函数的 Playwright 脚本" />
        : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无脚本" />}
    </Drawer>

    <Drawer
      title={<Space><FileTextOutlined /><span className="automation-dialog-title">回放报告 · {reportItem?.title}</span></Space>}
      open={reportItem !== null} width="min(860px, 100vw)" destroyOnClose
      onClose={() => { setReportItem(null); setRunId(undefined); setRuns([]); }}
    >
      {reportError ? <Alert className="automation-drawer-alert" type="error" showIcon message={reportError}
        action={<Button size="small" onClick={() => setReportVersion(value => value + 1)}>重试</Button>} /> : null}
      <Spin spinning={reportLoading}>
        {runs.length > 0 ? <div className="automation-report-picker">
          <label htmlFor="automation-report-run">回放记录</label>
          <Select id="automation-report-run" aria-label="回放记录" value={runId} onChange={setRunId}
            options={runs.map(run => ({ value: run.id, label: `${stamp(run.created_at)} · ${RUN[run.status].label}` }))} />
        </div> : null}
        {selectedRun ? <ReplayReport run={selectedRun} /> : !reportLoading && !reportError
          ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无回放报告" /> : null}
      </Spin>
    </Drawer>
  </div>;
}
