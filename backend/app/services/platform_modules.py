"""Authoritative catalog for role-visible modules and their menu children."""
MODULES = [
    {"key": "/dashboard", "label": "运行总览"},
    {"key": "/tasks", "label": "数据对比"},
    {"key": "/schedules", "label": "定时任务"},
    {"key": "/apitest", "label": "接口测试", "children": [
        {"key": "/apitest/interfaces", "label": "单接口测试"},
        {"key": "/integration-tests", "label": "自动化测试"},
        {"key": "/performancetest", "label": "性能测试"},
    ]},
    {"key": "/smart-test", "label": "智能测试"},
    {"key": "/security-test", "label": "安全测试"},
    {"key": "/code-scans", "label": "代码扫描", "children": [
        {"key": "/code-reviews", "label": "代码审查"},
        {"key": "/code-scans/security", "label": "安全检查"},
        {"key": "/code-scans/performance", "label": "性能检查"},
    ]},
    {"key": "/benchmark", "label": "基准测试", "children": [
        {"key": "/benchmark/data", "label": "基准数据"},
        {"key": "/benchmark/comparisons", "label": "对比测试"},
    ]},
    {"key": "/business-tests", "label": "业务测试", "children": [
        {"key": "/business-tests/requirements", "label": "需求评审"},
        {"key": "/business-tests/generation", "label": "用例生成"},
        {"key": "/business-tests/review", "label": "用例评审"},
    ]},
    {"key": "/business-tests/weak-network", "label": "弱网测试"},
    {"key": "/design-comparison", "label": "UI对比测试"},
    {"key": "/exploratory-tests", "label": "探索性测试"},
    {"key": "/sql-generator", "label": "SQL 生成器"},
    {"key": "/business-tests/automation", "label": "UI自动化测试"},
    {"key": "/project-config", "label": "项目配置", "children": [
        {"key": "/project-config/database-connections", "label": "数据库连接"},
        {"key": "/project-config/comparison-environments", "label": "数据对比环境"},
    ]},
]
MODULE_KEYS = {node["key"] for root in MODULES for node in [root, *root.get("children", [])]}
DEFAULT_MODULES = [node["key"] for root in MODULES for node in [root, *root.get("children", [])]]


def normalize_modules(keys):
    selected = set(keys) & MODULE_KEYS
    for root in MODULES:
        children = {child["key"] for child in root.get("children", [])}
        if not children:
            continue
        if root["key"] in selected and not children & selected:
            # Older API clients select a parent to mean all of its children.
            selected.update(children)
        elif children & selected:
            selected.add(root["key"])
    return [key for key in DEFAULT_MODULES if key in selected]


def has_module(keys, path):
    return path in normalize_modules(keys)
