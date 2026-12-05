/** Restyle Harness to the autotest console palette, and only inside an embedding frame. */
import { timingSafeEqual } from "node:crypto";
import { lstat, mkdir, readdir, rm, symlink } from "node:fs/promises";
import { join } from "node:path";

export const name = "platform-theme";
export const inject = ["webServer", "sessions", "workspaceRegistry", "sessionController", "directoryPicker"];

const SESSION_ID = /^session-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const DELETE_PATH = "/autotest/session-delete";
const RENAME_PATH = "/autotest/session-rename";
const WORKSPACE_ENSURE_PATH = "/autotest/workspace-ensure";
const WORKSPACE_SESSION_PATH = "/autotest/workspace-session";
const USERNAME = /^[A-Za-z]{3,32}$/;
const SHARED_SKILLS = "/data/workspace/.dsh/skills";

const SNIPPET = `<style data-autotest-platform-theme>
html:root {
  color-scheme: dark;
  --dsw-font-family: "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
  --dsw-static-deepseek-50: #e7fbff;
  --dsw-static-deepseek-100: #c8f4ff;
  --dsw-static-deepseek-200: #9aeaff;
  --dsw-static-deepseek-300: #6ceeff;
  --dsw-static-deepseek-400: #3adfff;
  --dsw-static-deepseek-450: #20d8ff;
  --dsw-static-deepseek-500: #12b9db;
  --dsw-static-deepseek-600: #078db3;
  --dsw-static-deepseek-800: #0c3c52;
  --dsw-static-deepseek-900: #082838;
}
html body[data-ds-dark-theme] {
  --dsw-alias-bg-base: #040b16;
  --dsw-alias-bg-layer-1: #08182a;
  --dsw-alias-bg-layer-2: #0b2136;
  --dsw-alias-bg-layer-3: #0e2a43;
  --dsw-alias-bg-overlay: #0c2438;
  --dsw-alias-bg-module-platform: #071525;
  --dsw-alias-bg-skeleton: rgba(32, 216, 255, 0.08);
  --dsw-alias-border-l1: rgba(65, 143, 182, 0.18);
  --dsw-alias-border-l2: rgba(65, 143, 182, 0.28);
  --dsw-alias-border-l2-darkmode-thin: rgba(65, 143, 182, 0.22);
  --dsw-alias-border-l3: rgba(42, 181, 225, 0.32);
  --dsw-alias-border-l4: rgba(32, 216, 255, 0.48);
  --dsw-alias-border-inverted: rgba(116, 219, 255, 0.08);
  --dsw-alias-border-inverted2: rgba(116, 219, 255, 0.12);
  --dsw-alias-brand-primary: #20d8ff;
  --dsw-alias-brand-primary-new-colorprimary-new-color: #20d8ff;
  --dsw-alias-brand-text: #8beaff;
  --dsw-alias-label-primary: #e4f8ff;
  --dsw-alias-label-primary-dimmed: #c5e6f4;
  --dsw-alias-label-primary-bluish: #daf3ff;
  --dsw-alias-label-secondary: #87a5bb;
  --dsw-alias-label-tertiary: #5d94aa;
  --dsw-alias-label-caption: #58768e;
  --dsw-alias-label-primary-foreground: #f4fdff;
  --dsw-alias-button-primary-fill: #12b9db;
  --dsw-alias-button-primary-hover: #21d7ed;
  --dsw-alias-button-primary-dimmed: #0c4e68;
  --dsw-alias-button-info-fill: #14b7d6;
  --dsw-alias-button-info-hover: #3adfff;
  --dsw-alias-button-elevated-fill: #0b2136;
  --dsw-alias-button-floating-fill: #08182a;
  --dsw-alias-button-floating-hover: rgba(32, 216, 255, 0.12);
  --dsw-alias-button-ghost-active-fill: rgba(20, 164, 208, 0.22);
  --dsw-alias-button-ghost-active-hover: rgba(32, 216, 255, 0.16);
  --dsw-alias-button-ghost-active-border: rgba(81, 222, 255, 0.4);
  --dsw-alias-interactive-bg-hover: rgba(32, 216, 255, 0.08);
  --dsw-alias-interactive-bg-hover-accent: rgba(32, 216, 255, 0.16);
  --dsw-alias-interactive-bg-hover-solid: #0e2a43;
  --dsw-alias-interactive-bg-active: rgba(20, 164, 208, 0.28);
  --dsw-alias-state-success-primary: #24dfa5;
  --dsw-alias-state-warn-primary: #ffba61;
  --dsw-alias-state-error-primary: #ff6f91;
  --dsw-specific-sidebar-fill: #061425;
  --dsw-specific-sidebar-nav-item-hover: rgba(32, 216, 255, 0.08);
  --dsw-specific-sidebar-nav-item-active: rgba(20, 164, 208, 0.28);
  --dsw-specific-sidebar-nav-item-active-accent: rgba(32, 216, 255, 0.2);
  --dsw-specific-input-major: #07111f;
  --dsw-specific-bubble: #0b2136;
  --dsw-specific-bubble-highlight: #0e2a43;
  --dsw-specific-menu: #0c2438;
  --dsw-specific-selector: #0b2136;
  --dsw-specific-tip: #0b2136;
  --dsw-alias-markdown-code-block: #071018;
  --dsw-alias-markdown-code-block-banner: #0b2136;
  --dsw-alias-markdown-inline-code: #0e2a43;
  --dsw-alias-scrollbar-bg-l1: rgba(47, 129, 166, 0.55);
  --dsw-alias-scrollbar-bg-l2: rgba(47, 129, 166, 0.4);
  --dsw-alias-scrollbar-hover-l1: rgba(32, 216, 255, 0.7);
  --dsw-alias-scrollbar-hover-l2: rgba(32, 216, 255, 0.55);
  background:
    linear-gradient(rgba(30, 134, 177, 0.045) 1px, transparent 1px),
    linear-gradient(90deg, rgba(30, 134, 177, 0.045) 1px, transparent 1px),
    radial-gradient(circle at 84% 0%, rgba(32, 132, 255, 0.16), transparent 28%),
    #040b16;
  background-size: 36px 36px, 36px 36px, auto, auto;
  color: #daf3ff;
}
[data-autotest-hide] { display: none !important; }
html[data-autotest-embed],
html[data-autotest-embed] body,
html[data-autotest-embed] [data-autotest-frame] {
  overflow-x: hidden !important;
}
html[data-autotest-embed] [data-row-key^="session:"] {
  display: flex;
  align-items: center;
  justify-content: flex-start !important;
  width: 100% !important;
  max-width: 100% !important;
  min-width: 0 !important;
  margin-left: 0 !important;
  box-sizing: border-box;
  padding-inline-start: 10px !important;
  padding-inline-end: 8px !important;
  overflow: hidden;
}
html[data-autotest-embed] [data-row-key^="session:"] button[aria-label$="的操作"],
html[data-autotest-embed] [data-row-key^="session:"] button[aria-label="归档会话"],
html[data-autotest-embed] [data-row-key^="session:"] button[aria-label="取消归档"] {
  display: none !important;
}
html[data-autotest-embed] button[aria-label="置顶会话"],
html[data-autotest-embed] button[aria-label="取消置顶"],
html[data-autotest-embed] button[aria-label="Pin session"],
html[data-autotest-embed] button[aria-label="Unpin session"],
html[data-autotest-embed] [class*="_pinIndicator"] {
  display: none !important;
}
html[data-autotest-embed] [data-row-key^="session:"] [class*="_time"],
html[data-autotest-embed] [data-row-key^="session:"] [class*="_rowActions"] {
  display: none !important;
}
html[data-autotest-embed] [data-autotest-frame]:not([data-sidebar-drawer]) {
  grid-template-columns: minmax(0, 1fr) 8px minmax(0px, 0px) !important;
  transition: grid-template-columns 160ms ease;
  min-width: 0 !important;
  overflow: hidden !important;
}
html[data-autotest-embed] [data-autotest-frame][data-autotest-open]:not([data-sidebar-drawer]) {
  grid-template-columns: minmax(0, 1fr) 280px minmax(0px, 0px) !important;
}
html[data-autotest-embed] [data-autotest-sidebar-col] {
  grid-area: 1 / 2 !important;
  width: 100% !important;
  max-width: 100% !important;
  min-width: 0 !important;
  justify-self: stretch !important;
  transform: none !important;
  border-right: none !important;
  border-left: 0.5px solid var(--dsw-alias-border-l3);
  overflow-x: hidden !important;
  overflow-y: auto;
  scrollbar-width: none;
}
html[data-autotest-embed] [data-autotest-sidebar-col]::-webkit-scrollbar {
  width: 0;
  height: 0;
}
html[data-autotest-embed] [data-autotest-sidebar-col] * {
  min-width: 0 !important;
}
html[data-autotest-embed] [data-autotest-sidebar-root] {
  width: 100% !important;
  max-width: 100% !important;
  align-items: stretch !important;
  margin: 0 !important;
}
html[data-autotest-embed] [data-autotest-new-session] {
  align-self: center;
  display: inline-flex !important;
  justify-content: center;
  align-items: center;
  width: calc(100% - 16px);
  max-width: 264px;
  margin: 10px auto;
}
html[data-autotest-embed] [data-autotest-sidebar-col]:not([data-autotest-open]) [data-autotest-new-session] {
  display: none !important;
}
html[data-autotest-embed] [data-autotest-workspace] {
  display: none !important;
}
html[data-autotest-embed] [data-autotest-workspace-name] {
  order: 1;
  flex: 1 1 auto;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
html[data-autotest-embed] [data-autotest-workspace-name] span {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
html[data-autotest-embed] [data-autotest-folder] { order: 2; flex: none; min-width: 16px !important; }
html[data-autotest-embed] [data-autotest-folder] svg { width: 16px; height: 16px; min-width: 16px !important; }
html[data-autotest-embed] [data-autotest-workspace-actions] { order: 3; flex: none; }
html[data-autotest-embed] [data-autotest-workspace-header] { display: none !important; }
html[data-autotest-embed] [data-autotest-sidebar-col]:not([data-autotest-open]) [data-autotest-section-label],
html[data-autotest-embed] [data-autotest-sidebar-col]:not([data-autotest-open]) [data-autotest-section-tool],
html[data-autotest-embed] [data-autotest-sidebar-col]:not([data-autotest-open]) [data-autotest-workspace],
html[data-autotest-embed] [data-autotest-sidebar-col]:not([data-autotest-open]) [data-autotest-workspace-name],
html[data-autotest-embed] [data-autotest-sidebar-col]:not([data-autotest-open]) [data-autotest-workspace-actions],
html[data-autotest-embed] [data-autotest-sidebar-col]:not([data-autotest-open]) [data-row-key^="session:"] {
  display: none !important;
}
html[data-autotest-embed] [data-autotest-center-col] {
  grid-area: 1 / 1 !important;
}
html[data-autotest-embed] [data-autotest-session-actions] {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex: none;
}
html[data-autotest-embed] button[data-autotest-rename],
html[data-autotest-embed] button[data-autotest-delete] {
  flex: none;
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: #8beaff;
  cursor: pointer;
}
html[data-autotest-embed] button[data-autotest-rename]:hover {
  background: rgba(32, 216, 255, 0.14);
}
html[data-autotest-embed] button[data-autotest-delete] {
  color: #ff6f91;
}
html[data-autotest-embed] [data-autotest-prompt] {
  width: 100%;
  box-sizing: border-box;
  height: 36px;
  margin: 0 0 16px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid rgba(65, 143, 182, 0.45);
  background: #07111f;
  color: #e4f8ff;
  font-size: 14px;
  outline: none;
}
html[data-autotest-embed] [data-autotest-confirm] {
  position: fixed;
  inset: 0;
  z-index: 10000;
  display: grid;
  place-items: center;
  background: rgba(3, 8, 19, 0.62);
}
html[data-autotest-embed] [data-autotest-confirm-card] {
  width: min(360px, calc(100vw - 48px));
  padding: 20px 20px 16px;
  border-radius: 12px;
  background: #0c2438;
  border: 1px solid rgba(65, 143, 182, 0.28);
  color: #e4f8ff;
  box-shadow: 0 16px 40px rgba(0, 0, 0, 0.35);
}
html[data-autotest-embed] [data-autotest-confirm-text] {
  margin: 0 0 18px;
  font-size: 14px;
  line-height: 22px;
}
html[data-autotest-embed] [data-autotest-confirm-actions] {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
html[data-autotest-embed] [data-autotest-confirm-actions] button {
  min-width: 72px;
  height: 32px;
  border: 0;
  border-radius: 8px;
  cursor: pointer;
  font-size: 14px;
}
html[data-autotest-embed] [data-autotest-confirm-ok] {
  background: #12b9db;
  color: #041018;
}
html[data-autotest-embed] [data-autotest-confirm-cancel] {
  background: rgba(32, 216, 255, 0.12);
  color: #daf3ff;
}
html[data-autotest-embed] [data-autotest-hero-title] {
  color: #e4f8ff;
  font-size: 28px;
  font-weight: 600;
  letter-spacing: 0.04em;
}
html[data-autotest-embed] [data-autotest-picker] {
  width: min(340px, calc(100vw - 48px)) !important;
  min-width: 0 !important;
  max-width: min(340px, calc(100vw - 48px)) !important;
}
html[data-autotest-embed] [data-autotest-picker-row] {
  width: 100% !important;
  max-width: 100% !important;
  overflow: hidden !important;
}
html[data-autotest-embed] [data-autotest-picker-row] > :first-child {
  flex: 1 1 auto !important;
  width: 100% !important;
  max-width: 100% !important;
  min-width: 0 !important;
}
html[data-autotest-embed] [data-autotest-picker-extra] {
  display: none !important;
}
html[data-autotest-embed]:not(:has([data-autotest-open])) [role="menu"] {
  display: none !important;
}
</style>
<script data-autotest-platform-theme>(function () {
  if (window.top === window.self) return;
  document.documentElement.setAttribute("data-autotest-embed", "");
  var autotestOwner = "";
  var autotestSession = "";
  try {
    var hash = new URLSearchParams((location.hash || "").replace(/^#/, ""));
    autotestOwner = (hash.get("autotestUser") || "").trim();
    autotestSession = hash.get("autotestSession") || "";
  } catch (error) {}
  var forcedSession = /^session-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(autotestSession);
  try {
    if (forcedSession) {
      localStorage.setItem("dsh.sessions.current", JSON.stringify({ sessionId: autotestSession }));
    } else {
      ["localStorage", "sessionStorage"].forEach(function (kind) {
        var store = window[kind];
        if (!store) return;
        var keys = [];
        for (var index = 0; index < store.length; index += 1) keys.push(store.key(index));
        keys.forEach(function (key) {
          if (key && key.indexOf("dsh.sessions.current") !== -1) store.removeItem(key);
        });
      });
    }
  } catch (error) {}
  var lock = function () {
    if (!document.body) return;
    if (!document.body.hasAttribute("data-ds-dark-theme")) {
      document.body.setAttribute("data-ds-dark-theme", "");
    }
  };
  var chromeFrame = 0;
  var hideChrome = function () {
    if (chromeFrame) return;
    chromeFrame = window.requestAnimationFrame(function () {
      chromeFrame = 0;
      hideChromeNow();
    });
  };
  var hideChromeNow = function () {
    document.querySelectorAll('[data-slot="sidebar.brand.mark"]').forEach(function (slot) {
      var row = slot.closest("button");
      if (row && row.parentElement) row.parentElement.setAttribute("data-autotest-hide", "");
    });
    document.querySelectorAll("nav").forEach(function (nav) {
      var label = nav.getAttribute("aria-label") || "";
      if (label === "全局面板" || label === "Global panels") nav.setAttribute("data-autotest-hide", "");
    });
    document.querySelectorAll('[data-slot="sidebar.settings"]').forEach(function (node) {
      var foot = node.parentElement && node.parentElement.parentElement;
      (foot || node).setAttribute("data-autotest-hide", "");
    });
    document.querySelectorAll('[data-slot="conversation.session.header"]').forEach(function (node) {
      var bar = node.parentElement;
      if (bar && (bar.tagName === "HEADER" || bar.hasAttribute("data-window-drag"))) {
        bar.setAttribute("data-autotest-hide", "");
      } else {
        node.setAttribute("data-autotest-hide", "");
      }
    });
    document.querySelectorAll([
      'button[aria-label="视图选项"]',
      'button[aria-label="View options"]',
      'button[aria-label^="访问模式"]',
      'button[aria-label^="选择模型"]'
    ].join(",")).forEach(function (node) {
      node.setAttribute("data-autotest-hide", "");
    });
    document.querySelectorAll('[data-slot="conversation.hero.workspace"], [data-slot="conversation.hero.agentPreset"]').forEach(function (node) {
      var row = node.parentElement;
      if (row) row.setAttribute("data-autotest-hide", "");
    });
    document.querySelectorAll('[data-slot="conversation.hero.options"], [data-slot="conversation.input.permission"], [data-slot="conversation.input.model"]').forEach(function (node) {
      node.setAttribute("data-autotest-hide", "");
    });
    try { rewriteHero(); } catch (error) {}
    try { rewriteComposerPlaceholder(); } catch (error) {}
    try { placeSidebar(); } catch (error) {}
    try { markWorkspaces(); } catch (error) {}
    try { hideReveal(); } catch (error) {}
    try { hideDirectoryPicker(); } catch (error) {}
    document.querySelectorAll([
      'button[aria-label="添加工作区"]',
      'button[aria-label="Add workspace"]',
      'button[aria-label="搜索会话"]',
      'button[aria-label="Search sessions"]'
    ].join(",")).forEach(function (button) {
      button.setAttribute("data-autotest-hide", "");
    });
    document.querySelectorAll('button[aria-label="新建会话"]').forEach(function (button) {
      if (button.querySelector('[data-slot="sidebar.brand.mark"]')) return;
      button.setAttribute("data-autotest-new-session", "");
      if (button.parentElement) button.parentElement.setAttribute("data-autotest-sidebar-root", "");
    });
    document.querySelectorAll('[data-row-key^="session:"]').forEach(ensureDelete);
  };
  var rewriteHero = function () {
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    var hits = [];
    var node;
    while ((node = walker.nextNode())) {
      if ((node.nodeValue || "").indexOf("探索未至之境") !== -1) hits.push(node);
    }
    hits.forEach(function (textNode) {
      var title = textNode.parentElement;
      if (!title || title.getAttribute("data-autotest-hero") === "done") return;
      title.setAttribute("data-autotest-hero", "done");
      title.setAttribute("data-autotest-hide", "");
      var group = title.parentElement;
      var headline = group && group.parentElement;
      if (headline && headline.firstElementChild && headline.firstElementChild !== group) {
        headline.firstElementChild.setAttribute("data-autotest-hide", "");
      }
      if (title.nextElementSibling) title.nextElementSibling.setAttribute("data-autotest-hide", "");
      if (group && !group.querySelector("[data-autotest-hero-title]")) {
        var replacement = document.createElement("span");
        replacement.setAttribute("data-autotest-hero-title", "");
        replacement.textContent = "测无止境~";
        group.appendChild(replacement);
      }
    });
  };
  var rewriteComposerPlaceholder = function () {
    var next = "请描述你的需求";
    var match = function (value) {
      var text = (value || "").replace(/\s+/g, "");
      return text === "选择一个工作区开始" || text === "Chooseaworkspacetostart";
    };
    var node = document.querySelector("[data-composer-placeholder]");
    if (node && match(node.textContent) && node.textContent !== next) node.textContent = next;
    document.querySelectorAll("[data-placeholder]").forEach(function (field) {
      var current = field.getAttribute("data-placeholder") || "";
      if (match(current) && current !== next) field.setAttribute("data-placeholder", next);
    });
  };
  var placeSidebar = function () {
    var anchor = document.querySelector('[data-slot="sidebar.workspaces"]');
    if (!anchor) return;
    var col = anchor;
    while (col.parentElement && (col.parentElement.style.gridTemplateColumns || "").indexOf("minmax") === -1) {
      col = col.parentElement;
      if (col === document.body) return;
    }
    var frame = col.parentElement;
    if (!frame) return;
    frame.setAttribute("data-autotest-frame", "");
    col.setAttribute("data-autotest-sidebar-col", "");
    if (col.nextElementSibling) col.nextElementSibling.setAttribute("data-autotest-center-col", "");
    if (col.getAttribute("data-autotest-rail") === "1") return;
    col.setAttribute("data-autotest-rail", "1");
    var closeFloatingMenu = function () {
      if (!document.querySelector('[role="menu"]')) return;
      var target = document.querySelector("[data-autotest-center-col]") || document.body;
      target.dispatchEvent(new PointerEvent("pointerdown", {
        bubbles: true,
        cancelable: true,
        pointerId: 1,
        pointerType: "mouse",
        button: 0
      }));
    };
    var setOpen = function (open) {
      if (open) {
        col.setAttribute("data-autotest-open", "");
        frame.setAttribute("data-autotest-open", "");
      } else {
        col.removeAttribute("data-autotest-open");
        frame.removeAttribute("data-autotest-open");
        closeFloatingMenu();
      }
    };
    var insideMenu = function (node) {
      return !!(node && node.closest && node.closest('[role="menu"]'));
    };
    col.addEventListener("mouseenter", function () { setOpen(true); });
    col.addEventListener("mouseleave", function (event) {
      if (insideMenu(event.relatedTarget)) return;
      setOpen(false);
    });
    document.addEventListener("mouseout", function (event) {
      var menu = event.target && event.target.closest && event.target.closest('[role="menu"]');
      if (!menu) return;
      var next = event.relatedTarget;
      if (next && (menu.contains(next) || col.contains(next))) return;
      setOpen(false);
    });
  };
  var markWorkspaces = function () {
    document.querySelectorAll('[data-row-key^="workspace:"]').forEach(function (row) {
      row.setAttribute("data-autotest-workspace", "");
      var spans = row.querySelectorAll(":scope > span");
      if (spans[0]) spans[0].setAttribute("data-autotest-folder", "");
      if (spans[1]) spans[1].setAttribute("data-autotest-hide", "");
      var fullName = "";
      if (spans[2]) {
        spans[2].setAttribute("data-autotest-workspace-name", "");
        fullName = (spans[2].textContent || "").replace(/\s+/g, " ").trim();
        if (fullName) spans[2].setAttribute("title", fullName);
      }
      var named = row.querySelector("button[aria-label*='“']");
      if (named) {
        var quoted = (named.getAttribute("aria-label") || "").match(/“([^”]+)”/);
        if (quoted && quoted[1]) fullName = quoted[1];
      }
      if (spans[3]) spans[3].setAttribute("data-autotest-workspace-actions", "");
      var section = row;
      while (section.parentElement && section.parentElement.querySelectorAll('[data-row-key^="workspace:"]').length < 2) {
        section = section.parentElement;
      }
      if (autotestOwner && fullName && fullName !== autotestOwner) {
        section.setAttribute("data-autotest-hide", "");
      } else if (fullName) {
        section.removeAttribute("data-autotest-hide");
        var wrap = row.parentElement;
        if (wrap && wrap !== section) wrap.setAttribute("data-autotest-hide", "");
        if (autotestOwner && fullName === autotestOwner && row.getAttribute("aria-expanded") === "false") {
          var now = Date.now();
          if (now - lastWorkspaceExpand > 1000) {
            lastWorkspaceExpand = now;
            row.click();
          }
        }
      }
    });
    var root = document.querySelector("[data-autotest-sidebar-col]") || document.body;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    var textNode;
    while ((textNode = walker.nextNode())) {
      if ((textNode.nodeValue || "").trim() !== "工作区") continue;
      var label = textNode.parentElement;
      if (!label || label.getAttribute("data-autotest-section-label") === "1") continue;
      label.setAttribute("data-autotest-section-label", "1");
      var header = label.parentElement;
      if (!header) continue;
      header.setAttribute("data-autotest-workspace-header", "");
      header.querySelectorAll(":scope > button").forEach(function (button) {
        button.setAttribute("data-autotest-section-tool", "");
      });
    }
  };
  var hideReveal = function () {
    var labels = {
      "在文件夹显示": 1,
      "在 Finder 显示": 1,
      "在 Finder 中显示": 1,
      "Show in folder": 1,
      "Show in Finder": 1
    };
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    var node;
    while ((node = walker.nextNode())) {
      if (!labels[(node.nodeValue || "").trim()]) continue;
      var item = node.parentElement;
      while (item && item !== document.body && item.getAttribute("role") !== "menuitem" && item.tagName !== "BUTTON") {
        item = item.parentElement;
      }
      if (item && item !== document.body) item.setAttribute("data-autotest-hide", "");
    }
  };
  var hideDirectoryPicker = function () {
    document.querySelectorAll([
      'button[aria-label="编辑路径"]',
      'button[aria-label="Edit path"]',
      'input[aria-label="编辑路径"]',
      'input[aria-label="Edit path"]'
    ].join(",")).forEach(function (node) {
      if (node.parentElement) node.parentElement.setAttribute("data-autotest-hide", "");
    });
    var titles = { "选择工作区目录": 1, "Select Workspace Directory": 1 };
    var hiddenLabels = { "显示隐藏文件": 1, "Show hidden files": 1 };
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    var node;
    var dialogs = [];
    while ((node = walker.nextNode())) {
      if (!titles[(node.nodeValue || "").trim()]) continue;
      var box = node.parentElement;
      while (box && box !== document.body && !box.querySelector('[role="list"]')) box = box.parentElement;
      if (box && box !== document.body) dialogs.push(box);
    }
    dialogs.forEach(function (dialog) {
      var panel = dialog;
      var cursor = dialog;
      while (cursor && cursor !== document.body) {
        var width = cursor.getBoundingClientRect().width;
        if (width > 360 && width < window.innerWidth - 16) panel = cursor;
        cursor = cursor.parentElement;
      }
      panel.setAttribute("data-autotest-picker", "");
      panel.style.setProperty("width", "min(340px, calc(100vw - 48px))", "important");
      panel.style.setProperty("max-width", "min(340px, calc(100vw - 48px))", "important");
      panel.style.setProperty("min-width", "0px", "important");
      var firstList = dialog.querySelector('[role="list"]');
      if (firstList && firstList.parentElement) {
        firstList.parentElement.setAttribute("data-autotest-picker-row", "");
        Array.prototype.forEach.call(firstList.parentElement.children, function (child, index) {
          if (index > 0) child.setAttribute("data-autotest-picker-extra", "");
        });
      }
      dialog.querySelectorAll('[role="listitem"] > button').forEach(function (button) {
        var last = button.lastElementChild;
        var name = button.querySelector("span");
        if (last && last !== name) last.setAttribute("data-autotest-hide", "");
      });
      dialog.querySelectorAll("button").forEach(function (button) {
        var label = (button.textContent || "").replace(/\s+/g, "");
        if (hiddenLabels[label]) button.setAttribute("data-autotest-hide", "");
      });
    });
  };
  var lastWorkspaceExpand = 0;
  var findNewSessionButton = function () {
    var found = null;
    document.querySelectorAll('button[aria-label="新建会话"], button[aria-label="New session"]').forEach(function (candidate) {
      if (found || candidate.querySelector('[data-slot="sidebar.brand.mark"]')) return;
      found = candidate;
    });
    return found;
  };
  var askConfirm = function (message, done) {
    var layer = document.createElement("div");
    layer.setAttribute("data-autotest-confirm", "");
    layer.innerHTML = '<div data-autotest-confirm-card role="dialog" aria-modal="true"><p data-autotest-confirm-text></p><div data-autotest-confirm-actions><button type="button" data-autotest-confirm-cancel>取消</button><button type="button" data-autotest-confirm-ok>确定</button></div></div>';
    layer.querySelector("[data-autotest-confirm-text]").textContent = message;
    var finish = function (ok) {
      layer.remove();
      done(ok);
    };
    layer.querySelector("[data-autotest-confirm-cancel]").addEventListener("click", function () { finish(false); });
    layer.querySelector("[data-autotest-confirm-ok]").addEventListener("click", function () { finish(true); });
    layer.addEventListener("click", function (event) {
      if (event.target === layer) finish(false);
    });
    document.body.appendChild(layer);
  };
  var askPrompt = function (message, initial, done) {
    var layer = document.createElement("div");
    layer.setAttribute("data-autotest-confirm", "");
    layer.innerHTML = '<div data-autotest-confirm-card role="dialog" aria-modal="true"><p data-autotest-confirm-text></p><input data-autotest-prompt type="text" maxlength="80" autocomplete="off"><div data-autotest-confirm-actions><button type="button" data-autotest-confirm-cancel>取消</button><button type="button" data-autotest-confirm-ok>确定</button></div></div>';
    layer.querySelector("[data-autotest-confirm-text]").textContent = message;
    var input = layer.querySelector("[data-autotest-prompt]");
    input.value = initial || "";
    var finish = function (value) {
      layer.remove();
      done(value);
    };
    var commit = function () {
      var next = input.value.trim();
      if (!next) {
        input.focus();
        return;
      }
      finish(next);
    };
    layer.querySelector("[data-autotest-confirm-cancel]").addEventListener("click", function () { finish(null); });
    layer.querySelector("[data-autotest-confirm-ok]").addEventListener("click", commit);
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        commit();
      } else if (event.key === "Escape") {
        event.preventDefault();
        finish(null);
      }
    });
    layer.addEventListener("click", function (event) {
      if (event.target === layer) finish(null);
    });
    document.body.appendChild(layer);
    input.focus();
    input.select();
  };
  var composerLocked = function () {
    var node = document.querySelector("[data-composer-placeholder]");
    var text = node ? (node.textContent || "") : "";
    if (!text) {
      var field = document.querySelector("[data-placeholder]");
      text = field ? (field.getAttribute("data-placeholder") || "") : "";
    }
    text = text.replace(/\s+/g, "");
    return text === "选择一个工作区开始"
      || text === "请描述你的需求"
      || text === "Chooseaworkspacetostart"
      || text === "会话不可用"
      || text === "Sessionunavailable";
  };
  var storedSession = function () {
    try {
      var parsed = JSON.parse(localStorage.getItem("dsh.sessions.current") || "");
      return parsed && parsed.sessionId ? parsed.sessionId : "";
    } catch (error) {
      return "";
    }
  };
  var forgetForcedSession = function (sessionId) {
    try {
      var params = new URLSearchParams((location.hash || "").replace(/^#/, ""));
      if (params.get("autotestSession") === sessionId) {
        params.delete("autotestSession");
        var next = params.toString();
        history.replaceState(null, "", location.pathname + location.search + (next ? "#" + next : ""));
      }
    } catch (error) {}
    try {
      if (storedSession() === sessionId) localStorage.removeItem("dsh.sessions.current");
    } catch (error) {}
  };
  var pinReplacement = function (sessionId) {
    try {
      var params = new URLSearchParams((location.hash || "").replace(/^#/, ""));
      params.set("autotestSession", sessionId);
      if (autotestOwner && !params.get("autotestUser")) params.set("autotestUser", autotestOwner);
      history.replaceState(null, "", location.pathname + location.search + "#" + params.toString());
    } catch (error) {}
  };
  var openOwnerSession = function () {
    var found = null;
    if (autotestOwner) {
      document.querySelectorAll("button[aria-label]").forEach(function (button) {
        if (found) return;
        var label = button.getAttribute("aria-label") || "";
        if (label === "在“" + autotestOwner + "”中新建会话" || label === "New session in " + autotestOwner) found = button;
      });
    }
    if (found) {
      found.click();
      return true;
    }
    var button = findNewSessionButton();
    if (button && !button.disabled) {
      button.click();
      return true;
    }
    return false;
  };
  var restoreComposer = function (deletedId) {
    var attempts = 0;
    var started = false;
    var timer = window.setInterval(function () {
      attempts += 1;
      var locked = composerLocked();
      if (!started) {
        if (!locked) {
          if (attempts >= 12) window.clearInterval(timer);
          return;
        }
        forgetForcedSession(deletedId);
        started = openOwnerSession();
      }
      var stored = storedSession();
      if (stored && stored !== deletedId) pinReplacement(stored);
      if (started && stored && stored !== deletedId && !locked) window.clearInterval(timer);
      else if (attempts >= 24) window.clearInterval(timer);
    }, 150);
  };
  var rowTitle = function (row) {
    var title = row.querySelector('[class*="_title"]');
    return ((title && title.textContent) || row.innerText || "").replace(/\s+/g, " ").trim();
  };
  var ensureDelete = function (row) {
    var matched = (row.getAttribute("data-row-key") || "").match(/session-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/);
    if (!matched) return;
    var sessionId = matched[0];
    var actions = row.querySelector("[data-autotest-session-actions]");
    if (!actions) {
      actions = document.createElement("span");
      actions.setAttribute("data-autotest-session-actions", "");
      row.appendChild(actions);
    }
    var named = row.querySelector('button[aria-label$="的操作"], button[aria-label^="Session actions for "]');
    if (named && !actions.querySelector("[data-autotest-rename]")) {
      var rename = document.createElement("button");
      rename.type = "button";
      rename.setAttribute("data-autotest-rename", "");
      rename.setAttribute("aria-label", "重命名会话");
      rename.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 20h4L18 10l-4-4L4 16v4z"/><path d="M13 6l4 4"/></svg>';
      rename.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        var current = rowTitle(row) || "该会话";
        askPrompt("重命名会话", current === "新会话" ? "" : current, function (next) {
          if (!next || next === current) return;
          rename.disabled = true;
          fetch("/autotest/session-rename", {
            method: "POST",
            credentials: "same-origin",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ sessionId: sessionId, title: next })
          }).then(function (response) {
            if (!response.ok) return response.text().then(function (text) { throw new Error(text || "重命名失败"); });
            return response.json();
          }).then(function (payload) {
            var title = row.querySelector('[class*="_title"]');
            if (title) title.textContent = (payload && payload.title) || next;
          }).catch(function (error) {
            window.alert(error && error.message ? error.message : "重命名失败");
          }).then(function () {
            rename.disabled = false;
          });
        });
      });
      actions.appendChild(rename);
    }
    if (actions.querySelector("[data-autotest-delete]")) return;
    var button = document.createElement("button");
    button.type = "button";
    button.setAttribute("data-autotest-delete", "");
    button.setAttribute("aria-label", "删除会话");
    button.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 7h16"/><path d="M9 7V5h6v2"/><path d="M8 7l1 13h6l1-13"/></svg>';
    button.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();
      var title = rowTitle(row) || "该会话";
      askConfirm("删除会话“" + title + "”？删除后不能恢复。", function (ok) {
        if (!ok) return;
        button.disabled = true;
        fetch("/autotest/session-delete", {
          method: "POST",
          credentials: "same-origin",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ sessionId: sessionId })
        }).then(function (response) {
          if (!response.ok) return response.text().then(function (text) { throw new Error(text || "删除失败"); });
          row.remove();
          restoreComposer(sessionId);
          window.setTimeout(function () {
            if (document.querySelector('[data-row-key="session:' + sessionId + '"]')) location.reload();
          }, 400);
        }).catch(function (error) {
          button.disabled = false;
          window.alert(error && error.message ? error.message : "删除失败");
        });
      });
    });
    actions.appendChild(button);
    row.appendChild(actions);
  };
  var boot = function () {
    document.documentElement.style.colorScheme = "dark";
    lock();
    hideChrome();
    new MutationObserver(lock).observe(document.body, { attributes: true, attributeFilter: ["data-ds-dark-theme"] });
    new MutationObserver(hideChrome).observe(document.body, { childList: true, subtree: true });
  };
  if (document.body) boot();
  else document.addEventListener("DOMContentLoaded", boot);
})();</script>`;

