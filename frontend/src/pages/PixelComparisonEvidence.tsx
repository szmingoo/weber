import { useEffect, useState } from "react";
import { Alert, Button, Segmented, Space, Table, Tag } from "antd";
import { comparisonImageUrl, type PixelDifference, type PixelRegion } from "../designComparisonApi";

const percent = (value: number | null) => value === null ? "—" : `${value.toFixed(4)}%`;
const score = (value: number | null) => value === null ? "—" : value.toFixed(6);
const count = (value: number) => value.toLocaleString("zh-CN");

export default function PixelComparisonEvidence({ id, pageIndex, pixel }: { id: number; pageIndex: number; pixel: PixelDifference }) {
  const [kind, setKind] = useState<"component" | "grid">(pixel.regions.some(region => region.kind === "component") ? "component" : "grid");
  const [selected, setSelected] = useState<PixelRegion | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const imageUrl = `${comparisonImageUrl(id, "diff", pageIndex)}&v=${pixel.version}&r=${attempt}`;
  const regions = pixel.regions.filter(region => region.kind === kind).sort((a, b) => (b.diff_percent ?? -1) - (a.diff_percent ?? -1));
  useEffect(() => { setSelected(null); setFailed(false); }, [id, pageIndex, pixel.version]);
  return <section className="dc-pixel-evidence" aria-label="像素差异与 SSIM">
    <header><div><strong>像素差异与 SSIM</strong><p>查看实际渲染变化，定位整页平均值可能掩盖的局部差异</p></div><Tag>原图分辨率</Tag></header>
    <div className="dc-pixel-metrics">
      <div><span>整图像素差异比例</span><strong>{percent(pixel.diff_percent)}</strong><small>{count(pixel.different_pixels)} / {count(pixel.compared_pixels)} 像素</small></div>
      <div><span>整图 SSIM</span><strong>{score(pixel.ssim)}</strong><small>{pixel.ssim_samples ? "越接近 1，结构越相似" : "没有可计算的完整窗口"}</small></div>
      <div><span>已忽略动态内容</span><strong>{count(pixel.ignored_pixels)} <small>像素</small></strong><small>忽略部分不计入差异比例</small></div>
    </div>
    {pixel.warnings.map((warning, index) => <Alert key={index} type="warning" showIcon message={warning} />)}
    <div className="dc-pixel-layout">
      <div className="dc-pixel-visual"><div className="dc-pixel-caption"><strong>差异热力图</strong><a href={imageUrl} target="_blank" rel="noreferrer">查看原尺寸</a></div>
        <div className="dc-pixel-scroll">{failed ? <Alert type="error" message="热力图加载失败" action={<Button size="small" onClick={() => { setFailed(false); setAttempt(value => value + 1); }}>重新加载</Button>} />
          : <div className="dc-pixel-bitmap"><img src={imageUrl} alt="像素差异热力图：红色为差异，蓝灰色为忽略区域" onError={() => setFailed(true)} />
            {selected ? <div className="dc-pixel-selection" aria-label={`已定位区域：${selected.name}`} style={{ left: `${selected.x / pixel.width * 100}%`, top: `${selected.y / pixel.height * 100}%`, width: `${selected.width / pixel.width * 100}%`, height: `${selected.height / pixel.height * 100}%` }} /> : null}</div>}</div>
        <p className="dc-pixel-legend"><span><i className="changed" />红色越深，颜色变化越大</span><span><i className="ignored" />忽略区域</span></p>
      </div>
      <div className="dc-pixel-regions"><Space wrap><strong>区域差异</strong><Segmented size="small" aria-label="区域统计方式" value={kind} options={[{ label: "设计区域", value: "component", disabled: !pixel.regions.some(region => region.kind === "component") }, { label: "页面网格", value: "grid" }]}
        onChange={value => { setKind(value as "component" | "grid"); setSelected(null); }} /></Space>
        <p>{kind === "component" ? "按设计稿中的区域统计，点击名称定位。" : "整张画布分成 4 × 4 网格，点击名称定位。"}</p>
        <Table<PixelRegion> size="small" rowKey="id" dataSource={regions} pagination={{ pageSize: 8, showSizeChanger: false, size: "small" }} scroll={{ x: 360 }} rowClassName={region => selected?.id === region.id ? "dc-pixel-row-selected" : ""} columns={[
          { title: "区域", dataIndex: "name", render: (name, region) => <Button type="link" className="dc-pixel-region-link" onClick={() => setSelected(region)}>{name}</Button> },
          { title: "差异比例", dataIndex: "diff_percent", width: 100, render: percent },
          { title: "SSIM", dataIndex: "ssim", width: 100, render: score },
        ]} />
        {selected ? <p className="dc-pixel-region-detail">{selected.name}：差异 {count(selected.different_pixels)} / 参与比较 {count(selected.compared_pixels)} 像素；SSIM 有效窗口 {count(selected.ssim_samples)} 个。</p> : null}
      </div>
    </div>
    <details className="dc-pixel-notes"><summary>指标与计算范围说明</summary>
      <p>图片按共同左上角对齐，保持原始分辨率；任一 RGB 通道差值大于 {pixel.color_threshold} 计为差异。两图尺寸不同时，单侧缺失区域计入差异，画布外的空白不参与统计。</p>
      <p>动态内容仅排除两侧区域内部的重叠部分，保留边界与位移。设计区域按设计坐标计算，区域之间可能重叠；页面网格覆盖整张画布。</p>
      <p>SSIM 为 RGB 通道 {pixel.ssim_window} × {pixel.ssim_window} 滑动窗口平均值，范围 −1 到 1。只统计完整重叠且不接触动态遮罩的窗口；区域分数仅使用完整位于本区域内的窗口。区域过小或无有效窗口时显示“—”。</p>
      <p>字体渲染等细节也可能产生差异；比例和 SSIM 用于复核，高相似度不代表没有局部错误。</p>
    </details>
  </section>;
}
