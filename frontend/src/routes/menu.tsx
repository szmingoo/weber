import { lazy, Suspense, type ReactNode } from "react";
import { ApiOutlined, ApartmentOutlined, AuditOutlined, DashboardOutlined, DatabaseOutlined, DesktopOutlined, ExperimentOutlined, FileTextOutlined, LineChartOutlined, ProjectOutlined, RobotOutlined, ScheduleOutlined, SettingOutlined, ThunderboltOutlined, DiffOutlined } from "@ant-design/icons";
import type { MenuProps } from "antd";
import { Navigate } from "react-router-dom";
import DashboardPage from "../pages/Dashboard";
import ModelComparisonPage from "../pages/ModelComparison";
import ScheduleListPage from "../pages/ScheduleList";
import SqlGeneratorPage from "../pages/SqlGenerator";
import ReportsPage from "../pages/Reports";
import ReportDetailPage from "../pages/ReportDetail";
import ApiTestPage from "../pages/ApiTest";
import ApiTestCasesPage from "../pages/ApiTestCases";
import PerformanceTestPage from "../pages/PerformanceTest";
import SmartTestPage from "../pages/SmartTest";
import BenchmarkDataPage from "../pages/BenchmarkData";
import BenchmarkComparisonPage from "../pages/BenchmarkComparison";
import SettingsPage from "../pages/Settings";
import ScheduleReportPage from "../pages/ScheduleReportPage";
import ProjectConfigPage from "../pages/ProjectConfig";
import DataComparisonEnvironmentsPage from "../pages/DataComparisonEnvironments";
import IntegrationTestPage from "../pages/IntegrationTest";
import RequirementReviewPage from "../pages/RequirementReview";
import BusinessTestingPage from "../pages/BusinessTesting";
import WeakNetworkPage from "../pages/WeakNetwork";
import ExploratoryTestingPage from "../pages/ExploratoryTesting";
import BusinessAutomationPage from "../pages/BusinessAutomation";
import DesignComparisonPage from "../pages/DesignComparison";
import FigmaSettingsPage from "../pages/FigmaSettings";
import { useAuth } from "../auth";
import { CodeOutlined, LinkOutlined, SafetyCertificateOutlined } from "@ant-design/icons";
import SecurityTestPage from "../pages/SecurityTest";
import GitLabSettingsPage from "../pages/GitLabSettings";

const CodeReviewPage = lazy(() => import("../pages/CodeReview"));
const CodeScanPage = lazy(() => import("../pages/CodeScan"));

function ModuleLanding({ paths }: { paths: string[] }) {
  const { user } = useAuth();
  const path = user?.role === "admin" ? paths[0] : paths.find(item => user?.modules.includes(item));
  return path ? <Navigate to={path} replace /> : <div className="page-card">暂无可展示的子模块，请联系管理员配置。</div>;
}

export interface AppRoute {
  path: string;
  title: string;
  icon?: ReactNode;
  element: ReactNode;
  hideInMenu?: boolean;
  adminOnly?: boolean;
  /** 独立页面：不带左侧菜单栏/顶部导航（如定时巡检报告，新标签页打开） */
  frameless?: boolean;
  /** 该页面高亮哪个菜单项的 path（用于 hideInMenu 的报告页归属到「定时巡检」） */
  menuKey?: string;
  children?: AppRoute[];
}