async function readJson(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > 4096) throw new Error("body too large");
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString("utf8"));
}

async function removeSessionFiles(sessionId) {
  const home = process.env.DSH_HOME || "/data/home";
  const rootsDir = join(home, "sessions");
  let roots = [];
  try {
    roots = await readdir(rootsDir);
  } catch {
    roots = [];
  }
  await Promise.all(roots.filter((root) => root.startsWith("--root-")).map((root) => (
    rm(join(rootsDir, root, sessionId), { recursive: true, force: true })
  )));
  await rm(join(home, "storages", "session_projcache", "sessions", `${sessionId}.json`), { force: true });
}

async function deleteSession(ctx, sessionId) {
  try {
    await ctx.workspaceRegistry.unpinSession(sessionId);
  } catch {
    /* not pinned */
  }
  for (const record of ctx.workspaceRegistry.list()) {
    if (!record.sessionIds?.includes(sessionId)) continue;
    const entity = ctx.workspaceRegistry.get(record.id);
    if (entity) await entity.detachSession(sessionId);
  }
  const live = ctx.sessions.get(sessionId);
  if (live) ctx.sessions.detachEntered(ctx.sessions.liveEntryFor(live));
  await removeSessionFiles(sessionId);
  ctx.emit("api-session/removed", sessionId);
}

