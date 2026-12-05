"""Separate saved automation cases from headless replay runs."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "076_business_automation_cases"
down_revision = "075_business_automation_runs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "business_automation_cases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("steps_text", sa.Text(), nullable=False),
        sa.Column("script", sa.Text(), nullable=False, server_default=""),
        sa.Column("actions", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("record_status", sa.String(16), nullable=False, server_default="idle"),
        sa.Column("record_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_business_automation_cases_owner_key", "business_automation_cases", ["owner_key"])
    op.add_column("business_automation_runs", sa.Column("case_id", sa.Integer(), nullable=True))
    op.create_index("ix_business_automation_runs_case_id", "business_automation_runs", ["case_id"])
    op.create_foreign_key(
        "fk_business_automation_runs_case_id",
        "business_automation_runs",
        "business_automation_cases",
        ["case_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade():
    op.drop_constraint("fk_business_automation_runs_case_id", "business_automation_runs", type_="foreignkey")
    op.drop_index("ix_business_automation_runs_case_id", table_name="business_automation_runs")
    op.drop_column("business_automation_runs", "case_id")
    op.drop_index("ix_business_automation_cases_owner_key", table_name="business_automation_cases")
    op.drop_table("business_automation_cases")