export const appRoutes: AppRoute[] = [
  {
    path: "/dashboard",
    title: "运行总览",
    icon: <DashboardOutlined />,
    element: <DashboardPage />,
  },
  {
    path: "/tasks",
    title: "数据对比",
    icon: <DiffOutlined />,
    element: <ModelComparisonPage />,
  },
  {
    path: "/schedules",
    title: "定时任务",
    icon: <ScheduleOutlined />,
    element: <ScheduleListPage />,
  },
  { path: "/schedules/apitest_report", title: "接口自动化报告", element: <ScheduleReportPage />, hideInMenu: true, menuKey: "/schedules" },
  {
    path: "/reports",
    title: "执行记录",
    icon: <FileTextOutlined />,
    element: <ReportsPage />,
    hideInMenu: true,
    children: [
      {
        path: "/reports/:executionId",
        title: "报告详情",
        element: <ReportDetailPage />,
        hideInMenu: true,
      },
    ],
  },
  {
    path: "/apitest",
    title: "接口测试",
    icon: <ApiOutlined />,
    element: <ModuleLanding paths={["/apitest/interfaces", "/integration-tests", "/performancetest"]} />,
    children: [
      { path: "/apitest/interfaces", title: "单接口测试", icon: <ApiOutlined />, element: <ApiTestPage /> },
      { path: "/integration-tests", title: "自动化测试", icon: <ApartmentOutlined />, element: <IntegrationTestPage /> },
      { path: "/performancetest", title: "性能测试", icon: <ThunderboltOutlined />, element: <PerformanceTestPage /> },
    ],
  },
  {
    path: "/apitest/cases/:interfaceId",
    title: "接口用例",
    element: <ApiTestCasesPage />,
    hideInMenu: true,
    menuKey: "/apitest/interfaces",
  },
  {
    path: "/smart-test",
    title: "智能测试",
    icon: <RobotOutlined />,
    element: <SmartTestPage />,
  },
  {
    path: "/security-test",
    title: "安全测试",
    icon: <SafetyCertificateOutlined />,
    element: <SecurityTestPage />,
  },
  {
    path: "/code-scans", title: "代码扫描", icon: <CodeOutlined />,
    element: <ModuleLanding paths={["/code-reviews", "/code-scans/security", "/code-scans/performance"]} />,
    children: [
      { path: "/code-reviews", title: "代码审查", icon: <AuditOutlined />,
        element: <Suspense fallback={<div role="status">加载代码审查</div>}><CodeReviewPage /></Suspense> },
      { path: "/code-scans/security", title: "安全检查", icon: <SafetyCertificateOutlined />,
        element: <Suspense fallback={<div role="status">加载安全检查</div>}><CodeScanPage key="security" kind="security" /></Suspense> },
      { path: "/code-scans/performance", title: "性能检查", icon: <ThunderboltOutlined />,
        element: <Suspense fallback={<div role="status">加载性能检查</div>}><CodeScanPage key="performance" kind="performance" /></Suspense> },
    ],
  },
  {
    path: "/benchmark",
    title: "基准测试",
    icon: <LineChartOutlined />,
    element: <ModuleLanding paths={["/benchmark/data", "/benchmark/comparisons"]} />,
    children: [
      { path: "/benchmark/data", title: "基准数据", icon: <DatabaseOutlined />, element: <BenchmarkDataPage /> },
      { path: "/benchmark/comparisons", title: "对比测试", icon: <DiffOutlined />, element: <BenchmarkComparisonPage /> },
    ],
  },
  {
    path: "/requirement-reviews",
    title: "需求评审",
    hideInMenu: true,
    menuKey: "/business-tests/requirements",
    element: <Navigate to="/business-tests/requirements" replace />,
  },
  {
    path: "/business-tests",
    title: "业务测试",
    icon: <FileTextOutlined />,
    element: <ModuleLanding paths={["/business-tests/requirements", "/business-tests/generation", "/business-tests/review"]} />,
    children: [
      { path: "/business-tests/requirements", title: "需求评审", icon: <AuditOutlined />, element: <RequirementReviewPage /> },
      { path: "/business-tests/generation", title: "用例生成", icon: <FileTextOutlined />, element: <BusinessTestingPage key="generate" kind="generate" /> },
      { path: "/business-tests/review", title: "用例评审", icon: <AuditOutlined />, element: <BusinessTestingPage key="review" kind="review" /> },
    ],
  },
  { path: "/business-tests/weak-network", title: "弱网测试", icon: <ApiOutlined />, element: <WeakNetworkPage /> },
  { path: "/design-comparison", title: "UI对比测试", icon: <DiffOutlined />, element: <DesignComparisonPage /> },
  {
    path: "/exploratory-tests",
    title: "探索性测试",
    icon: <ExperimentOutlined />,
    element: <ExploratoryTestingPage />,
  },
  {
    path: "/sql-generator",
    title: "SQL 生成器",
    icon: <DatabaseOutlined />,
    element: <SqlGeneratorPage />,
  },
  { path: "/business-tests/automation", title: "UI自动化测试", icon: <DesktopOutlined />, element: <BusinessAutomationPage /> },
  {
    path: "/project-config",
    title: "项目配置",
    icon: <ProjectOutlined />,
    element: <ModuleLanding paths={["/project-config/database-connections", "/project-config/comparison-environments"]} />,
    children: [
      {
        path: "/project-config/database-connections",
        title: "数据库连接",
        icon: <DatabaseOutlined />,
        element: <ProjectConfigPage />,
      },
      {
        path: "/project-config/comparison-environments",
        title: "数据对比环境",
        icon: <ExperimentOutlined />,
        element: <DataComparisonEnvironmentsPage />,
      },
      { path: "/project-config/gitlab", title: "GitLab 配置", icon: <LinkOutlined />, adminOnly: true, element: <GitLabSettingsPage /> },
    ],
  },
  {
    path: "/settings",
    title: "基础设置",
    icon: <SettingOutlined />,
    element: <Navigate to="/settings/user-modules" replace />,
    children: [
      { path: "/settings/user-modules", title: "用户配置", icon: <ProjectOutlined />, element: <SettingsPage key="modules" section="modules" /> },
      { path: "/settings/model", title: "模型配置", icon: <RobotOutlined />, element: <SettingsPage key="model" section="model" /> },
      { path: "/settings/figma", title: "Figma 配置", icon: <DiffOutlined />, element: <FigmaSettingsPage /> },
      { path: "/settings/notifications", title: "通知配置", icon: <ScheduleOutlined />, element: <SettingsPage key="notifications" section="notifications" /> },
    ],
  },
];

