import { scanStatuses, type ScanDetail, type ScanExplanation, type ScanKind } from "./codeScan";
import { chineseProse, explainFinding } from "./scanExplanations";

export interface ReportLink { text: string; href: string }
export type ReportText = string | ReportLink[];
export type ReportBlock =
  | { kind: "paragraph"; text: ReportText; label?: string }
  | { kind: "heading"; text: string }
  | { kind: "table"; headers: string[]; rows: ReportText[][]; widths: number[] };
export interface ReportSection { title: string; blocks: ReportBlock[] }
export const scanReportTitle = (kind: ScanKind) => kind === "security" ? "代码安全扫描报告" : "代码性能扫描报告";
const p = (text: ReportText, label?: string): ReportBlock => ({ kind: "paragraph", text, label });
const table = (headers: string[], rows: ReportText[][], widths: number[]): ReportBlock => ({ kind: "table", headers, rows, widths });
const levels = ["高", "中", "低", "提示"];
const levelText = (level: string) => level === "提示" ? level : level + "风险";
const count = (n: unknown): n is number => typeof n === "number" && Number.isSafeInteger(n) && n >= 0;

function diagnostic(text: string): string {
  const translated = text.replace(/Semgrep/gi, "静态规则引擎").replace(/Ruff/gi, "脚本规则引擎")
    .replace(/GitLab|\bGit\b/gi, "代码仓库").replace(/Docker|Kubernetes/gi, "容器服务")
    .replace(/CODE_SCAN_IMAGE/g, "扫描镜像").replace(/HTTP/gi, "网络请求");
  return chineseProse(translated) ? translated : "执行记录含有诊断信息，请检查执行服务和扫描覆盖范围。";
}

interface Issue {
  number: string; level: string; explanation: ScanExplanation; locations: ReportLink[]; hits: number;
}

