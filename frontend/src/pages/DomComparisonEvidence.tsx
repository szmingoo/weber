import { useState } from "react";
import { Alert, Button, Modal, Select, Space, Table, Tag, message } from "antd";
import { saveDomBindings, type Comparison, type ComparisonPage } from "../designComparisonApi";

const display = (value: unknown) => typeof value === "string" ? value : JSON.stringify(value);
export default function DomComparisonEvidence({ item, page, onUpdated }: { item: Comparison; page: ComparisonPage; onUpdated: (item: Comparison) => void }) {
  const [open, setOpen] = useState(false);
  const [bindings, setBindings] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [node, setNode] = useState<string>();
  const [element, setElement] = useState<string>();
  const result = page.result, coverage = result.coverage;
  const save = async () => {
    setSaving(true);
    try { onUpdated(await saveDomBindings(item.id, page.index, bindings)); setOpen(false); message.success("已按保存的映射重新计算 DOM 差异"); }
    catch (e) { message.error((e as Error).message); }
    finally { setSaving(false); }
  };
  return <section className="dc-dom-evidence">
    <header><Space wrap><strong>DOM 核验依据</strong><Tag color="blue">{coverage?.matched_nodes ?? 0} / {coverage?.total_nodes ?? 0} 个节点已匹配</Tag><span>{coverage?.properties ?? 0} 项属性实测</span><Tag color={result.visual_checked ? "purple" : "warning"}>{result.visual_checked ? "视觉补充已完成" : "视觉补充未完成"}</Tag></Space>
      <Button onClick={() => { setBindings({ ...page.bindings }); setNode(undefined); setElement(undefined); setOpen(true); }}>校准元素映射</Button></header>
    <details><summary>查看实测明细与待核验内容</summary>
      {!!result.dynamic_rules?.length && <><h4>动态区域规则</h4><p>DOM、像素差异与 SSIM 忽略 {result.ignored_dynamic?.length || 0} 个节点的内容变化；布局与 CSS 样式继续校验，视觉原图检查结果单独展示。</p>
        <ul>{result.dynamic_rules.filter(rule => rule.matches || !rule.automatic).map(rule => <li key={rule.rule}><code>{rule.rule}</code> · 匹配 {rule.matches} 个区域{!rule.matches ? "（未生效）" : ""}</li>)}</ul>
        <ul>{result.ignored_dynamic?.map(item => <li key={item.node_id}>{item.name} · <code>{item.selector}</code> · 忽略{item.content.map(kind => kind === "text" ? "文字内容" : "图片内容").join("、")}</li>)}</ul></>}
      <Table size="small" rowKey={m => `${m.node_id}:${m.metric}`} scroll={{ x: 720 }} pagination={{ pageSize: 10, showSizeChanger: false }} dataSource={result.measurements || []} columns={[
        { title: "元素", dataIndex: "name", render: (name, m) => <span title={m.selector}>{name}</span> }, { title: "属性", dataIndex: "property" },
        { title: "设计值", dataIndex: "expected", render: display }, { title: "实际值", dataIndex: "actual", render: display },
        { title: "偏差", render: (_, m) => m.delta === null ? "—" : `${m.delta > 0 ? "+" : ""}${m.delta} ${m.unit}` },
        { title: "结果", dataIndex: "passed", render: passed => <Tag color={passed ? "success" : "error"}>{passed ? "一致" : "差异"}</Tag> },
      ]} />
      <h4>转视觉核验 · {result.pending?.length || 0} 项</h4>
      <p>{result.visual_checked ? "视觉模型已检查整张截图，以下内容缺少可靠的 DOM 核验依据，模型判断见差异详情。" : "以下内容尚未完成核验，不代表一致。"}</p>
      <ul className="dc-pending-list">{result.pending?.map((p, i) => <li key={i}><strong>{p.name}</strong>：{p.reason}</li>)}</ul>
      {result.visual_summary ? <Alert type="info" message="视觉模型补充结论" description={result.visual_summary} /> : null}
    </details>
    <Modal title="校准 Figma 与 DOM 元素映射" open={open} width={820} onCancel={() => !saving && setOpen(false)} onOk={() => void save()} confirmLoading={saving} okText="保存并重新计算" cancelText="取消">
      <p>选择同一个 UI 元素在设计稿和实际页面中的对应关系。根据已保存的 DOM 重新计算，不重复登录；映射会用于“复用材料重新对比”。</p>
      <div className="dc-binding-selects"><Select showSearch optionFilterProp="label" aria-label="Figma 设计节点" placeholder="选择 Figma 节点" value={node} onChange={setNode} options={page.available_nodes.map(n => ({ value: n.id, label: `${n.name} · ${n.type} · ${n.id}` }))} /><Select showSearch optionFilterProp="label" aria-label="实际 DOM 元素" placeholder="选择实际 DOM 元素" value={element} onChange={setElement} options={page.dom_elements.map(e => ({ value: e.selector, label: `${e.tag} · ${e.name} · ${e.selector}` }))} /></div>
      <Button disabled={!node || !element} onClick={() => { if (node && element) setBindings({ ...bindings, [node]: element }); }}>添加或更新映射</Button>
      <div className="dc-binding-list">{Object.entries(bindings).map(([id, selector]) => <div key={id}><span>{page.available_nodes.find(n => n.id === id)?.name || id}<br /><code>{selector}</code></span><Button type="link" danger onClick={() => setBindings(Object.fromEntries(Object.entries(bindings).filter(([key]) => key !== id)))}>移除</Button></div>)}</div>
    </Modal>
  </section>;
}
