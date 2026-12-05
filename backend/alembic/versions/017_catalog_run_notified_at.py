"""Add catalog_runs.notified_at as idempotent sentinel for DingTalk round notification.

Before this column, whether a round already pushed its card was inferred from the task status
transition (RUNNING -> COMPLETED). That transition is also written by _mark_completed_if_ready /
refresh_running_tasks as soon as the last execution finishes, so the sentinel was consumed before
the notify branch could observe it: client_upload rounds never pushed. notified_at lives on the
round row and is written only after a real send.
"""

from alembic import op
import sqlalchemy as sa

revision = "017_catalog_run_notified_at"
down_revision = "016_catalog_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "catalog_runs",
        sa.Column("notified_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("catalog_runs", "notified_at")
