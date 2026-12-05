"""Authenticated security baseline scans and sidebar visibility."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "079_security_testing"
down_revision = "078_design_automation"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("security_test_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("target_url", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("progress", sa.String(255), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime()),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_security_test_runs_owner_key", "security_test_runs", ["owner_key"])
    op.create_index("ix_security_test_runs_created_at", "security_test_runs", ["created_at"])
    op.create_index("uq_security_test_run_active", "security_test_runs", ["owner_key"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'login', 'scanning')"))
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/security-test"]'::jsonb
        WHERE NOT modules @> '["/security-test"]'::jsonb""")


def downgrade():
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/security-test'")
    op.drop_table("security_test_runs")
