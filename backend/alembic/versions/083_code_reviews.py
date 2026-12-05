"""Isolated GitLab merge request review tasks."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "083_code_reviews"
down_revision = "082_automation_recording_drafts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "code_reviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("project", sa.String(255), nullable=False),
        sa.Column("mr_iid", sa.Integer(), nullable=False),
        sa.Column("mr_url", sa.String(1024), nullable=False),
        sa.Column("clone_url", sa.String(1024), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("base_sha", sa.String(40), nullable=False),
        sa.Column("head_sha", sa.String(40), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_code_reviews_owner_key", "code_reviews", ["owner_key"])
    op.create_index(
        "uq_code_reviews_active_owner", "code_reviews", ["owner_key"], unique=True,
        postgresql_where=sa.text("status IN ('queued', 'pulling', 'reviewing')"),
    )


def downgrade():
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/code-reviews'")
    op.drop_table("code_reviews")
