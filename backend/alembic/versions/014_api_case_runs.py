"""Add api_case_runs table for scheduled interface-automation results."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "014_api_case_runs"
down_revision = "013_api_case_assertions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_case_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "schedule_id",
            sa.Integer(),
            sa.ForeignKey("scheduled_tasks.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("ran_at", sa.DateTime(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("passed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "detail",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.create_index("ix_api_case_runs_schedule_id", "api_case_runs", ["schedule_id"])
    op.create_index("ix_api_case_runs_ran_at", "api_case_runs", ["ran_at"])


def downgrade() -> None:
    op.drop_index("ix_api_case_runs_ran_at", table_name="api_case_runs")
    op.drop_index("ix_api_case_runs_schedule_id", table_name="api_case_runs")
    op.drop_table("api_case_runs")
