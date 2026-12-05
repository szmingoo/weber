import { useEffect, useRef, useState } from "react";
import { Alert, Button, Empty, Segmented, Space, Spin, Steps, Tag } from "antd";
import { CameraOutlined, CheckCircleOutlined, DiffOutlined, ExpandOutlined, FileImageOutlined, LinkOutlined, ReloadOutlined } from "@ant-design/icons";
import { comparisonImageUrl, type Comparison, type DesignIssue } from "../designComparisonApi";
import DomComparisonEvidence from "./DomComparisonEvidence";
import PixelComparisonEvidence from "./PixelComparisonEvidence";
import DynamicRegionEvidence from "./DynamicRegionEvidence";

const LEVELS = { high: { label: "严重", color: "red" }, medium: { label: "一般", color: "orange" }, low: { label: "轻微", color: "blue" } } as const;
const CATEGORIES = { layout: "布局", size: "尺寸", spacing: "间距", alignment: "对齐", shape: "形态", missing: "缺失", extra: "多余", typography: "字体排版", content: "文字内容", color: "颜色", asset: "图片图标", state: "状态" };
type Action = "prepare" | "capture" | "compare";

function Picture({ item, side, issues, selected, onSelect, natural, baseline, baseHeight, busy, pending, onAction }: {
  item: Comparison; side: "design" | "screenshot"; issues: DesignIssue[]; selected: number | null; onSelect: (id: number) => void;
  natural: boolean; baseline: number; baseHeight: number; busy: boolean; pending: string; onAction: (action: Action) => void;
}) {
  const [failed, setFailed] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const scroller = useRef<HTMLDivElement>(null);
  const bitmap = useRef<HTMLDivElement>(null);
  const [scale, setScale] = useState(1);
  const design = side === "design";
  const page = item.pages?.[0];
  const size = design ? page?.design || item.design : page?.screenshot || item.screenshot;
  const ready = !!size.width && (design || (size as Comparison["screenshot"]).ready !== false);
  const stage = item.automation?.stage;
  const loading = busy && stage === (design ? "design" : "capture") || pending === (design ? "prepare" : "capture");
  const stamp = design ? item.design.version || "design" : item.screenshot.captured_at || "saved";
  const regions = new Map<string, { region: NonNullable<DesignIssue["design_region"]>; issues: DesignIssue[] }>();
  for (const issue of issues) {
    const region = design ? issue.design_region : issue.actual_region;
    if (!region) continue;
    const key = [region.x, region.y, region.width, region.height].map(n => n.toFixed(2)).join(":");
    const group = regions.get(key);
    if (group) group.issues.push(issue); else regions.set(key, { region, issues: [issue] });
  }
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const resize = () => setScale(Math.max(.01, Math.min((el.clientWidth - 32) / baseline, (el.clientHeight - 32) / baseHeight)));
    resize();
    const observer = new ResizeObserver(resize); observer.observe(el);
    return () => observer.disconnect();
  }, [baseline, baseHeight]);
  useEffect(() => { setFailed(false); setLoaded(false); }, [item.id, stamp, ready]);
  useEffect(() => {
    if (!loaded || selected === null || !scroller.current || !bitmap.current) return;
    const region = issues.find(issue => issue.id === selected)?.[design ? "design_region" : "actual_region"];
    if (!region) return;
    scroller.current.scrollTo({ left: (region.x + region.width / 2) / 100 * bitmap.current.clientWidth - scroller.current.clientWidth / 2,
      top: (region.y + region.height / 2) / 100 * bitmap.current.clientHeight - scroller.current.clientHeight / 2, behavior: "smooth" });
  }, [selected, loaded, natural]);
  return <section className={`dc-stage-picture ${side}`}>
    <header><div><span className={`dc-source-dot ${side}`} /><strong>{design ? "Figma 设计稿" : "实际界面"}</strong>{ready ? <small>{size.width} × {size.height}</small> : null}</div>
      {design ? <a href={item.figma_url} target="_blank" rel="noreferrer" aria-label="在 Figma 中查看设计稿"><LinkOutlined /></a>
        : ready ? <Button size="small" type="text" icon={<ReloadOutlined />} disabled={busy || !!pending || !item.automation?.case_id} onClick={() => onAction("capture")}>重新获取截图</Button> : null}</header>
    <div className="dc-stage-scroll" ref={scroller} tabIndex={ready ? 0 : -1} aria-label={design ? "设计稿画布" : "实际截图画布"}>
      {ready && !failed ? <div className={`dc-stage-surface${natural ? " natural" : ""}`} style={{ width: natural ? baseline + 32 : "100%" }}><div className="dc-stage-bitmap" ref={bitmap}
        style={{ width: `${(size.width || baseline) * (natural ? 1 : scale)}px` }}>
        <img src={`${comparisonImageUrl(item.id, side)}&v=${encodeURIComponent(stamp)}&r=${attempt}`} alt={design ? "Figma 设计稿" : "自动化任务最终截图"} onLoad={() => setLoaded(true)} onError={() => setFailed(true)} />
        {[...regions.entries()].map(([key, group]) => { const r = group.region, ids = group.issues.map(i => i.id).join(","); return <button key={key} type="button" className={`dc-region${group.issues.some(i => selected === i.id) ? " selected" : ""}`} title={group.issues.map(i => `#${i.id} ${i.title}`).join("；")}
          aria-label={`${design ? "设计图" : "截图"}差异 ${ids}`} style={{ left: `${r.x}%`, top: `${r.y}%`, width: `${r.width}%`, height: `${r.height}%` }} onClick={() => onSelect(group.issues[0].id)}><span>{ids}</span></button>; })}
      </div></div> : <div className="dc-stage-placeholder">
        <div className={`dc-placeholder-emblem ${design ? "design" : "actual"}`}>{loading ? <Spin /> : design ? <FileImageOutlined /> : <CameraOutlined />}</div>
        <h3>{loading ? design ? "正在读取设计稿" : "正在获取最终截图" : design ? failed ? "设计图加载失败" : "准备设计基准" : failed ? "截图加载失败" : "获取实际界面"}</h3>
        <p>{loading ? item.progress : design ? "读取链接中的 Figma 画板，作为本次对比基准" : "运行选定的自动化任务，完成后在这里展示截图"}</p>
        {!loading && (failed ? <Button icon={<ReloadOutlined />} onClick={() => { setFailed(false); setLoaded(false); setAttempt(v => v + 1); }}>重新加载图片</Button> : design ? <Button icon={<ReloadOutlined />} disabled={busy || !!pending} onClick={() => onAction("prepare")}>重新加载设计稿</Button>
          : <Button type="primary" icon={<CameraOutlined />} disabled={busy || !!pending || !item.design.width || !item.automation?.case_id} onClick={() => onAction("capture")}>获取截图</Button>)}
        {loading && !design ? <small>截图完成后，由你决定何时开始对比</small> : null}
      </div>}
    </div>
    <footer>{design ? "设计基准" : ready ? "截图已保存，开始对比不会重复执行自动化" : "仅在点击获取截图后执行自动化"}{ready ? <CheckCircleOutlined /> : null}</footer>
  </section>;
}

