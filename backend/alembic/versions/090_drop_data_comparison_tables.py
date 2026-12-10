"""Drop data-comparison (model/frame upload) specific tables.

The data-comparison feature has been retired; only the shared task/execution/
schedule tables remain. This migration removes its dedicated tables so a fresh
deploy and an existing one converge to the same schema.
"""
from alembic import op
import sqlalchemy as sa

revision = "090_drop_data_comparison_tables"
down_revision = "089_multimodal_images"
branch_labels = None
depends_on = None

# 共用表上指向专属表的外键，删表前需先解除（列本身保留，历史字段只读）
_FKS = (
    ("test_tasks", "test_tasks_test_client_data_id_fkey"),
    ("task_executions", "task_executions_catalog_run_id_fkey"),
    ("task_executions", "task_executions_json_source_run_id_fkey"),
)

# 专属表：数据对比（数模/图框上传）、定时巡检轮次、重解析
_TABLES = (
    "client_reparse_items",
    "client_reparse_runs",
    "catalog_runs",
    "test_client_data",
    "test_online_client_data",
    "test_offline_client_data",
)


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    for table, fk in _FKS:
        if table in existing_tables:
            fks = {item["name"] for item in inspector.get_foreign_keys(table)}
            if fk in fks:
                op.drop_constraint(fk, table, type_="foreignkey")
    for table in _TABLES:
        if table in existing_tables:
            op.drop_table(table)


def downgrade():
    # 数据对比功能已摘除，无法恢复数据；仅重建空表结构由历史迁移 058 等负责。
    pass