export function buildScanReport(scan: ScanDetail): { title: string; sections: ReportSection[] } {
  const r = scan.result;
  const security = scan.kind === "security";
  const repo = /^https:\/\//i.test(scan.repository_url) ? scan.repository_url.replace(/\/$/, "") : "";
  const revision = repo && /^[a-f0-9]{40}$/i.test(scan.head_sha) ? `${repo}/-/blob/${scan.head_sha}` : "";
  const files = new Map<string, ReportLink>();
  const groups = new Map<string, Issue>();
  const hits = r.findings ?? [];
  for (const f of hits) {
    const level = levels.includes(f.severity) ? f.severity : "提示";
    const key = JSON.stringify([f.rule, level]);
    let issue = groups.get(key);
    if (!issue) {
      issue = { number: "", level, explanation: explainFinding(scan, f), locations: [], hits: 0 };
      groups.set(key, issue);
    }
    issue.hits++;
    const path = f.path.replace(/^\.\//, "");
    if (!path || path.split("/").some(part => !part || part === ".." || part === ".")) continue;
    let file = files.get(path);
    if (!file) {
      file = { text: path, href: revision ? `${revision}/${path.split("/").map(encodeURIComponent).join("/")}` : "" };
      files.set(path, file);
    }
    const line = count(f.line) && f.line > 0;
    const location = { text: line ? `${path}:${f.line}` : path,
      href: file.href && line ? `${file.href}#L${f.line}` : file.href };
    if (!issue.locations.some(loc => loc.text === location.text)) issue.locations.push(location);
  }
  const issues = [...groups.values()].sort((a, b) => levels.indexOf(a.level) - levels.indexOf(b.level) || b.hits - a.hits);
  issues.forEach((issue, i) => { issue.number = (security ? "安" : "性") + String(i + 1).padStart(2, "0"); });
  const knownTotal = count(r.total);
  const total = knownTotal ? r.total! : hits.length;
  const limited = total > hits.length;
  const conclusions: ReportBlock[] = [];
  if (!knownTotal && !hits.length) conclusions.push(p("此次执行未取得可统计的扫描结果。"));
  else if (!total) conclusions.push(p(count(r.file_count) && r.file_count > 0
    ? `已检查的代码未触发本次${security ? "安全" : "性能"}规则。` : "没有可供评估的规则命中记录。"));
  else {
    conclusions.push(p(`本次记录了 ${total} 处规则命中。${limited ? "已保留的" : "其中"} ${hits.length} 处可按规则和严重程度归为 ${issues.length} 类问题。`));
    if (issues.length) conclusions.push(p(`建议优先复核“${issues[0].explanation.标题}”，规则评定为${levelText(issues[0].level)}，涉及 ${issues[0].hits} 处命中。`));
  }
  if (chineseProse(r.summary)) conclusions.push(p(r.summary, "模型解读"));
  if (scan.error) conclusions.push(p(diagnostic(scan.error), "执行情况"));
  const date = (scan.finished_at || scan.created_at).match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  const metadata: ReportText[][] = [
    ["扫描对象", repo ? [{ text: repo.split("/").slice(3).join("/") || "打开代码仓库", href: repo }] : "仓库地址不可用"],
    ["扫描分支", repo && scan.branch ? [{ text: scan.branch,
      href: `${repo}/-/tree/${scan.branch.split("/").map(encodeURIComponent).join("/")}` }] : "未记录"],
    ["扫描版本", revision ? [{ text: scan.head_sha, href: `${repo}/-/commit/${scan.head_sha}` }] : "未取得提交记录"],
    ["执行状态", scanStatuses[scan.status][0]], ["报告时间", date ? `${date[1]}年${date[2]}月${date[3]}日 ${date[4]}时${date[5]}分` : "未记录"],
    ["检查方式", security ? "静态安全审计规则" : "脚本性能规则和多语言性能规则"],
    ["扫描文件", count(r.file_count) ? `${r.file_count} 个` : "未取得统计"],
    ["原始命中", knownTotal ? `${total} 处` : "未取得统计"],
  ];
  const summary = [...conclusions, table(["项目", "结果"], metadata, [24, 76])];
  if (hits.length || (knownTotal && !total && scan.status === "completed")) summary.push(table(["严重程度", "问题类别", limited ? "已保留命中" : "规则命中数"], levels.map(level => {
    const subset = issues.filter(i => i.level === level);
    return [levelText(level), String(subset.length), String(subset.reduce((n, i) => n + i.hits, 0))];
  }), [36, 32, 32]));
  const details: ReportBlock[] = [];
  for (const i of issues) {
    details.push({ kind: "heading", text: `${i.number}　${i.explanation.标题}` },
      p(levelText(i.level), "严重程度"),
      p(i.locations.length ? i.locations : "执行记录未提供可定位的源码位置。", "代码位置"),
      p(i.explanation.影响, "潜在影响"), p(i.explanation.建议, "优化建议"));
    if (security) details.push(p(i.explanation.验证, "复核方法"));
  }
  if (!issues.length) details.push(p(knownTotal && !total ? "没有需要列出的问题明细。" : "本次未取得可展示的问题明细。"));
  const limits = [p(security ? "严重程度来自静态规则，实际风险还取决于输入来源、调用权限和已有保护。扫描未覆盖运行环境的安全配置。"
    : "影响来自静态代码分析。延迟、吞吐量和峰值内存需要在相同输入与运行环境下实测。")];
  for (const note of r.notes || []) limits.push(p(diagnostic(note)));
  if (limited) limits.push(p(`问题明细基于已保留的 ${hits.length} 处命中，剩余 ${total - hits.length} 处没有位置明细。`));
  const plan = issues.length ? [table(["顺序", "问题", "优先动作"], issues.map((i, index) =>
    [String(index + 1), i.number + "　" + i.explanation.标题, i.explanation.建议]), [10, 36, 54])]
    : [p("目前没有可按优先级排列的事项。")];
  const sections: ReportSection[] = [];
  const add = (heading: string, blocks: ReportBlock[]) => sections.push({ title: heading, blocks });
  add("扫描摘要", summary);
  add("问题明细", details);
  if (security) {
    const clear = (r.checks || []).filter(c => c.complete && c.files > 0 && c.hits === 0 && chineseProse(c.name));
    if (clear.length) add("已检查且未发现问题的项", clear.map(c => p(`${c.name}检查了 ${c.files} 个文件，未产生规则命中。`)));
  }
  add(security ? "修复优先级" : "建议实施顺序", plan);
  if (!security) add("验证计划", issues.length ? [table(["验证对象", "方法与判定依据"], issues.map(i =>
    [i.number + "　" + i.explanation.标题, i.explanation.验证]), [37, 63])]
    : [p("如需判断运行性能，选取代表性输入，记录响应时间及峰值内存，建立比较基线。")]);
  add(security ? "扫描范围与局限" : "扫描结论与限制", limits);
  if (security) add("复核步骤", [p("打开本次提交，按问题编号定位代码位置，核对触发条件和调用路径。修复后在目标分支重新运行安全检查，对照提交记录和命中位置复核结果。")]);
  else if (files.size) add("关键文件索引", [p([...files.values()])]);
  return { title: scanReportTitle(scan.kind), sections };
}