export const defaultPath = appRoutes[0].path;

export function flattenRoutes(routes: AppRoute[] = appRoutes): AppRoute[] {
  return routes.flatMap((route) => [route, ...(route.children ? flattenRoutes(route.children) : [])]);
}

export function siderMenuItems(routes: AppRoute[] = appRoutes, role?: string, modules: string[] = []): MenuProps["items"] {
  const toItem = (route: AppRoute): NonNullable<MenuProps["items"]>[number] => {
    const children = route.children?.filter((child) => !child.hideInMenu && (role === "admin" || (!child.adminOnly && modules.includes(child.path)))) ?? [];
    return {
      key: route.path, icon: route.icon, label: route.title,
      ...(children.length ? { children: children.map(toItem) } : {}),
    };
  };
  return routes
    .filter((route) => (
      !route.hideInMenu
      && (route.path !== "/settings" || role === "admin")
      && (route.path === "/settings" || role === "admin" || modules.includes(route.path))
      && (role === "admin" || !route.children?.some(child => !child.hideInMenu) || route.children.some(child => !child.hideInMenu && modules.includes(child.path)))
    ))
    .map(toItem);
}

export function matchRoute(pathname: string, routes: AppRoute[] = appRoutes): AppRoute | undefined {
  const all = flattenRoutes(routes);
  const exact = all.find((route) => matchPath(route.path, pathname));
  if (exact) return exact;
  return all
    .filter((route) => pathname === route.path || pathname.startsWith(`${route.path}/`))
    .sort((a, b) => b.path.length - a.path.length)[0];
}

export function selectedMenuKey(pathname: string, routes: AppRoute[] = appRoutes): string {
  const matched = matchRoute(pathname, routes);
  if (matched?.menuKey) return matched.menuKey;
  const visible = flattenRoutes(routes).filter((route) => !route.hideInMenu).sort((a, b) => b.path.length - a.path.length);
  const hit = visible.find((route) => pathname === route.path || pathname.startsWith(`${route.path}/`));
  return hit?.path ?? routes.find((route) => !route.hideInMenu)?.path ?? "";
}

export function parentMenuKeys(selected: string, routes: AppRoute[] = appRoutes): string[] {
  for (const route of routes) {
    if (route.hideInMenu) continue;
    if (route.path === selected) return [];
    if (route.children?.some((child) => !child.hideInMenu && (selected === child.path || selected.startsWith(`${child.path}/`)))) {
      return [route.path, ...parentMenuKeys(selected, route.children)];
    }
  }
  return [];
}

function matchPath(pattern: string, pathname: string): boolean {
  const patternParts = pattern.split("/").filter(Boolean);
  const pathParts = pathname.split("/").filter(Boolean);
  if (patternParts.length !== pathParts.length) return false;
  return patternParts.every((part, index) => part.startsWith(":") || part === pathParts[index]);
}
