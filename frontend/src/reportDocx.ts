import {
  AlignmentType, BorderStyle, Document, ExternalHyperlink, HeadingLevel, Packer, PageBreak, Paragraph,
  ShadingType, Table, TableCell, TableLayoutType, TableRow, TextRun, WidthType, convertInchesToTwip,
} from "docx";
import type { CodeReviewDetail, CodeReviewFinding } from "./types";
import type { ScanDetail } from "./codeScan";
import { buildScanReport, type ReportText } from "./scanReport";

const STATUS_LABEL: Record<string, string> = {
  draft: "待审查", queued: "排队中", pulling: "准备容器 / 拉取代码", reviewing: "审查中",
  completed: "已完成", stopping: "正在停止", stopped: "已停止", partial: "部分完成",
  skipped: "无可审查变更", failed: "失败",
};
const SEVERITY_LABEL: Record<string, string> = {
  critical: "严重", high: "高", medium: "中", low: "低",
};
const SEVERITY_COLOR: Record<string, string> = {
  critical: "C00000", high: "D4380D", medium: "D48806", low: "1677FF",
};

const cell = (text: string, opts: { bold?: boolean; color?: string; width?: number; shading?: string } = {}) =>
  new TableCell({
    width: opts.width ? { size: opts.width, type: WidthType.PERCENTAGE } : undefined,
    shading: opts.shading ? { type: ShadingType.CLEAR, fill: opts.shading, color: "auto" } : undefined,
    margins: { top: 80, bottom: 80, left: 120, right: 120 },
    children: [new Paragraph({
      children: [new TextRun({ text, bold: opts.bold, color: opts.color, size: 20, font: "Microsoft YaHei" })],
    })],
  });

function infoTable(review: CodeReviewDetail) {
  const target = review.mode === "commit"
    ? `${review.project} · ${review.head_sha.slice(0, 8)} · ${review.branch || ""}`
    : `${review.project} · !${review.mr_iid}`;
  const rows: [string, string][] = [
    ["审查目标", target],
    ["状态", STATUS_LABEL[review.status] ?? review.status],
    ["创建时间", review.created_at.replace("T", " ").slice(0, 16)],
    ["审查范围", `${review.base_sha.slice(0, 8)} → ${review.head_sha.slice(0, 8)}`],
  ];
  if (review.mr_url) rows.push(["GitLab", review.mr_url]);
  return metadataTable(rows);
}

function metadataTable(rows: [string, string][]) {
  return new Table({
    width: { size: 100, type: WidthType.PERCENTAGE },
    borders: {
      top: { style: BorderStyle.SINGLE, size: 4, color: "D9E2EC" },
      bottom: { style: BorderStyle.SINGLE, size: 4, color: "D9E2EC" },
      left: { style: BorderStyle.SINGLE, size: 4, color: "D9E2EC" },
      right: { style: BorderStyle.SINGLE, size: 4, color: "D9E2EC" },
      insideHorizontal: { style: BorderStyle.SINGLE, size: 4, color: "D9E2EC" },
      insideVertical: { style: BorderStyle.SINGLE, size: 4, color: "D9E2EC" },
    },
    rows: rows.map(([label, value]) => new TableRow({
      children: [cell(label, { bold: true, width: 20, shading: "F2F6FA" }), cell(value, { width: 80 })],
    })),
  });
}

function codeBlock(code: string) {
  return new Table({
    width: { size: 100, type: WidthType.PERCENTAGE },
    rows: [new TableRow({
      children: [new TableCell({
        shading: { type: ShadingType.CLEAR, fill: "F5F7FA", color: "auto" },
        margins: { top: 120, bottom: 120, left: 160, right: 160 },
        children: code.split("\n").flatMap(line => [new Paragraph({
          children: [new TextRun({ text: line || " ", size: 18, font: "Consolas", color: "24292F" })],
          spacing: { after: 0 },
        })]),
      })],
    })],
  });
}

