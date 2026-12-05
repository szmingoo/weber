import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Alert, Button, Collapse, Drawer, Empty, Form, Input, Modal, Popconfirm, Select, Space, Spin, Switch, Tabs, Tag, Tooltip, Tree, Typography, message } from "antd";
import type { DataNode } from "antd/es/tree";
import { DeleteOutlined, EditOutlined, FileDoneOutlined, FolderOutlined, HolderOutlined, PlayCircleOutlined, PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { cancelIntegrationRun, deleteIntegrationScenario, fetchApiCases, fetchIntegrationRun, fetchIntegrationRuns, fetchIntegrationScenario, fetchIntegrationScenarios, saveIntegrationScenario, startIntegrationRun } from "../api";
import IntegrationCaseSelector, { type SelectedScenarioCase } from "../components/IntegrationCaseSelector";
import { HTTP_METHOD_COLOR, type ApiTestCase, type IntegrationRun, type IntegrationRunSummary, type IntegrationScenario, type IntegrationScenarioInput, type IntegrationScenarioSummary, type IntegrationStatus, type ScenarioStep } from "../types";
import { RequestTester } from "./ApiTest";
import "./IntegrationTest.css";

const STATUS: Record<IntegrationStatus, { text: string; color: string }> = {
  queued: { text: "排队中", color: "default" }, running: { text: "运行中", color: "processing" },
  passed: { text: "通过", color: "success" }, failed: { text: "失败", color: "error" }, cancelled: { text: "已停止", color: "warning" }, skipped: { text: "已跳过", color: "default" },
};
const activeRun = (run: IntegrationRunSummary | null) => !!run && ["queued", "running"].includes(run.status);
const formatTime = (value: string) => value.replace("T", " ").split(".")[0];
const json = (value: unknown) => JSON.stringify(value, null, 2);
const inputFor = (scene: IntegrationScenario): IntegrationScenarioInput => ({ name: scene.name, description: scene.description, group_name: scene.group_name, priority: scene.priority, variables: scene.variables, steps: scene.steps.map(({ id, case_id, enabled }) => ({ id, case_id, enabled })), version: scene.version });

function Report({ run }: { run: IntegrationRun }) {
  return <div className="integration-report">
    <div className="integration-report-overview"><Space wrap><Tag color={STATUS[run.status].color}>{STATUS[run.status].text}</Tag><strong>运行 #{run.id}</strong><span>{formatTime(run.created_at)}</span></Space>
      <span>共 {run.total} 步 · 通过 {run.passed} · 失败 {run.failed}</span></div>
    {run.error ? <Alert type="error" message={run.error} showIcon /> : null}
    {run.cancel_requested && activeRun(run) ? <Alert type="info" message="已请求停止；等待中的前置操作将停止，正在执行的请求或 SQL 结束后不再执行后续步骤" /> : null}
    {!run.results.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={activeRun(run) ? "等待步骤执行结果…" : "暂无步骤结果"} /> : <Collapse items={run.results.map((item, index) => ({
      key: item.id,
      label: <Space wrap><span>{index + 1}.</span><Tag color={STATUS[item.status].color}>{STATUS[item.status].text}</Tag><span>{item.case_name}</span><Typography.Text type="secondary">{item.interface_name}</Typography.Text></Space>,
      extra: item.elapsed_ms != null ? `${item.elapsed_ms} ms` : undefined,
      children: <div className="integration-result-detail">
        {item.error ? <Alert type={item.status === "skipped" ? "info" : "error"} message={item.error} /> : null}
        {item.pre_operation_results?.length ? <><strong>前置操作</strong>{item.pre_operation_results.map((operation) => <div className="integration-operation-result" key={operation.id}>
          <Tag color={operation.passed === true ? "success" : operation.passed === false ? "error" : "default"}>{operation.type === "wait" ? "等待时间" : "数据库操作"}</Tag>
          <span>{operation.name} {operation.detail}</span>{operation.database_result ? <pre>{json(operation.database_result)}</pre> : null}
        </div>)}</> : null}
        {item.request ? <><strong>实际请求</strong><pre>{json(item.request)}</pre></> : null}
        {item.status_code != null ? <strong>响应 · HTTP {item.status_code}{item.truncated ? "（响应已截断）" : ""}</strong> : null}
        {item.body != null ? <pre>{item.body || "（空响应）"}</pre> : null}
        {item.post_operation_results?.length ? <><strong>后置操作</strong>{item.post_operation_results.map((operation) => <div className="integration-operation-result" key={operation.id}>
          <Tag color={operation.passed === true ? "success" : operation.passed === false ? "error" : "default"}>{operation.type === "extract" ? "提取变量" : operation.type === "database" ? "数据库操作" : "断言"}</Tag>
          <span>{operation.name} {operation.detail}</span>{operation.database_result ? <pre>{json(operation.database_result)}</pre> : null}
        </div>)}</> : null}
        {item.variables && Object.keys(item.variables).length ? <><strong>提取的变量</strong><pre>{json(item.variables)}</pre></> : null}
      </div>,
    }))} />}
  </div>;
}

export default function IntegrationTestPage() {
  const [items, setItems] = useState<IntegrationScenarioSummary[]>([]);
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<number>();
  const [scene, setScene] = useState<IntegrationScenario | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingList, setLoadingList] = useState(false);
  const [error, setError] = useState("");
  const [listError, setListError] = useState("");
  const [saving, setSaving] = useState(false);
  const [selector, setSelector] = useState(false);
  const [metadataOpen, setMetadataOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [form] = Form.useForm();
  const [variablesOpen, setVariablesOpen] = useState(false);
  const [variablesText, setVariablesText] = useState("{}");
  const [tab, setTab] = useState("steps");
  const [history, setHistory] = useState<IntegrationRunSummary[]>([]);
  const [runId, setRunId] = useState<number>();
  const [run, setRun] = useState<IntegrationRun | null>(null);
  const [runError, setRunError] = useState("");
  const [starting, setStarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [dragId, setDragId] = useState<string>();
  const [editingCase, setEditingCase] = useState<ApiTestCase>();
  const [editingStep, setEditingStep] = useState<ScenarioStep>();
  const detailSequence = useRef(0);

  const loadList = useCallback(async () => {
    setLoadingList(true);
    try { setItems(await fetchIntegrationScenarios()); setListError(""); }
    catch (failure) { setListError((failure as Error).message); }
    finally { setLoadingList(false); }
  }, []);
  useEffect(() => { void loadList(); }, [loadList]);
  useEffect(() => {
    const sequence = ++detailSequence.current;
    setScene(null); setRun(null); setRunId(undefined); setHistory([]); setError(""); setRunError(""); setTab("steps");
    if (selectedId == null) return;
    setLoading(true);
    void Promise.all([fetchIntegrationScenario(selectedId), fetchIntegrationRuns(selectedId)]).then(([data, runs]) => {
      if (sequence !== detailSequence.current) return;
      setScene(data); setHistory(runs); if (runs[0]) setRunId(runs[0].id);
    }).catch((failure: Error) => { if (sequence === detailSequence.current) setError(failure.message); })
      .finally(() => { if (sequence === detailSequence.current) setLoading(false); });
    return () => { detailSequence.current++; };
  }, [selectedId]);

  useEffect(() => {
    if (runId == null) return;
    let alive = true;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const result = await fetchIntegrationRun(runId);
        if (!alive) return;
        setRun(result); setRunError("");
        setHistory((previous) => [result, ...previous.filter((item) => item.id !== result.id)].sort((a, b) => b.id - a.id));
        if (activeRun(result)) timer = window.setTimeout(() => void poll(), 1200);
      } catch (failure) {
        if (!alive) return;
        setRunError((failure as Error).message);
        timer = window.setTimeout(() => void poll(), 4000);
      }
    };
    void poll();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [runId]);

  const tree = useMemo(() => {
    const root: DataNode[] = [];
    const groups = new Map<string, DataNode>();
    for (const item of items.filter((value) => `${value.name} ${value.group_name}`.toLowerCase().includes(query.toLowerCase()))) {
      let children = root;
      let path = "";
      for (const part of item.group_name.split("/").filter(Boolean)) {
        path += `/${part}`;
        let group = groups.get(path);
        if (!group) { group = { key: `group:${path}`, title: part, icon: <FolderOutlined />, selectable: false, children: [] }; groups.set(path, group); children.push(group); }
        children = group.children!;
      }
      children.push({ key: item.id, title: <span className="integration-tree-label" title={item.name}><span>{item.name}</span><small>{item.step_count}</small></span>, icon: <FileDoneOutlined />, isLeaf: true });
    }
    return root;
  }, [items, query]);
  const liveRun = history.find((item) => activeRun(item)) ?? null;
  const busy = saving || starting;

  const persist = async (payload: IntegrationScenarioInput) => {
    if (!scene) return;
    setSaving(true);
    try {
      const saved = await saveIntegrationScenario(payload, scene.id);
      setScene(saved); void loadList(); return saved;
    } catch (failure) { message.error((failure as Error).message); return undefined; }
    finally { setSaving(false); }
  };
  const openMetadata = (create: boolean) => {
    setCreating(create);
    form.setFieldsValue(create ? { name: "", group_name: "", description: "", priority: "P1" } : scene);
    setMetadataOpen(true);
  };
  const saveMetadata = async () => {
    const values = await form.validateFields();
    if (!creating) {
      if (scene && await persist({ ...inputFor(scene), ...values })) setMetadataOpen(false);
      return;
    }
    setSaving(true);
    try {
      const saved = await saveIntegrationScenario({ ...values, steps: [], variables: {} });
      await loadList(); setSelectedId(saved.id); setMetadataOpen(false); message.success("场景用例已创建");
    } catch (failure) { message.error((failure as Error).message); }
    finally { setSaving(false); }
  };
  const addCases = async (cases: SelectedScenarioCase[]) => {
    if (!scene) return;
    const steps = [...inputFor(scene).steps, ...cases.map(({ testCase }) => ({ id: crypto.randomUUID().replaceAll("-", ""), case_id: testCase.id, enabled: true }))];
    if (steps.length > 100) { message.error("一个场景最多支持 100 个步骤"); return; }
    if (await persist({ ...inputFor(scene), steps })) { setSelector(false); message.success(`已添加 ${cases.length} 个步骤`); }
  };
  const changeSteps = (steps: ScenarioStep[]) => { if (scene) void persist({ ...inputFor(scene), steps }); };
  const editSource = async (step: ScenarioStep) => {
    if (step.interface_id == null) return;
    try {
      const testCase = (await fetchApiCases(step.interface_id)).find((item) => item.id === step.case_id);
      if (!testCase) throw new Error("接口用例不存在，请刷新场景");
      setEditingStep(step); setEditingCase(testCase);
    } catch (failure) { message.error((failure as Error).message); }
  };
  const start = async () => {
    if (!scene) return;
    setStarting(true);
    try {
      const started = await startIntegrationRun(scene.id);
      setHistory((previous) => [started, ...previous]); setRun(null); setRunId(started.id); setTab("results");
    } catch (failure) { message.error((failure as Error).message); }
    finally { setStarting(false); }
  };
  const stop = async () => {
    if (!liveRun) return;
    setStopping(true);
    try { await cancelIntegrationRun(liveRun.id); setRunId(liveRun.id); setRun(await fetchIntegrationRun(liveRun.id)); }
    catch (failure) { message.error((failure as Error).message); }
    finally { setStopping(false); }
  };
  const remove = async () => {
    if (!scene) return;
    setSaving(true);
    try { await deleteIntegrationScenario(scene.id); setSelectedId(undefined); await loadList(); }
    catch (failure) { message.error((failure as Error).message); }
    finally { setSaving(false); }
  };
  return <div className="integration-page">
    <aside className="integration-scenes">
      <div className="integration-scenes-title"><strong>场景用例</strong><Tooltip title="新建场景用例"><Button type="primary" size="small" icon={<PlusOutlined />} aria-label="新建场景用例" onClick={() => openMetadata(true)} /></Tooltip></div>
      <Input.Search aria-label="搜索场景用例" placeholder="搜索场景或分组" value={query} allowClear onChange={(event) => setQuery(event.target.value)} />
      {listError ? <Alert type="error" message={listError} action={<Button size="small" onClick={() => void loadList()}>重试</Button>} /> : null}
      <Spin spinning={loadingList}><div className="integration-scene-tree">
        {tree.length ? <Tree key={query} blockNode showIcon defaultExpandAll treeData={tree} selectedKeys={selectedId == null ? [] : [selectedId]} onSelect={(keys) => { if (!busy && keys[0] != null) setSelectedId(Number(keys[0])); }} />
          : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={query ? "没有匹配的场景" : "暂无场景用例"}><Button type="link" onClick={() => openMetadata(true)}>新建场景用例</Button></Empty>}
      </div></Spin>
    </aside>
    <main className="integration-workspace">
      {loading ? <div className="integration-loading"><Spin /></div> : error ? <Alert type="error" message={error} /> : !scene ? <Empty className="integration-welcome" image={<FileDoneOutlined style={{ fontSize: 52 }} />} description="新建或选择一个场景用例，编排多个接口用例"><Button type="primary" icon={<PlusOutlined />} onClick={() => openMetadata(true)}>新建场景用例</Button></Empty> : <>
        <div className="integration-scene-heading"><div><Space wrap><Tag color="cyan">{scene.priority}</Tag><Typography.Title level={3}>{scene.name}</Typography.Title><Tooltip title="编辑场景信息"><Button type="text" size="small" icon={<EditOutlined />} disabled={busy} aria-label="编辑场景信息" onClick={() => openMetadata(false)} /></Tooltip></Space>
          <p>{scene.description || "暂无描述"}</p><small>{scene.group_name || "未分组"} · 更新于 {formatTime(scene.updated_at)}</small></div>
          <Space wrap><Button disabled={busy} onClick={() => { setVariablesText(json(scene.variables)); setVariablesOpen(true); }}>场景变量 ({Object.keys(scene.variables).length})</Button>
            {liveRun ? <Button danger loading={stopping} disabled={liveRun.cancel_requested} onClick={() => void stop()}>{liveRun.cancel_requested ? "正在停止" : "停止运行"}</Button> : <Button type="primary" icon={<PlayCircleOutlined />} loading={starting} disabled={saving || !scene.steps.some((step) => step.enabled)} onClick={() => void start()}>运行</Button>}
            <Popconfirm title="删除该场景用例？" description="接口下的原始用例会保留。" onConfirm={remove}><Button danger type="text" disabled={busy || !!liveRun} icon={<DeleteOutlined />} aria-label="删除场景" /></Popconfirm>
          </Space></div>
        <Tabs activeKey={tab} onChange={setTab} items={[{ key: "steps", label: `测试步骤 (${scene.steps.length})`, children: <>
          <div className="integration-step-toolbar"><span>按顺序执行，前一步提取的变量可通过 <code>{"{{变量名}}"}</code> 引用</span><Button size="small" icon={<ReloadOutlined />} disabled={busy} onClick={() => { void fetchIntegrationScenario(scene.id).then(setScene).catch((failure: Error) => message.error(failure.message)); }}>刷新用例</Button></div>
          <Spin spinning={saving}><div className="integration-step-list">
            {scene.steps.map((step, index) => <div key={step.id} className={`integration-step ${!step.enabled ? "is-disabled" : ""} ${step.missing ? "is-missing" : ""}`}
              onDragOver={(event) => { if (dragId && dragId !== step.id) event.preventDefault(); }} onDrop={(event) => { event.preventDefault(); if (!dragId || busy) return; const reordered = [...scene.steps]; const from = reordered.findIndex((item) => item.id === dragId); if (from < 0 || from === index) return; reordered.splice(index, 0, reordered.splice(from, 1)[0]); setDragId(undefined); changeSteps(reordered); }}>
              <Tooltip title="拖动调整顺序"><span className="integration-drag" draggable={!busy} onDragStart={() => setDragId(step.id)} onDragEnd={() => setDragId(undefined)}><HolderOutlined /></span></Tooltip>
              <span className="integration-step-index">{index + 1}</span><div className="integration-step-content"><Space wrap><strong>{step.case_name}</strong>{step.missing ? <Tag color="error">用例已失效</Tag> : <Tag color={HTTP_METHOD_COLOR[step.method]}>{step.method}</Tag>}<span className="integration-step-interface">{step.interface_name}</span></Space>
                <small title={step.url}>{step.url || "请移除此步骤，重新选择接口用例"}</small>
                {step.outputs.length ? <small>提取变量：{step.outputs.map((name) => <code key={name}>{`{{${name}}}`}</code>)}</small> : null}</div>
              <Space><Switch size="small" checked={step.enabled} disabled={busy} aria-label={`启用步骤${index + 1}`} onChange={(enabled) => changeSteps(scene.steps.map((item) => item.id === step.id ? { ...item, enabled } : item))} />
                <Tooltip title="编辑原始接口用例"><Button type="text" size="small" disabled={busy || step.missing} icon={<EditOutlined />} aria-label={`编辑步骤${index + 1}的接口用例`} onClick={() => void editSource(step)} /></Tooltip>
                <Popconfirm title="从场景移除此步骤？" onConfirm={() => changeSteps(scene.steps.filter((item) => item.id !== step.id))}><Button type="text" size="small" danger disabled={busy} icon={<DeleteOutlined />} aria-label={`移除步骤${index + 1}`} /></Popconfirm></Space>
            </div>)}
            <Button block type="dashed" size="large" className="integration-add-step" icon={<PlusOutlined />} disabled={busy} onClick={() => setSelector(true)}>添加步骤</Button>
          </div></Spin>
          <p className="integration-step-note">步骤复用接口用例的请求、断言及变量提取配置。拖动左侧手柄可调整顺序，步骤失败后跳过后续步骤。</p>
        </> }, { key: "results", label: "运行记录", children: <>
          {runError ? <Alert type="error" message={runError} /> : null}{run ? <Report run={run} /> : runId ? <Spin /> : null}
        </> }]} />
      </>}
    </main>
    <Modal open={metadataOpen} title={creating ? "新建场景用例" : "编辑场景信息"} onCancel={() => { if (!saving) setMetadataOpen(false); }} onOk={() => void saveMetadata().catch(() => undefined)} confirmLoading={saving} okText="保存" cancelText="取消" destroyOnClose>
      <Form form={form} layout="vertical"><Form.Item name="name" label="场景名称" rules={[{ required: true, whitespace: true, message: "请输入场景名称" }, { max: 128 }]}><Input aria-label="场景名称" placeholder="请输入场景用例名称" maxLength={128} /></Form.Item>
        <Form.Item name="group_name" label="分组"><Input aria-label="场景分组" placeholder="可选，使用 / 创建多级分组" maxLength={128} /></Form.Item>
        <Form.Item name="priority" label="优先级"><Select options={["P0", "P1", "P2", "P3"].map((value) => ({ value, label: value }))} /></Form.Item>
        <Form.Item name="description" label="描述"><Input.TextArea aria-label="场景描述" rows={3} maxLength={2000} /></Form.Item></Form>
    </Modal>
    {selector ? <IntegrationCaseSelector saving={saving} onCancel={() => setSelector(false)} onAdd={(cases) => void addCases(cases)} /> : null}
    <Modal open={variablesOpen} title="场景变量" okText="保存" cancelText="取消" confirmLoading={saving} onCancel={() => { if (!saving) setVariablesOpen(false); }} onOk={() => {
      if (!scene) return;
      let variables: Record<string, unknown>;
      try { variables = JSON.parse(variablesText) as Record<string, unknown>; if (!variables || typeof variables !== "object" || Array.isArray(variables)) throw new Error(); }
      catch { message.error("请输入有效的 JSON 对象"); return; }
      void persist({ ...inputFor(scene), variables }).then((saved) => { if (saved) setVariablesOpen(false); });
    }}><p>运行开始时初始化，步骤提取的同名变量会覆盖当前值。请求参数、请求头、请求体和 SQL 可使用 <code>{"{{变量名}}"}</code>。</p><Input.TextArea aria-label="场景变量 JSON" className="integration-json-editor" rows={10} value={variablesText} onChange={(event) => setVariablesText(event.target.value)} placeholder={'{ "baseUrl": "https://example.com" }'} /></Modal>
    <Drawer open={!!editingCase && !!editingStep} title="编辑原始接口用例 · 修改会同步到引用它的场景" width="min(1050px, 94vw)" destroyOnClose onClose={() => { setEditingCase(undefined); setEditingStep(undefined); if (scene) void fetchIntegrationScenario(scene.id).then(setScene).catch((failure: Error) => message.error(failure.message)); }}>
      {editingCase && editingStep ? <RequestTester key={editingCase.id} initial={editingCase.config} defaultMethod={editingStep.method} defaultUrl={editingStep.url} assertions={editingCase.assertions} caseId={editingCase.id} caseName={editingCase.name} interfaceId={editingCase.interface_id} updatedAtToken={editingCase.updated_at_token} /> : null}
    </Drawer>
  </div>;
}
