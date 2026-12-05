import { useEffect, useRef, useState, type FormEvent } from "react";
import { Alert, Button, Input, Select, Space, Tag, message } from "antd";
import { createAutomationComparison, fetchAutomationTask, fetchAutomationTasks, type AutomationDraft, type AutomationTask, type Comparison, type ComparisonCapabilities } from "../designComparisonApi";

export const emptyAutomation = (): AutomationDraft => ({ task_id: null, revision: "", targets: [{ figma_url: "", root_selector: "body", bindings: {}, auto_ignore_dynamic: true, dynamic_selectors: [] }], tolerance: 1 });

function figmaError(value: string) {
  if (!value.trim()) return "请填写 Figma 画板链接";
  try {
    const url = new URL(value.trim());
    if (url.protocol !== "https:" || !["figma.com", "www.figma.com"].includes(url.hostname) || url.username || url.password
      || (url.port && url.port !== "443") || !/^\/(design|file|proto)\/[a-z0-9]+(?:\/|$)/i.test(url.pathname)) return "请输入有效的 Figma 设计链接";
    return /^\d+[-:]\d+$/.test(url.searchParams.get("node-id") || "") ? "" : "请在 Figma 中选中画板，复制所选内容的链接";
  } catch { return "请输入有效的 Figma 设计链接"; }
}

export default function AutomationComparisonInput({ value, onChange, onCreated, capabilities, onBusyChange, onCancel, submitLabel = "创建对比" }: {
  value: AutomationDraft; onChange: (draft: AutomationDraft) => void; onCreated: (item: Comparison) => void;
  capabilities: ComparisonCapabilities | null; onBusyChange: (busy: boolean) => void; onCancel?: () => void; submitLabel?: string;
}) {
  const [keyword, setKeyword] = useState("");
  const [tasks, setTasks] = useState<AutomationTask[]>([]);
  const [task, setTask] = useState<AutomationTask | null>(null);
  const [error, setError] = useState("");
  const [touched, setTouched] = useState(false);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [taskVersion, setTaskVersion] = useState(0);
  const lock = useRef(false);
  const target = value.targets[0];
  const urlError = figmaError(target.figma_url);
  useEffect(() => {
    if (!capabilities?.automation_allowed) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setLoading(true);
      void fetchAutomationTasks(keyword, controller.signal).then(data => { if (!controller.signal.aborted) { setTasks(data.items); setError(""); } })
        .catch(e => { if (!controller.signal.aborted) setError(e.message); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [keyword, capabilities?.automation_allowed, taskVersion]);
  useEffect(() => {
    const refresh = () => { if (!document.hidden) setTaskVersion(version => version + 1); };
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => { window.removeEventListener("focus", refresh); document.removeEventListener("visibilitychange", refresh); };
  }, []);
  useEffect(() => {
    setTask(null);
    if (!value.task_id) return;
    const controller = new AbortController();
    void fetchAutomationTask(value.task_id, controller.signal).then(data => { if (!controller.signal.aborted) { setTask(data); setError(""); } })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [value.task_id, taskVersion]);
  const changed = !!task && task.revision !== value.revision;
  const complete = !!task && task.id === value.task_id && !changed && !urlError && task.steps.length > 0;
  const submit = async (event: FormEvent) => {
    event.preventDefault(); setTouched(true);
    if (lock.current || !complete || !capabilities?.automation_allowed) return;
    lock.current = true; setSubmitting(true); onBusyChange(true);
    try { onCreated(await createAutomationComparison({ ...value, targets: value.targets.map(t => ({ ...t, auto_ignore_dynamic: true, dynamic_selectors: (t.dynamic_selectors || []).map(s => s.trim()).filter(Boolean) })) })); }
    catch (e) { message.error((e as Error).message); }
    finally { lock.current = false; setSubmitting(false); onBusyChange(false); }
  };
  return <form className="dc-create-form" onSubmit={event => void submit(event)}>
    {error ? <Alert type="error" showIcon message={error} /> : null}
    {capabilities && !capabilities.automation_allowed ? <Alert type="warning" message="需要业务自动化测试模块权限才能选择任务" /> : null}
    <label htmlFor="dc-figma-url">Figma 画板链接 <span className="dc-required">*</span></label>
    <Input id="dc-figma-url" aria-label="Figma 画板链接" placeholder="在 Figma 选中画板，复制所选内容的链接" value={target.figma_url} maxLength={2048} disabled={submitting}
      status={touched && urlError ? "error" : undefined} onBlur={() => setTouched(true)} onChange={e => onChange({ ...value, targets: [{ ...target, figma_url: e.target.value, bindings: {} }] })} />
    {touched && urlError ? <p className="dc-field-error" role="alert">{urlError}</p> : null}
    <label htmlFor="dc-automation-task">自动化任务 <span className="dc-required">*</span></label>
    <Select id="dc-automation-task" style={{ width: "100%" }} aria-label="选择自动化测试任务" showSearch filterOption={false} searchValue={keyword} onSearch={setKeyword} loading={loading} value={value.task_id ?? undefined}
      onDropdownVisibleChange={open => { if (open) { setKeyword(""); setTaskVersion(version => version + 1); } }}
      placeholder="选择业务测试中的自动化任务" disabled={submitting || !capabilities?.automation_allowed}
      options={[...tasks, ...(task && !tasks.some(t => t.id === task.id) ? [task] : [])].map(t => ({ value: t.id,
        label: t.ready === false ? <span title={t.unavailable_reason}>{t.title} · {t.record_status === "recording" ? "录制中" : "待录制"}</span> : t.title,
        disabled: t.ready === false }))}
      onChange={id => { const selected = tasks.find(t => t.id === id) || task; if (selected) onChange({ ...value, task_id: id, revision: selected.revision, targets: [{ ...target, root_selector: "body", bindings: {} }] }); }} />
    <p className="dc-auto-note">加载设计稿后，点击“获取截图”才会执行自动化任务。<a href="/business-tests/automation" target="_blank" rel="noreferrer">管理自动化任务</a></p>
    {task && !changed ? <Tag color="blue">共 {task.steps.length} 步 · 截取任务最终界面</Tag> : null}
    {changed ? <Alert type="warning" message="任务脚本已更新" action={<Button onClick={() => onChange({ ...value, revision: task!.revision, targets: [{ ...target, bindings: {} }] })}>使用最新任务</Button>} /> : null}
    <div className="dc-create-actions"><Space>{onCancel ? <Button onClick={onCancel} disabled={submitting}>取消</Button> : null}<Button type="primary" htmlType="submit" loading={submitting} disabled={!complete || !capabilities?.automation_allowed}>{submitLabel}</Button></Space></div>
  </form>;
}
