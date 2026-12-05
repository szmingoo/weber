"""Remember when a schedule rule was changed."""

from alembic import op
import sqlalchemy as sa

revision = "007_schedule_anchor"
down_revision = "006_drop_live_task_name_unique"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("scheduled_tasks", sa.Column("schedule_anchor_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("scheduled_tasks", "schedule_anchor_at")