function scanParagraphs(value: ReportText, label?: string, header = false) {
  const entries = typeof value === "string" ? value.split("\n").map(text => ({ text, href: "" })) : value;
  return entries.map((entry, index) => new Paragraph({
    spacing: { before: 20, after: 60 },
    children: [
      ...(label && !index ? [new TextRun({ text: label + "　", bold: true })] : []),
      entry.href ? new ExternalHyperlink({ link: entry.href,
        children: [new TextRun({ text: entry.text, color: "185783", underline: {} })] }) :
        new TextRun({ text: entry.text, bold: header }),
    ],
  }));
}

export async function buildScanDocx(scan: ScanDetail): Promise<Blob> {
  const report = buildScanReport(scan);
  const children: (Paragraph | Table)[] = [new Paragraph({ text: report.title, heading: HeadingLevel.TITLE })];
  const width = 11906 - 2 * 1800;
  report.sections.forEach((section, i) => {
    children.push(new Paragraph({ text: `${i + 1}. ${section.title}`, heading: HeadingLevel.HEADING_1, keepNext: true }));
    for (const block of section.blocks) {
      if (block.kind === "paragraph") children.push(...scanParagraphs(block.text, block.label));
      else if (block.kind === "heading") children.push(new Paragraph({ text: block.text, heading: HeadingLevel.HEADING_2, keepNext: true }));
      else {
        const widths = block.widths.map(percent => Math.round(width * percent / 100));
        const rows = [block.headers, ...block.rows].map((row, n) => new TableRow({
          tableHeader: n === 0, cantSplit: true,
          children: row.map((value, j) => new TableCell({ width: { size: widths[j], type: WidthType.DXA },
            shading: n === 0 ? { fill: "DFE8F1" } : undefined, children: scanParagraphs(value, undefined, n === 0) })),
        }));
        children.push(new Table({ width: { size: width, type: WidthType.DXA }, layout: TableLayoutType.FIXED,
          columnWidths: widths, margins: { top: 40, bottom: 40, left: 90, right: 90 }, rows }));
      }
    }
  });
  return Packer.toBlob(new Document({
    title: report.title, styles: { default: { document: { run: { font: { ascii: "Calibri", eastAsia: "等线" }, size: 22 } } } },
    sections: [{ properties: { page: { size: { width: 11906, height: 16838 },
      margin: { top: 1440, bottom: 1440, left: 1800, right: 1800 } } }, children }],
  }));
}

