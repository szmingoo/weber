"""Store uploaded CAD/CATIA frame files and their comparison tasks."""
from alembic import op
import sqlalchemy as sa

revision = "063_frame_upload"
down_revision = "062_comparison_env_labels"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("frame_upload_files",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("frame_type", sa.String(16), nullable=False),
        sa.Column("stored_path", sa.String(128), nullable=False, unique=True),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False))
    op.create_index("ix_frame_upload_files_frame_type", "frame_upload_files", ["frame_type"])
    op.create_table("frame_upload_tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("task_type", sa.String(16), nullable=False),
        sa.Column("file_id", sa.Integer(), sa.ForeignKey("frame_upload_files.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("parse_status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("delete", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False))
    for column in ("name", "task_type", "file_id", "status", "delete", "updated_at"):
        op.create_index("ix_frame_upload_tasks_" + column, "frame_upload_tasks", [column])


def downgrade():
    op.drop_table("frame_upload_tasks")
    op.drop_table("frame_upload_files")
