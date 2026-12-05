"""Persist CAD frame reparse progress and mutation boundaries."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "069_frame_reparse"
down_revision = "068_business_parallel_jobs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("frame_reparse_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("frame_upload_tasks.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("lock_key", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("environment", sa.String(64), nullable=False),
        sa.Column("environment_revision", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("file_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("source_configs", postgresql.JSONB(), nullable=False),
        sa.Column("items", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=False))
    op.create_index("ix_frame_reparse_runs_task_id", "frame_reparse_runs", ["task_id"])
    op.create_index("uq_frame_reparse_active", "frame_reparse_runs", ["lock_key"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))


def downgrade():
    op.drop_table("frame_reparse_runs")
