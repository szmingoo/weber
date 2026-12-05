"""Add soft-delete flag to scheduled_tasks."""

from alembic import op
import sqlalchemy as sa

revision = "015_schedule_soft_delete"
down_revision = "014_api_case_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "scheduled_tasks",
        sa.Column("delete", sa.Boolean(), server_default="false", nullable=False),
    )
    op.create_index("ix_scheduled_tasks_delete", "scheduled_tasks", ["delete"])


def downgrade() -> None:
    op.drop_index("ix_scheduled_tasks_delete", table_name="scheduled_tasks")
    op.drop_column("scheduled_tasks", "delete")
