"""AI functional test generation and review."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "065_functional_testing"
down_revision = "064_frame_data_management"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("functional_test_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("files", postgresql.JSONB(), nullable=False),
        sa.Column("sources", postgresql.JSONB(), nullable=False),
        sa.Column("input_cases", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("progress", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("model_name", sa.String(128), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=False))
    for field in ("owner_key", "kind", "status", "created_at"):
        op.create_index(f"ix_functional_test_jobs_{field}", "functional_test_jobs", [field])
    op.create_index("uq_functional_test_active_owner", "functional_test_jobs", ["owner_key"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/business-tests"]'::jsonb
        WHERE role = 'user' AND NOT modules @> '["/business-tests"]'::jsonb""")


def downgrade():
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/business-tests'")
    op.drop_table("functional_test_jobs")
