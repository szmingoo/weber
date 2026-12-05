"""Snapshot comparison environment and prepared JSON generation."""
from alembic import op
import sqlalchemy as sa

revision = "059_client_environment"
down_revision = "058_client_reparse"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("client_reparse_runs", sa.Column("environment", sa.String(32), nullable=False, server_default="production"))
    op.add_column("task_executions", sa.Column("comparison_environment", sa.String(32), nullable=True))
    op.add_column("task_executions", sa.Column("json_source_run_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_execution_json_source_run", "task_executions", "client_reparse_runs", ["json_source_run_id"], ["id"], ondelete="SET NULL")


def downgrade():
    op.drop_constraint("fk_execution_json_source_run", "task_executions", type_="foreignkey")
    op.drop_column("task_executions", "json_source_run_id")
    op.drop_column("task_executions", "comparison_environment")
    op.drop_column("client_reparse_runs", "environment")
