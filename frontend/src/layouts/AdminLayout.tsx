import { useEffect, useState, type CSSProperties } from "react";
import { Button, Grid, Layout, Menu, Popover, Space } from "antd";
import { DesktopOutlined } from "@ant-design/icons";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { matchRoute, parentMenuKeys, selectedMenuKey, siderMenuItems } from "../routes/menu";
import { useAuth } from "../auth";

const { Header, Sider, Content } = Layout;

const STORAGE_KEY = "autotest-sider-theme";
const COLLAPSED_KEY = "autotest-sider-collapsed";
const SIDER_WIDTH = 210;
const COLLAPSED_SIDER_WIDTH = 72;
const SIDER_THEMES = [
  { id: "ant", label: "深空", swatch: "#07121f" },
  { id: "green", label: "矩阵", swatch: "#07352f" },
  { id: "blue", label: "星海", swatch: "#082c4b" },
] as const;

type SiderThemeId = (typeof SIDER_THEMES)[number]["id"];

function readTheme(): SiderThemeId {
  const stored = window.localStorage.getItem(STORAGE_KEY);
  if (stored === "ant" || stored === "green" || stored === "blue") return stored;
  return "blue";
}

function readCollapsed(): boolean {
  return window.localStorage.getItem(COLLAPSED_KEY) === "1";
}

export default function AdminLayout() {
  const location = useLocation();
  const navigate = useNavigate();
  const selected = selectedMenuKey(location.pathname);
  const matched = matchRoute(location.pathname);
  const pageTitle = matched?.title ?? "";
  const screens = Grid.useBreakpoint();
  const compactRegression = location.pathname === "/business-tests/automation" && screens.md === false;
  const [theme, setTheme] = useState<SiderThemeId>("blue");
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const siderCollapsed = collapsed || compactRegression;
  const [openKeys, setOpenKeys] = useState<string[]>(() => collapsed ? [] : parentMenuKeys(selected));
  const { user, logout } = useAuth();

  useEffect(() => {
    setTheme(readTheme());
  }, []);

  useEffect(() => {
    if (!collapsed) setOpenKeys((previous) => [...new Set([...previous, ...parentMenuKeys(selected)])]);
  }, [selected, collapsed]);

  const onPickTheme = (id: SiderThemeId) => {
    setTheme(id);
    window.localStorage.setItem(STORAGE_KEY, id);
  };

  const onCollapse = (next: boolean) => {
    setCollapsed(next);
    if (next) setOpenKeys([]);
    window.localStorage.setItem(COLLAPSED_KEY, next ? "1" : "0");
  };

  const picker = (
    <div className="sider-theme-list">
      {SIDER_THEMES.map((item) => (
        <button
          key={item.id}
          type="button"
          className={`sider-theme-item${theme === item.id ? " is-active" : ""}`}
          onClick={() => onPickTheme(item.id)}
        >
          <span className="sider-theme-swatch" style={{ background: item.swatch }} />
          <span>{item.label}</span>
        </button>
      ))}
    </div>
  );

  return (
    <Layout className="app-shell" style={{ "--app-sider-width": `${siderCollapsed ? COLLAPSED_SIDER_WIDTH : SIDER_WIDTH}px` } as CSSProperties}>
      <Sider
        theme="dark"
        width={SIDER_WIDTH}
        collapsedWidth={COLLAPSED_SIDER_WIDTH}
        collapsible
        trigger={null}
        collapsed={siderCollapsed}
        onCollapse={onCollapse}
        onClick={(event) => {
          const target = event.target as HTMLElement;
          if (compactRegression || target.closest(".ant-menu-item, .ant-menu-submenu-title, .sider-brand-icon")) return;
          onCollapse(!collapsed);
        }}
        className="app-sider"
        data-theme={theme}
      >
        <div className="sider-brand">
          <Popover
            trigger="click"
            placement={siderCollapsed ? "rightTop" : "bottomLeft"}
            title="侧边栏颜色"
            content={picker}
          >
            <DesktopOutlined className="sider-brand-icon" />
          </Popover>
        </div>
        <Menu
          theme="dark"
          mode="inline"
          inlineIndent={16}
          inlineCollapsed={siderCollapsed}
          selectedKeys={[selected]}
          openKeys={openKeys}
          onOpenChange={setOpenKeys}
          onMouseDown={(event) => {
            const item = (event.target as HTMLElement).closest<HTMLElement>(".ant-menu-item");
            const id = item?.getAttribute("data-menu-id") ?? "";
            const slash = id.indexOf("/");
            if (slash >= 0) navigate(id.slice(slash));
          }}
          onClick={({ key }) => navigate(key)}
          items={siderMenuItems(undefined, user?.role, user?.modules)}
        />
      </Sider>
      <Layout className="app-main">
        <Header className="app-header">
          <div className="page-heading">
            <span className="page-eyebrow">TEST CONTROL / LIVE</span>
            <span className="page-title">{pageTitle}</span>
          </div>
          <Space className="header-account" size={12}>
            <span className="system-status"><i />SYSTEM ONLINE</span>
            <span className="header-account-name">{user?.display_name || user?.username}</span>
            <Button type="text" className="header-logout" onClick={() => void logout()}>
              退出登录
            </Button>
          </Space>
        </Header>
        <Content className={location.pathname.startsWith("/smart-test") ? "app-content app-content-flush" : "app-content"}>
          <Outlet />
        </Content>
      </Layout>
    </Layout>
  );
}
