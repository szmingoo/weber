"""Business automation runs recorded for headless Playwright replay."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "075_business_automation_runs"
down_revision = "074_drop_business_automation"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "business_automation_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("steps_text", sa.Text(), nullable=False),
        sa.Column("script", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("steps", postgresql.JSONB(), nullable=False),
        sa.Column("screenshot_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_business_automation_runs_owner_key", "business_automation_runs", ["owner_key"])
    op.create_index("ix_business_automation_runs_created_at", "business_automation_runs", ["created_at"])
    op.create_index(
        "uq_business_automation_run_active",
        "business_automation_runs",
        ["owner_key"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/business-tests/automation"]'::jsonb
        WHERE modules @> '["/business-tests"]'::jsonb AND NOT modules @> '["/business-tests/automation"]'::jsonb""")


def downgrade():
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/business-tests/automation'")
    op.drop_index("uq_business_automation_run_active", table_name="business_automation_runs")
    op.drop_index("ix_business_automation_runs_created_at", table_name="business_automation_runs")
    op.drop_index("ix_business_automation_runs_owner_key", table_name="business_automation_runs")
    op.drop_table("business_automation_runs")
