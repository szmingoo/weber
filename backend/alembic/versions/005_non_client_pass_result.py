"""Mark finished export / cloud-parse / projection executions as passed."""

from alembic import op
from sqlalchemy import text

revision = "005_non_client_pass_result"
down_revision = "004_drop_legacy_3d_tables"
branch_labels = None
depends_on = None

_PASSED = '{"result": "通过"}'


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        text(
            """
            UPDATE task_executions AS e
            SET compare_json_result = :passed
            FROM test_tasks AS t
            WHERE e.task_id = t.id
              AND NOT (
                  t.type = 'data_upload'
                  AND COALESCE(t.sub_type, '') IN ('client', '3d')
              )
              AND e.ai_report IS NOT NULL
              AND btrim(e.ai_report) <> ''
            """
        ),
        {"passed": _PASSED},
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        text(
            """
            UPDATE task_executions AS e
            SET compare_json_result = NULL
            FROM test_tasks AS t
            WHERE e.task_id = t.id
              AND NOT (
                  t.type = 'data_upload'
                  AND COALESCE(t.sub_type, '') IN ('client', '3d')
              )
              AND e.compare_json_result = :passed
            """
        ),
        {"passed": _PASSED},
    )
