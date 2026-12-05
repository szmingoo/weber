"""Allow duplicate live task names."""

from alembic import op
from sqlalchemy import text

revision = "006_drop_live_task_name_unique"
down_revision = "005_non_client_pass_result"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP INDEX IF EXISTS test_tasks_live_name_uidx"))


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        text(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS test_tasks_live_name_uidx
            ON test_tasks (name)
            WHERE NOT delete AND NOT system_owned
            """
        )
    )
