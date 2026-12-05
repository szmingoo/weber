from __future__ import annotations

import logging

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.config import BACKEND_DIR, settings

logger = logging.getLogger(__name__)

MIGRATION_LOCK_ID = 87423016
# 第一个迁移会用当前 models 直接建全量表，之后就不再重跑它后面的增量迁移
FIRST_REVISION = "001_legacy"


def _current_revision(engine) -> str | None:  # noqa: ANN001
    """当前库已标记的迁移版本；全新库（无 alembic_version 表）返回 None。"""
    with engine.connect() as conn:
        if not inspect(conn).has_table("alembic_version"):
            return None
        row = conn.execute(text("SELECT version_num FROM alembic_version")).fetchone()
        return row[0] if row else None


def run_migrations() -> None:
    engine = create_engine(settings.sync_database_url)
    try:
        with engine.connect() as lock_conn:
            lock_conn.execute(text(f"SELECT pg_advisory_lock({MIGRATION_LOCK_ID})"))
            lock_conn.commit()
            try:
                cfg = Config(str(BACKEND_DIR / "alembic.ini"))
                cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
                cfg.set_main_option("sqlalchemy.url", settings.sync_database_url)
                revision = _current_revision(engine)
                if revision in (None, FIRST_REVISION):
                    # 全新库：001_legacy 里的 apply_legacy_schema 会按当前 models 建出全量表，
                    # 再往后跑增量迁移（ADD COLUMN 等）会撞 duplicate column。
                    # 因此空库只执行 001 完成建表，然后直接 stamp 到最新版本。
                    logger.info("empty database: bootstrap to %s then stamp head", FIRST_REVISION)
                    if revision is None:
                        command.upgrade(cfg, FIRST_REVISION)
                    command.stamp(cfg, "head")
                    logger.info("alembic bootstrap complete")
                else:
                    logger.info("running alembic upgrade head")
                    command.upgrade(cfg, "head")
                    logger.info("alembic upgrade complete")
            finally:
                lock_conn.execute(text(f"SELECT pg_advisory_unlock({MIGRATION_LOCK_ID})"))
                lock_conn.commit()
    finally:
        engine.dispose()
