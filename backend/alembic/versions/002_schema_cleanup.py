"""Boolean flags, JSON type counts, unique live task names."""

from alembic import op
from sqlalchemy import text

from app.models import COUNT_TASK_TYPES

revision = "002_schema_cleanup"
down_revision = "001_legacy"
branch_labels = None
depends_on = None

_INT_TYPES = ("integer", "smallint", "bigint")


def _data_type(conn, table: str, column: str) -> str | None:
    row = conn.execute(
        text(
            """
            SELECT data_type
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = :table AND column_name = :column
            """
        ),
        {"table": table, "column": column},
    ).first()
    return str(row[0]) if row else None


def _has_column(conn, table: str, column: str) -> bool:
    return _data_type(conn, table, column) is not None


def _to_boolean(conn, table: str, column: str, default: str) -> None:
    data_type = _data_type(conn, table, column)
    if data_type is None or data_type == "boolean":
        return
    if data_type not in _INT_TYPES:
        return
    conn.execute(text(f'ALTER TABLE {table} ALTER COLUMN "{column}" DROP DEFAULT'))
    conn.execute(
        text(
            f'ALTER TABLE {table} ALTER COLUMN "{column}" TYPE BOOLEAN '
            f'USING (COALESCE("{column}", 0) <> 0)'
        )
    )
    conn.execute(text(f'ALTER TABLE {table} ALTER COLUMN "{column}" SET DEFAULT {default}'))
    conn.execute(text(f'ALTER TABLE {table} ALTER COLUMN "{column}" SET NOT NULL'))


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP INDEX IF EXISTS scheduled_tasks_eng_ids_uidx"))
    conn.execute(text("DROP INDEX IF EXISTS test_tasks_live_name_uidx"))
    _to_boolean(conn, "test_tasks", "delete", "false")
    _to_boolean(conn, "test_tasks", "system_owned", "false")
    _to_boolean(conn, "scheduled_tasks", "enabled", "true")
    _to_boolean(conn, "scheduled_tasks", "catalog_run", "false")

    conn.execute(text("ALTER TABLE task_executions ADD COLUMN IF NOT EXISTS type_counts JSONB NOT NULL DEFAULT '{}'::jsonb"))
    for side in ("online", "offline"):
        for task_type in COUNT_TASK_TYPES:
            column = f"{side}_{task_type}"
            if not _has_column(conn, "task_executions", column):
                continue
            conn.execute(
                text(
                    f"""
                    UPDATE task_executions
                    SET type_counts = jsonb_set(
                      jsonb_set(
                        COALESCE(type_counts, '{{}}'::jsonb),
                        ARRAY['{side}'],
                        COALESCE(type_counts->'{side}', '{{}}'::jsonb),
                        true
                      ),
                      ARRAY['{side}', '{task_type}'],
                      to_jsonb(COALESCE("{column}", 0)),
                      true
                    )
                    """
                )
            )
            conn.execute(text(f'ALTER TABLE task_executions DROP COLUMN IF EXISTS "{column}"'))

    conn.execute(
        text(
            """
            WITH dups AS (
              SELECT id, ROW_NUMBER() OVER (PARTITION BY name ORDER BY id) AS rn
              FROM test_tasks
              WHERE NOT delete AND NOT system_owned
            )
            UPDATE test_tasks t
            SET name = t.name || ' #' || t.id
            FROM dups
            WHERE t.id = dups.id AND dups.rn > 1
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS test_tasks_live_name_uidx
            ON test_tasks (name)
            WHERE NOT delete AND NOT system_owned
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS scheduled_tasks_eng_ids_uidx
            ON scheduled_tasks (online_engineering_id, offline_engineering_id)
            WHERE enabled
              AND online_engineering_id IS NOT NULL
              AND offline_engineering_id IS NOT NULL
            """
        )
    )


def downgrade() -> None:
    pass
