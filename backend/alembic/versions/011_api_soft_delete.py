"""Add soft-delete columns to api_interfaces and api_test_cases."""

from alembic import op
import sqlalchemy as sa

revision = "011_api_soft_delete"
down_revision = "010_perf_report_elapsed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "api_interfaces",
        sa.Column("delete", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "api_test_cases",
        sa.Column("delete", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )


def downgrade() -> None:
    op.drop_column("api_test_cases", "delete")
    op.drop_column("api_interfaces", "delete")
