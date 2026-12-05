"""Persist the task and selected file for a single-data reparse."""
from alembic import op
import sqlalchemy as sa

revision = "061_single_client_reparse"
down_revision = "060_environment_revision"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("client_reparse_runs", sa.Column("task_id", sa.Integer(), nullable=True))
    op.add_column("client_reparse_runs", sa.Column("data_name", sa.String(512), nullable=True))
    op.create_foreign_key("fk_client_reparse_task", "client_reparse_runs", "test_tasks", ["task_id"], ["id"], ondelete="SET NULL")


def downgrade():
    op.drop_constraint("fk_client_reparse_task", "client_reparse_runs", type_="foreignkey")
    op.drop_column("client_reparse_runs", "data_name")
    op.drop_column("client_reparse_runs", "task_id")
