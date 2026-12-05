"""Persist UI design comparisons and enable the sidebar module."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "077_design_comparison"
down_revision = "076_business_automation_cases"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "design_comparisons",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("artifact_key", sa.String(32), nullable=False, unique=True),
        sa.Column("figma_url", sa.Text(), nullable=False),
        sa.Column("file_key", sa.String(128), nullable=False),
        sa.Column("node_id", sa.String(128), nullable=False),
        sa.Column("image_name", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("progress", sa.String(255), nullable=False),
        sa.Column("design", postgresql.JSONB(), nullable=False),
        sa.Column("screenshot", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("model_name", sa.String(128), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime()),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_design_comparisons_owner_key", "design_comparisons", ["owner_key"])
    op.create_index("ix_design_comparisons_created_at", "design_comparisons", ["created_at"])
    op.create_index("uq_design_comparison_active", "design_comparisons", ["owner_key"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/design-comparison"]'::jsonb
        WHERE NOT modules @> '["/design-comparison"]'::jsonb""")


def downgrade():
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/design-comparison'")
    op.drop_table("design_comparisons")