function browserAllowed(req, res) {
  if (req.method !== "POST") {
    res.writeHead(405);
    res.end();
    return false;
  }
  if (!/(?:^|;\s*)dsh-auth-/.test(req.headers.cookie || "")) {
    res.writeHead(401, { "content-type": "text/plain; charset=utf-8" });
    res.end("unauthorized");
    return false;
  }
  const origin = req.headers.origin;
  if (typeof origin === "string" && !/^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(origin)) {
    res.writeHead(403, { "content-type": "text/plain; charset=utf-8" });
    res.end("forbidden");
    return false;
  }
  return true;
}

async function handleDelete(ctx, req, res) {
  if (!browserAllowed(req, res)) return;
  try {
    const body = await readJson(req);
    const sessionId = body?.sessionId;
    if (typeof sessionId !== "string" || !SESSION_ID.test(sessionId)) {
      res.writeHead(400, { "content-type": "text/plain; charset=utf-8" });
      res.end("invalid session");
      return;
    }
    await deleteSession(ctx, sessionId);
    res.writeHead(200, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
    res.end('{"ok":true}');
  } catch (error) {
    ctx.logger?.warn?.(error instanceof Error ? error : new Error(String(error)));
    if (res.headersSent) return;
    res.writeHead(500, { "content-type": "text/plain; charset=utf-8" });
    res.end("delete failed");
  }
}

async function handleRename(ctx, req, res) {
  if (!browserAllowed(req, res)) return;
  try {
    const body = await readJson(req);
    const sessionId = body?.sessionId;
    const title = typeof body?.title === "string" ? body.title.trim() : "";
    if (typeof sessionId !== "string" || !SESSION_ID.test(sessionId) || !title || title.length > 80) {
      res.writeHead(400, { "content-type": "text/plain; charset=utf-8" });
      res.end("invalid session");
      return;
    }
    const renamed = await ctx.sessionController.rename({ sessionId, title });
    const accepted = typeof renamed?.title === "string" && renamed.title ? renamed.title : title;
    res.writeHead(200, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
    res.end(JSON.stringify({ ok: true, title: accepted }));
  } catch (error) {
    ctx.logger?.warn?.(error instanceof Error ? error : new Error(String(error)));
    if (res.headersSent) return;
    res.writeHead(500, { "content-type": "text/plain; charset=utf-8" });
    res.end("rename failed");
  }
}

function workspaceRoot() {
  return join(process.env.DSH_HOME || "/data/home", "user-workspaces");
}

function authorizedInternal(req) {
  const expected = process.env.HARNESS_INTERNAL_TOKEN || "";
  const got = req.headers["x-harness-internal"];
  if (!expected || typeof got !== "string") return false;
  const actual = Buffer.from(got);
  const wanted = Buffer.from(expected);
  return actual.length === wanted.length && timingSafeEqual(actual, wanted);
}

async function linkSharedSkills(dir) {
  const skillsDir = join(dir, ".dsh", "skills");
  try {
    await lstat(skillsDir);
    return;
  } catch (error) {
    if (error?.code !== "ENOENT") throw error;
  }
  try {
    await lstat(SHARED_SKILLS);
  } catch (error) {
    if (error?.code === "ENOENT") return;
    throw error;
  }
  await mkdir(join(dir, ".dsh"), { recursive: true });
  await symlink(SHARED_SKILLS, skillsDir, "dir");
}

async function ensureUserWorkspace(ctx, username) {
  const dir = join(workspaceRoot(), username);
  await mkdir(dir, { recursive: true });
  await linkSharedSkills(dir);
  const existing = await ctx.workspaceRegistry.resolveByPath(dir);
  if (existing) {
    if (existing.title !== username) await existing.setTitle(username);
    return { workspace: existing, created: false };
  }
  const workspace = await ctx.workspaceRegistry.create(dir, username);
  return { workspace, created: true };
}

async function createUserSession(ctx, username) {
  const ensured = await ensureUserWorkspace(ctx, username);
  const session = await ctx.sessionController.create({ workspaceId: ensured.workspace.id });
  return { title: ensured.workspace.title, sessionId: session.sessionId, created: true };
}

async function handleWorkspaceSession(ctx, req, res) {
  if (req.method !== "POST") {
    res.writeHead(405);
    res.end();
    return;
  }
  if (!authorizedInternal(req)) {
    res.writeHead(401, { "content-type": "text/plain; charset=utf-8" });
    res.end("unauthorized");
    return;
  }
  let username = "";
  try {
    const body = await readJson(req);
    if (typeof body?.username === "string") username = body.username;
  } catch {
    res.writeHead(400, { "content-type": "text/plain; charset=utf-8" });
    res.end("invalid body");
    return;
  }
  if (!USERNAME.test(username)) {
    res.writeHead(400, { "content-type": "text/plain; charset=utf-8" });
    res.end("invalid username");
    return;
  }
  try {
    const result = await createUserSession(ctx, username);
    res.writeHead(200, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
    res.end(JSON.stringify({
      ok: true,
      title: result.title,
      sessionId: result.sessionId,
      created: result.created,
    }));
  } catch (error) {
    ctx.logger?.warn?.(error instanceof Error ? error : new Error(String(error)));
    if (res.headersSent) return;
    res.writeHead(500, { "content-type": "text/plain; charset=utf-8" });
    res.end("workspace session failed");
  }
}

async function handleWorkspaceEnsure(ctx, req, res) {
  if (req.method !== "POST") {
    res.writeHead(405);
    res.end();
    return;
  }
  if (!authorizedInternal(req)) {
    res.writeHead(401, { "content-type": "text/plain; charset=utf-8" });
    res.end("unauthorized");
    return;
  }
  let username = "";
  try {
    const body = await readJson(req);
    if (typeof body?.username === "string") username = body.username;
  } catch {
    res.writeHead(400, { "content-type": "text/plain; charset=utf-8" });
    res.end("invalid body");
    return;
  }
  if (!USERNAME.test(username)) {
    res.writeHead(400, { "content-type": "text/plain; charset=utf-8" });
    res.end("invalid username");
    return;
  }
  try {
    const result = await ensureUserWorkspace(ctx, username);
    res.writeHead(200, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
    res.end(JSON.stringify({ ok: true, title: result.workspace.title, created: result.created }));
  } catch (error) {
    ctx.logger?.warn?.(error instanceof Error ? error : new Error(String(error)));
    if (res.headersSent) return;
    res.writeHead(500, { "content-type": "text/plain; charset=utf-8" });
    res.end("workspace failed");
  }
}

function bindWorkspaceDirectoryHome(ctx) {
  const capability = ctx.directoryPicker.capability();
  if (capability.kind !== "browse" || capability.list.autotestBound) return;
  const root = workspaceRoot();
  const original = capability.list.bind(ctx.directoryPicker);
  const list = (path, signal) => original(path ?? root, signal).then((listing) => {
    const listed = listing?.path || "";
    if (listed !== root && !listed.startsWith(`${root}/`)) return listing;
    return { ...listing, home: root };
  });
  list.autotestBound = true;
  capability.list = list;
}

export function apply(ctx) {
  bindWorkspaceDirectoryHome(ctx);
  ctx.webServer.tapIndex((html) => (
    html.includes("data-autotest-platform-theme")
      ? html
      : html.replace("</head>", `${SNIPPET}</head>`)
  ));
  ctx.effect(() => {
    const disposeDelete = ctx.webServer.register({
      kind: "exact",
      path: DELETE_PATH,
      handler: (req, res) => {
        void handleDelete(ctx, req, res);
      },
    });
    const disposeRename = ctx.webServer.register({
      kind: "exact",
      path: RENAME_PATH,
      handler: (req, res) => {
        void handleRename(ctx, req, res);
      },
    });
    const disposeWorkspace = ctx.webServer.register({
      kind: "exact",
      path: WORKSPACE_ENSURE_PATH,
      handler: (req, res) => {
        void handleWorkspaceEnsure(ctx, req, res);
      },
    });
    const disposeWorkspaceSession = ctx.webServer.register({
      kind: "exact",
      path: WORKSPACE_SESSION_PATH,
      handler: (req, res) => {
        void handleWorkspaceSession(ctx, req, res);
      },
    });
    return () => {
      disposeDelete();
      disposeRename();
      disposeWorkspace();
      disposeWorkspaceSession();
    };
  });
}
