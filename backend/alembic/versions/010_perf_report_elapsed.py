"""Add elapsed_ms to perf_reports."""

from alembic import op
import sqlalchemy as sa

revision = "010_perf_report_elapsed"
down_revision = "009_perf_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("perf_reports", sa.Column("elapsed_ms", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("perf_reports", "elapsed_ms")
