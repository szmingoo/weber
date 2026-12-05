"""Saved benchmark comparison tasks with references to existing data and automation."""
from alembic import op
import sqlalchemy as sa

revision = "081_benchmark_comparisons"
down_revision = "080_benchmark_data"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("benchmark_comparison_tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("benchmark_data_id", sa.Integer(), sa.ForeignKey("benchmark_data.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("automation_case_id", sa.Integer(), sa.ForeignKey("business_automation_cases.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_benchmark_comparison_tasks_owner_key", "benchmark_comparison_tasks", ["owner_key"])
    op.create_index("ix_benchmark_comparison_tasks_benchmark_data_id", "benchmark_comparison_tasks", ["benchmark_data_id"])
    op.create_index("ix_benchmark_comparison_tasks_automation_case_id", "benchmark_comparison_tasks", ["automation_case_id"])
    op.create_index("uq_benchmark_comparison_owner_name", "benchmark_comparison_tasks", ["owner_key", sa.text("lower(name)")], unique=True)
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/benchmark/comparisons"]'::jsonb
        WHERE modules @> '["/benchmark"]'::jsonb AND NOT modules @> '["/benchmark/comparisons"]'::jsonb""")


def downgrade():
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/benchmark/comparisons'")
    op.drop_table("benchmark_comparison_tasks")
