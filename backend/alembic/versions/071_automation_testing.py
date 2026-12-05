"""Imported cases and browser execution history."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "071_automation_testing"
down_revision = "070_frame_comparison"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("automation_tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("file", JSONB(), nullable=False),
        sa.Column("base_url", sa.String(2000), nullable=False),
        sa.Column("browser_mode", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False))
    op.create_index("ix_automation_tasks_owner_key", "automation_tasks", ["owner_key"])
    op.create_table("automation_cases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("automation_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("number", sa.String(128), nullable=False),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("precondition", sa.Text(), nullable=False),
        sa.Column("steps", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("last_run_id", sa.Integer(), nullable=True))
    op.create_index("ix_automation_cases_task_id", "automation_cases", ["task_id"])
    op.create_table("automation_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("case_id", sa.Integer(), sa.ForeignKey("automation_cases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("browser_mode", sa.String(16), nullable=False),
        sa.Column("base_url", sa.String(2000), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("results", JSONB(), nullable=False),
        sa.Column("model_name", sa.String(128), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=False))
    op.create_index("ix_automation_runs_case_id", "automation_runs", ["case_id"])
    op.create_index("uq_automation_case_active", "automation_runs", ["case_id"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))


def downgrade():
    op.drop_table("automation_runs")
    op.drop_table("automation_cases")
    op.drop_table("automation_tasks")