function impactParagraphs(markdown: string) {
  const out: Paragraph[] = [];
  let inCode = false;
  let codeLines: string[] = [];
  const flush = () => {
    if (codeLines.length) {
      out.push(new Paragraph({ children: [], spacing: { after: 0 } }));
      codeLines = [];
    }
  };
  for (const line of markdown.split("\n")) {
    if (/^\s*```/.test(line)) {
      if (inCode) {
        // 代码结束：用一个带底纹的段落块承载
        for (const cl of codeLines) {
          out.push(new Paragraph({
            children: [new TextRun({ text: cl || " ", size: 18, font: "Consolas" })],
            shading: { type: ShadingType.CLEAR, fill: "F5F7FA", color: "auto" },
            indent: { left: convertInchesToTwip(0.2) },
            spacing: { after: 0 },
          }));
        }
        codeLines = [];
        inCode = false;
      } else {
        flush();
        inCode = true;
      }
      continue;
    }
    if (inCode) { codeLines.push(line); continue; }
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      const level = heading[1].length;
      out.push(new Paragraph({
        text: heading[2].replace(/\*\*/g, ""),
        heading: level === 1 ? HeadingLevel.HEADING_2 : level === 2 ? HeadingLevel.HEADING_3 : HeadingLevel.HEADING_4,
        spacing: { before: 200, after: 100 },
      }));
      continue;
    }
    if (/^\s*[-*]\s+/.test(line) || /^\s*\d+\.\s+/.test(line)) {
      out.push(new Paragraph({
        text: line.replace(/^\s*(?:[-*]|\d+\.)\s+/, "").replace(/\*\*/g, ""),
        bullet: { level: 0 }, spacing: { after: 60 },
      }));
      continue;
    }
    if (line.trim() === "") { out.push(new Paragraph({ text: "", spacing: { after: 80 } })); continue; }
    out.push(new Paragraph({
      text: line.replace(/\*\*/g, ""), spacing: { after: 100 },
    }));
  }
  return out;
}

export async function buildReportDocx(review: CodeReviewDetail): Promise<Blob> {
  const { result } = review;
  const findings = [...(result.findings || [])].sort((a, b) =>
    (SEVERITY_LABEL[a.severity] ? Object.keys(SEVERITY_LABEL).indexOf(a.severity) : 99)
    - (SEVERITY_LABEL[b.severity] ? Object.keys(SEVERITY_LABEL).indexOf(b.severity) : 99));
  const children: (Paragraph | Table)[] = [];

  children.push(new Paragraph({
    text: `代码审查报告：${review.title}`,
    heading: HeadingLevel.TITLE,
    alignment: AlignmentType.CENTER,
    spacing: { after: 240 },
  }));
  children.push(infoTable(review));
  children.push(new Paragraph({ text: "", spacing: { after: 160 } }));

  children.push(new Paragraph({ text: "缺陷发现", heading: HeadingLevel.HEADING_1, spacing: { before: 120, after: 120 } }));
  children.push(new Paragraph({
    children: [new TextRun({ text: `共 ${findings.length} 项`, bold: true, size: 22, font: "Microsoft YaHei" })],
    spacing: { after: 160 },
  }));
  if (findings.length === 0) {
    children.push(new Paragraph({ text: "未发现问题。", spacing: { after: 120 } }));
  } else {
    findings.forEach((finding: CodeReviewFinding, index: number) => {
      const label = SEVERITY_LABEL[finding.severity] ?? "未评级";
      const color = SEVERITY_COLOR[finding.severity] ?? "595959";
      const location = finding.path && finding.start_line
        ? `${finding.path}:${finding.start_line}${finding.end_line && finding.end_line > finding.start_line ? `–${finding.end_line}` : ""}`
        : finding.path || "未知位置";
      children.push(new Paragraph({
        children: [
          new TextRun({ text: `${index + 1}. `, bold: true, size: 24, font: "Microsoft YaHei" }),
          new TextRun({ text: `【${label}】`, bold: true, color, size: 24, font: "Microsoft YaHei" }),
          new TextRun({ text: finding.category || "未分类", size: 22, font: "Microsoft YaHei" }),
        ],
        heading: HeadingLevel.HEADING_2,
        spacing: { before: 220, after: 80 },
      }));
      children.push(new Paragraph({
        children: [new TextRun({ text: "位置：", bold: true, size: 20, font: "Microsoft YaHei" }),
          new TextRun({ text: location, size: 20, font: "Consolas" })],
        spacing: { after: 100 },
      }));
      children.push(new Paragraph({
        text: finding.content || "", spacing: { after: 120 },
      }));
      if (finding.suggestion) {
        children.push(new Paragraph({
          children: [new TextRun({ text: "修改建议：", bold: true, size: 20, font: "Microsoft YaHei" })],
          spacing: { after: 60 },
        }));
        children.push(codeBlock(finding.suggestion));
        children.push(new Paragraph({ text: "", spacing: { after: 80 } }));
      }
    });
  }

  children.push(new Paragraph({ children: [new PageBreak()] }));
  children.push(new Paragraph({ text: "变更影响", heading: HeadingLevel.HEADING_1, spacing: { after: 120 } }));
  if (result.impact) {
    children.push(...impactParagraphs(result.impact));
    if (["partial", "incomplete"].includes(result.impact_completion || "")) {
      children.push(new Paragraph({
        children: [new TextRun({ text: "提示：影响分析未完整覆盖本次变更。", italics: true, color: "D48806", size: 20, font: "Microsoft YaHei" })],
        spacing: { before: 120 },
      }));
    }
  } else {
    children.push(new Paragraph({ text: "本次未取得变更影响报告。" }));
  }

  const doc = new Document({
    styles: { default: { document: { run: { font: "Microsoft YaHei", size: 21 } } } },
    sections: [{
      properties: { page: { margin: { top: convertInchesToTwip(0.8), bottom: convertInchesToTwip(0.8), left: convertInchesToTwip(0.9), right: convertInchesToTwip(0.9) } } },
      children,
    }],
  });
  return Packer.toBlob(doc);
}
