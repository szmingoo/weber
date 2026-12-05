"""非业务用例的角度类型定义（schemathesis + hypothesis 生成）。

后续 AI 生成业务用例时，可在此基础上新增分组或类型。
"""
from __future__ import annotations

# 分组顺序（前端按此顺序渲染）
GROUPS: list[str] = ["正向", "负向", "边界值", "安全性"]

# 每种角度：key / 中文名 / 所属分组
CASE_TYPES: list[dict] = [
    # 正向
    {"key": "pos_default", "label": "默认请求", "group": "正向"},
    {"key": "pos_valid", "label": "语义合法", "group": "正向"},
    {"key": "pos_required_only", "label": "仅传必要字段", "group": "正向"},
    {"key": "pos_enum", "label": "覆盖枚举组合", "group": "正向"},
    {"key": "pos_other", "label": "其他正向", "group": "正向"},
    # 负向
    {"key": "neg_missing_required", "label": "缺失必填字段", "group": "负向"},
    {"key": "neg_type", "label": "类型错误", "group": "负向"},
    {"key": "neg_format", "label": "格式错误", "group": "负向"},
    {"key": "neg_invalid", "label": "无效值", "group": "负向"},
    {"key": "neg_semantic", "label": "语义非法", "group": "负向"},
    {"key": "neg_other", "label": "其他负向", "group": "负向"},
    # 边界值
    {"key": "bnd_extreme", "label": "极大值/极小值", "group": "边界值"},
    {"key": "bnd_exceed", "label": "超出最大、最小边界值", "group": "边界值"},
    {"key": "bnd_null_empty", "label": "Null/零值/空值", "group": "边界值"},
    {"key": "bnd_string_len", "label": "字符串过长、过短", "group": "边界值"},
    # 安全性
    {"key": "sec_auth", "label": "鉴权控制", "group": "安全性"},
    {"key": "sec_sql", "label": "SQL注入", "group": "安全性"},
    {"key": "sec_xss", "label": "XSS注入", "group": "安全性"},
    {"key": "sec_cmd", "label": "命令行注入", "group": "安全性"},
    {"key": "sec_json", "label": "JSON注入", "group": "安全性"},
    {"key": "sec_nosql", "label": "NoSQL注入", "group": "安全性"},
    {"key": "sec_fuzz", "label": "模糊输入", "group": "安全性"},
]

TYPE_MAP: dict[str, dict] = {t["key"]: t for t in CASE_TYPES}
ALL_KEYS: list[str] = [t["key"] for t in CASE_TYPES]


def types_by_group() -> dict[str, list[dict]]:
    """按分组返回类型列表，保持 GROUPS 顺序。"""
    out: dict[str, list[dict]] = {g: [] for g in GROUPS}
    for t in CASE_TYPES:
        out[t["group"]].append(t)
    return out
