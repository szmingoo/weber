"""Persist two-sided client reparse jobs and per-file recovery information."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "058_client_reparse"
down_revision = "057_requirement_reviews"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("client_reparse_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("lock_key", sa.String(32), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source_configs", postgresql.JSONB(), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime()),
        sa.Column("finished_at", sa.DateTime()),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=False))
    op.create_index("uq_client_reparse_active", "client_reparse_runs", ["lock_key"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.create_table("client_reparse_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("client_reparse_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("side", sa.String(16), nullable=False),
        sa.Column("name", sa.String(512), nullable=False),
        sa.Column("original_id", sa.String(64), nullable=False),
        sa.Column("parent_id", sa.String(64), nullable=False),
        sa.Column("production_json", sa.Text(), nullable=False),
        sa.Column("new_ids", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("delete_succeeded", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("error", sa.Text()),
        sa.Column("response", postgresql.JSONB(), nullable=False),
        sa.Column("dtf", postgresql.JSONB(), nullable=False),
        sa.Column("finished_at", sa.DateTime()),
        sa.UniqueConstraint("run_id", "side", "original_id"))
    op.create_index("ix_client_reparse_items_run_id", "client_reparse_items", ["run_id"])


def downgrade():
    op.drop_table("client_reparse_items")
    op.drop_table("client_reparse_runs")
