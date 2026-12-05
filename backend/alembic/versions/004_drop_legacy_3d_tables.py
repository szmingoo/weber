"""Copy leftover 3D catalog tables into client tables, then drop the 3D tables."""

from alembic import op
from sqlalchemy import text

revision = "004_drop_legacy_3d_tables"
down_revision = "003_catalog_eng_unique"
branch_labels = None
depends_on = None

_PAIRS = (
    ("test_online_3Ddata", "test_online_client_data", "engineering_id"),
    ("test_offline_3Ddata", "test_offline_client_data", "engineering_id"),
)


def _quoted_exists(conn, name: str) -> bool:
    return bool(
        conn.execute(text("SELECT to_regclass(:name) IS NOT NULL"), {"name": f'public."{name}"'}).scalar()
    )


def upgrade() -> None:
    conn = op.get_bind()
    for src, dest, key in _PAIRS:
        if not _quoted_exists(conn, src):
            continue
        conn.execute(
            text(
                f"""
                INSERT INTO {dest} (engineering_id, name, "projectPart_file_type", updated_at)
                SELECT src.engineering_id, src.name, src."projectPart_file_type", src.updated_at
                FROM "{src}" src
                ON CONFLICT (engineering_id) DO UPDATE SET
                  name = EXCLUDED.name,
                  "projectPart_file_type" = EXCLUDED."projectPart_file_type",
                  updated_at = EXCLUDED.updated_at
                """
            )
        )
        conn.execute(text(f'DROP TABLE IF EXISTS "{src}" CASCADE'))

    if _quoted_exists(conn, "test_3Ddata"):
        conn.execute(
            text(
                """
                UPDATE test_client_data AS dest
                SET
                  online_engineering_id = src.online_engineering_id,
                  offline_engineering_id = src.offline_engineering_id,
                  "projectPart_file_type" = src."projectPart_file_type",
                  updated_at = src.updated_at
                FROM "test_3Ddata" AS src
                WHERE dest.name = src.name
                   OR (
                     dest.online_engineering_id = src.online_engineering_id
                     AND dest.offline_engineering_id = src.offline_engineering_id
                   )
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO test_client_data (
                  online_engineering_id, offline_engineering_id, name, "projectPart_file_type", updated_at
                )
                SELECT
                  src.online_engineering_id, src.offline_engineering_id, src.name,
                  src."projectPart_file_type", src.updated_at
                FROM "test_3Ddata" AS src
                WHERE NOT EXISTS (
                  SELECT 1 FROM test_client_data AS dest
                  WHERE dest.name = src.name
                     OR (
                       dest.online_engineering_id = src.online_engineering_id
                       AND dest.offline_engineering_id = src.offline_engineering_id
                     )
                )
                """
            )
        )
        conn.execute(text('DROP TABLE IF EXISTS "test_3Ddata" CASCADE'))


def downgrade() -> None:
    return