export default function ComparisonWorkspace({ item, pending, error, onAction, onUpdated }: {
  item: Comparison; pending: string; error: string; onAction: (action: Action) => void; onUpdated: (item: Comparison) => void;
}) {
  const [natural, setNatural] = useState(false);
  const [marks, setMarks] = useState(true);
  const [selected, setSelected] = useState<number | null>(null);
  const [severity, setSeverity] = useState("all");
  const page = item.pages?.[0];
  const result = page?.result || item.result;
  const completed = item.status === "completed";
  const busy = item.status === "queued" || item.status === "running";
  const captured = !!item.screenshot.width && item.screenshot.ready !== false;
  const issues = completed ? result.issues || [] : [];
  const visible = issues.filter(issue => severity === "all" || issue.severity === severity);
  const baseline = Math.max(item.design.width || 0, item.screenshot.width || 0, 1);
  const baseHeight = Math.max(item.design.height || 0, item.screenshot.height || 0, 1);
  const analysing = busy && item.automation?.stage === "compare" || pending === "compare";
  useEffect(() => { setSelected(null); setSeverity("all"); }, [item.automation?.operation_id]);
  return <div className="dc-workspace">
    <section className="dc-workflow-strip"><Steps size="small" current={completed ? 3 : captured ? 2 : item.design.width ? 1 : 0}
      items={[{ title: "设计基准" }, { title: "获取截图" }, { title: "开始对比" }, { title: "查看差异" }]} />
      <p><span>自动化任务</span><strong>{item.automation?.case_title || item.image_name}</strong>{item.automation?.demo ? <Tag>演示数据</Tag> : null}</p></section>
    {error || item.error ? <Alert type="error" showIcon message={error || item.error} /> : null}
    {analysing ? <Alert type="info" showIcon icon={<Spin size="small" />} message="正在分析已保存的设计图与截图" description="完成后会在两张图上标出红框，并在下方展示每项差异。" /> : null}
    <section className="dc-comparison-area">
      <div className="dc-stage-toolbar"><div><strong>界面对照</strong><span>同一缩放基准 · 保持原始比例</span></div><Space wrap>
        {completed ? <Segmented size="small" aria-label="差异标注" value={marks ? "显示红框" : "原图"} options={["显示红框", "原图"]} onChange={v => setMarks(v === "显示红框")} /> : null}
        <Segmented size="small" aria-label="图片显示大小" value={natural ? "100%" : "适应画布"} options={["适应画布", "100%"]} onChange={v => setNatural(v === "100%")} />
        <Button type="primary" icon={<DiffOutlined />} aria-label={completed ? "重新对比" : "开始对比"} loading={analysing} disabled={!captured || busy || !!pending} onClick={() => onAction("compare")}>{completed ? "重新对比" : "开始对比"}</Button></Space></div>
      <div className="dc-stage-pair"><Picture item={item} side="design" issues={marks ? visible : []} selected={selected} onSelect={setSelected} natural={natural} baseline={baseline} baseHeight={baseHeight} busy={busy} pending={pending} onAction={onAction} />
        <div className="dc-versus" aria-label="与实际界面对比"><span>VS</span></div>
        <Picture item={item} side="screenshot" issues={marks ? visible : []} selected={selected} onSelect={setSelected} natural={natural} baseline={baseline} baseHeight={baseHeight} busy={busy} pending={pending} onAction={onAction} /></div>
      <div className="dc-compare-action"><div><strong>{completed ? `已完成对比 · ${issues.length} 项差异` : captured ? "截图已就绪，可以开始对比" : "获取实际截图后，即可开始对比"}</strong>
        <p>{completed ? "红框对应 DOM 与视觉标注，像素差异和 SSIM 在下方单独展示" : "获取截图与差异分析分开执行，由你控制每一步"}</p></div>
        {completed ? <Tag color={issues.length ? "warning" : "success"}>{issues.length ? "发现差异" : "检查完成"}</Tag> : <Tag color={captured ? "cyan" : "default"}>{captured ? "等待开始对比" : "等待截图"}</Tag>}</div>
    </section>
    {completed && result.pixel_diff ? <PixelComparisonEvidence id={item.id} pageIndex={page?.index ?? 0} pixel={result.pixel_diff} /> : null}
    {completed && result.dynamic_review ? <DynamicRegionEvidence review={result.dynamic_review} /> : null}
    {completed || analysing ? <section className="dc-differences" aria-label="差异说明"><header><div><span className="dc-section-eyebrow">COMPARISON RESULTS</span><h3>差异说明 {completed ? <b>{issues.length}</b> : null}</h3></div>
      {completed && issues.length ? <Segmented aria-label="差异严重程度" value={severity} options={[{ label: `全部 ${issues.length}`, value: "all" }, ...Object.entries(LEVELS).map(([key, level]) => ({ label: `${level.label} ${issues.filter(i => i.severity === key).length}`, value: key }))]} onChange={setSeverity} /> : null}</header>
      {!completed ? <div className="dc-await-results"><ExpandOutlined /><strong>{analysing ? "正在生成差异说明" : "等待开始对比"}</strong><p>对比完成后，这里将逐项展示设计预期、实际情况和修改建议。</p></div>
        : visible.length ? <div className="dc-difference-list">{visible.map(issue => <article className={`dc-difference-card${selected === issue.id ? " selected" : ""}`} key={issue.id} onClick={() => { setSelected(issue.id); setMarks(true); }}>
          <header><span className="dc-difference-index">{String(issue.id).padStart(2, "0")}</span><div><h4>{issue.title}</h4><span>{CATEGORIES[issue.category]}</span></div><Space wrap size={4}><Tag color={LEVELS[issue.severity].color}>{LEVELS[issue.severity].label}</Tag><Tag color={issue.source === "dom" ? "blue" : "purple"}>{issue.source === "dom" ? "DOM 实测" : "视觉判断 · 待复核"}</Tag>{issue.dynamic_anomaly ? <Tag>动态区域显示</Tag> : null}</Space></header>
          <div className="dc-expected-actual"><div><label><i className="design" />设计预期</label><p>{issue.expected}</p></div><div><label><i className="screenshot" />实际情况</label><p>{issue.actual}</p></div></div>
          <div className="dc-difference-suggestion"><strong>修改建议</strong><p>{issue.suggestion}</p></div><details onClick={e => e.stopPropagation()}><summary>元素位置</summary><code>{issue.location}</code></details>
        </article>)}</div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={issues.length ? "当前筛选条件下没有差异" : "未发现 DOM 或视觉标注的问题；像素差异与待核验内容请分别复核"} />}
    </section> : null}
    {completed ? <>{(result.warnings || []).map((warning, i) => <Alert key={i} type="warning" showIcon message={warning} />)}
      {page ? <DomComparisonEvidence item={item} page={page} onUpdated={onUpdated} /> : null}
      <details className="dc-report-notes"><summary>对比范围与报告说明</summary><p>{result.scope?.join("、")}</p><p>{result.limitation}</p></details></> : null}
  </div>;
}
