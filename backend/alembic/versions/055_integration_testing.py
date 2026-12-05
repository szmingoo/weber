"""Integration scenarios and isolated scenario runs."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "055_integration_testing"
down_revision = "054_project_db_connections"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("integration_scenarios",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("group_name", sa.String(128), nullable=False),
        sa.Column("priority", sa.String(8), nullable=False),
        sa.Column("variables", postgresql.JSONB(), nullable=False),
        sa.Column("steps", postgresql.JSONB(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False))
    op.create_index("uq_integration_scenarios_name_group", "integration_scenarios", [sa.text("lower(name)"), sa.text("lower(group_name)")], unique=True)
    op.create_table("integration_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("scenario_id", sa.Integer(), sa.ForeignKey("integration_scenarios.id", ondelete="SET NULL"), nullable=True),
        sa.Column("scenario_name", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("results", postgresql.JSONB(), nullable=False),
        sa.Column("variables", postgresql.JSONB(), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=False))
    op.create_index("ix_integration_runs_scenario_id", "integration_runs", ["scenario_id"])
    op.create_index("ix_integration_runs_status", "integration_runs", ["status"])
    op.create_index("ix_integration_runs_created_at", "integration_runs", ["created_at"])
    op.create_index("uq_integration_run_active", "integration_runs", ["scenario_id"], unique=True, postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/integration-tests"]'::jsonb
        WHERE role = 'user' AND NOT modules @> '["/integration-tests"]'::jsonb""")


def downgrade() -> None:
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/integration-tests'")
    op.drop_table("integration_runs")
    op.drop_table("integration_scenarios")
