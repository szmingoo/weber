"""Add perf_reports table."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision = "009_perf_reports"
down_revision = "008_api_interfaces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "perf_reports",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "interface_id",
            sa.Integer(),
            sa.ForeignKey("api_interfaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=text("'{}'::jsonb"),
        ),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_requests", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("success_rate", sa.Float(), nullable=False, server_default="0"),
        sa.Column("qps", sa.Float(), nullable=False, server_default="0"),
        sa.Column(
            "stats",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=text("'{}'::jsonb"),
        ),
        sa.Column(
            "steps",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=text("'[]'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_perf_reports_interface_id", "perf_reports", ["interface_id"])
    op.create_index("ix_perf_reports_run_id", "perf_reports", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_perf_reports_run_id", table_name="perf_reports")
    op.drop_index("ix_perf_reports_interface_id", table_name="perf_reports")
    op.drop_table("perf_reports")
