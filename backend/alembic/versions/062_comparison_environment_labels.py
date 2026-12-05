"""Keep environment names with historical reparse and comparison snapshots."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "062_comparison_env_labels"
down_revision = "061_single_client_reparse"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("client_reparse_runs", "task_executions"):
        op.add_column(table, sa.Column("environment_labels", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))


def downgrade():
    for table in ("client_reparse_runs", "task_executions"):
        op.drop_column(table, "environment_labels")
