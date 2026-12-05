"""Unique engineering_id on catalog side tables."""

from alembic import op
from sqlalchemy import text

revision = "003_catalog_eng_unique"
down_revision = "002_schema_cleanup"
branch_labels = None
depends_on = None


def _dedupe(conn, table: str) -> None:
    conn.execute(
        text(
            f"""
            DELETE FROM {table} a
            USING {table} b
            WHERE a.engineering_id = b.engineering_id AND a.id > b.id
            """
        )
    )


def upgrade() -> None:
    conn = op.get_bind()
    _dedupe(conn, "test_online_client_data")
    _dedupe(conn, "test_offline_client_data")
    conn.execute(
        text(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS test_online_client_data_eng_uidx
            ON test_online_client_data (engineering_id)
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS test_offline_client_data_eng_uidx
            ON test_offline_client_data (engineering_id)
            """
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP INDEX IF EXISTS test_online_client_data_eng_uidx"))
    conn.execute(text("DROP INDEX IF EXISTS test_offline_client_data_eng_uidx"))
