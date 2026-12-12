"""Store TESTAR exploration runs and report availability."""
from alembic import op
import sqlalchemy as sa

revision = "092_exploratory_tests"
down_revision = "091_weak_network"


def upgrade():
    op.create_table(
        "exploratory_test_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("max_actions", sa.Integer(), nullable=False),
        sa.Column("max_seconds", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("report_ready", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime()),
        sa.Column("finished_at", sa.DateTime()),
    )
    op.create_index("ix_exploratory_test_runs_owner_id", "exploratory_test_runs", ["owner_key", "id"])
    op.create_index(
        "uq_exploratory_test_runs_active", "exploratory_test_runs", ["owner_key"], unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )


def downgrade():
    op.drop_table("exploratory_test_runs")
