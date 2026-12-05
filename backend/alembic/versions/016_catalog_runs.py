"""Add catalog_runs table + task_executions.catalog_run_id for scheduled data-compare rounds."""

from alembic import op
import sqlalchemy as sa

revision = "016_catalog_runs"
down_revision = "015_schedule_soft_delete"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "schedule_id",
            sa.Integer(),
            sa.ForeignKey("scheduled_tasks.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("started_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_catalog_runs_schedule_id", "catalog_runs", ["schedule_id"])
    op.create_index("ix_catalog_runs_started_at", "catalog_runs", ["started_at"])
    op.add_column(
        "task_executions",
        sa.Column(
            "catalog_run_id",
            sa.Integer(),
            sa.ForeignKey("catalog_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_task_executions_catalog_run_id", "task_executions", ["catalog_run_id"])


def downgrade() -> None:
    op.drop_index("ix_task_executions_catalog_run_id", table_name="task_executions")
    op.drop_column("task_executions", "catalog_run_id")
    op.drop_index("ix_catalog_runs_started_at", table_name="catalog_runs")
    op.drop_index("ix_catalog_runs_schedule_id", table_name="catalog_runs")
    op.drop_table("catalog_runs")
