import { Table, Tag } from "antd";
import type { ComparisonResult, DynamicDisplayCheck } from "../designComparisonApi";

const verdicts = { normal: { text: "未发现显示异常", color: "green" }, issue: { text: "疑似显示异常", color: "orange" }, uncertain: { text: "待核验", color: "default" } };

export default function DynamicRegionEvidence({ review }: { review: NonNullable<ComparisonResult["dynamic_review"]> }) {
  if (!review.checks.length) return null;
  return <section className="dc-dom-evidence" aria-label="动态区域显示检查">
    <header><strong>动态区域显示检查</strong><span><Tag color={review.status === "completed" ? "purple" : "warning"}>{review.status === "not_run" ? "未执行" : review.status === "completed" ? "已返回全部结论" : "部分待核验"}</Tag>有效结论 {review.reviewed} / {review.total} 个区域</span></header>
    <p className="dc-dynamic-description">视觉模型查看未遮罩原图，允许正常内容变化，检查裂图、拉伸、溢出、遮挡等显示异常。所有模型判断均待复核，待核验不代表通过。</p>
    <Table<DynamicDisplayCheck> size="small" rowKey="node_id" dataSource={review.checks} scroll={{ x: 800 }} pagination={{ pageSize: 5, showSizeChanger: false }} columns={[
      { title: "区域", dataIndex: "name", width: 130 },
      { title: "允许变化", dataIndex: "allowed_changes", width: 220 },
      { title: "检查点", width: 240, render: (_, check) => <div>{check.display_checks.join("、")}{check.expected_format ? <p className="dc-dynamic-description">格式依据：{check.expected_format}</p> : null}</div> },
      { title: "模型判断 · 待复核", render: (_, check) => <div><Tag color={verdicts[check.verdict].color}>{verdicts[check.verdict].text}</Tag><p className="dc-dynamic-description">{check.reason}</p></div> },
    ]} />
    <p className="dc-dynamic-description">DOM、像素差异与 SSIM 继续忽略动态内容本身的变化；图像差异比例不包含本区模型判断。</p>
  </section>;
}
