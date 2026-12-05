export interface RecordedAction {
  name: string;
  detail: string;
  action: Record<string, string | number>;
}

const MAX_TEXT = 80;
const BOUND = "__automationRecorderBound";

export function startUrlFromSteps(steps: string) {
  const match = steps.replace(/\n/g, " ").match(/https?:\/\/[^\s，。,;；]+/i);
  return match ? match[0].replace(/[)，。）】\]]+$/g, "") : "";
}

export function attachRecorder(win: Window, onAction: (action: RecordedAction) => void, onNavigate?: (url: string) => void) {
  const doc = win.document;
  const marked = win as Window & { [BOUND]?: boolean };
  if (marked[BOUND]) return () => undefined;
  marked[BOUND] = true;

  const send = (kind: string, payload: Record<string, string> = {}) => {
    const action: Record<string, string> = { kind, ...payload };
    onAction({ name: actionName(action), detail: "-", action });
  };
  const textOf = (el: Element | null) => ((el as HTMLElement | null)?.innerText || el?.textContent || (el as HTMLInputElement | null)?.value || "").replace(/\s+/g, " ").trim().slice(0, 40);
  const labelOf = (el: Element | null) => ((el?.getAttribute("aria-label") || el?.getAttribute("placeholder") || el?.getAttribute("name") || "").trim());
  const rowText = (el: Element | null) => {
    const row = el?.closest("tr, [role='row'], .ant-table-row");
    if (!row) return "";
    const cell = row.querySelector("td, [role='cell'], .ant-table-cell");
    return textOf(cell) || textOf(row).split(" ")[0] || "";
  };
  const absolute = (url: string | URL | undefined | null) => {
    if (!url) return "";
    try {
      return new URL(String(url), win.location.href).href;
    } catch {
      return String(url);
    }
  };
  const openInWindow = (url: string) => {
    const href = absolute(url);
    if (!href) return;
    send("switch_tab", { url: href });
    if (onNavigate) onNavigate(href);
    else win.location.href = href;
  };

  const originalOpen = win.open.bind(win);
  win.open = (url?: string | URL, _target?: string, _features?: string) => {
    const href = absolute(url);
    if (href) openInWindow(href);
    return win;
  };

  const onClick = (event: Event) => {
    const target = event.target as Element | null;
    const link = target?.closest("a[href]") as HTMLAnchorElement | null;
    if (link && (link.target === "_blank" || (event as MouseEvent).metaKey || (event as MouseEvent).ctrlKey)) {
      event.preventDefault();
      event.stopPropagation();
      const text = textOf(link) || textOf(target);
      if (text) send("click", { text });
      openInWindow(link.href);
      return;
    }
    const el = target?.closest("a,button,[role='button'],.ant-btn,label") || target;
    const text = textOf(el) || textOf(target);
    if (!text) return;
    const within = rowText(el);
    send("click", within ? { text, within } : { text });
  };
  const onDblClick = (event: Event) => {
    const text = textOf(event.target as Element | null);
    if (text) send("dblclick", { text });
  };
  const onChange = (event: Event) => {
    const el = event.target as HTMLInputElement | null;
    if (!el || el.value == null) return;
    send("fill", { field: labelOf(el) || textOf(el.labels?.[0] || null) || "输入框", value: String(el.value).slice(0, MAX_TEXT) });
  };
  const onKey = (event: KeyboardEvent) => {
    if (event.key === "Enter" || event.key === "Tab" || event.key === "Escape") send("press", { key: event.key });
  };
  doc.addEventListener("click", onClick, true);
  doc.addEventListener("dblclick", onDblClick, true);
  doc.addEventListener("change", onChange, true);
  doc.addEventListener("keydown", onKey, true);
  return () => {
    marked[BOUND] = false;
    win.open = originalOpen;
    doc.removeEventListener("click", onClick, true);
    doc.removeEventListener("dblclick", onDblClick, true);
    doc.removeEventListener("change", onChange, true);
    doc.removeEventListener("keydown", onKey, true);
  };
}

export function mergeAction(list: RecordedAction[], next: RecordedAction) {
  const previous = list[list.length - 1];
  if (previous && JSON.stringify(previous.action) === JSON.stringify(next.action)) return list;
  if (previous && previous.action.kind === "fill" && next.action.kind === "fill" && previous.action.field === next.action.field) {
    return [...list.slice(0, -1), next];
  }
  return [...list, next];
}

export function toPlaywright(actions: RecordedAction[]) {
  const lines = ["from playwright.sync_api import sync_playwright", "", "", "def replay(page):"];
  if (!actions.length) lines.push("    pass");
  for (const item of actions) {
    const action = item.action;
    if (action.kind === "goto") lines.push(`    page.goto(${JSON.stringify(action.url)}, wait_until='domcontentloaded')`);
    else if (action.kind === "fill") lines.push(`    page.get_by_label(${JSON.stringify(action.field)}).fill(${JSON.stringify(action.value)})`);
    else if (action.kind === "press") lines.push(`    page.keyboard.press(${JSON.stringify(action.key)})`);
    else if (action.kind === "switch_tab") lines.push("    page = page.context.pages[-1]");
    else if (action.kind === "dblclick") lines.push(`    page.get_by_text(${JSON.stringify(action.text)}).first.dblclick()`);
    else if (action.within) lines.push(`    page.locator('tr', has_text=${JSON.stringify(action.within)}).get_by_text(${JSON.stringify(action.text)}).first.click()`);
    else lines.push(`    page.get_by_text(${JSON.stringify(action.text)}).first.click()`);
  }
  lines.push(
    "",
    "",
    "def main():",
    "    with sync_playwright() as playwright:",
    "        browser = playwright.chromium.launch(headless=True)",
    "        page = browser.new_page(viewport={'width': 1440, 'height': 900})",
    "        replay(page)",
    "        page.screenshot(path='result.png', full_page=True)",
    "        browser.close()",
    "",
    "",
    "if __name__ == '__main__':",
    "    main()",
    "",
  );
  return lines.join("\n");
}

function actionName(action: Record<string, string>) {
  if (action.kind === "goto") return `打开 ${action.url || ""}`;
  if (action.kind === "fill") return `填写 ${action.field || ""}`;
  if (action.kind === "press") return `按下 ${action.key || ""}`;
  if (action.kind === "switch_tab") return "切换到新标签页";
  if (action.kind === "dblclick") return `双击 ${action.text || ""}`;
  return `点击 ${action.text || ""}`;
}
