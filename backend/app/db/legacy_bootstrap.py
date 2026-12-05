from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.database import Base
from app import models  # noqa: F401

logger = logging.getLogger(__name__)


def apply_legacy_schema(conn: Connection) -> None:
    conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
    conn.execute(
        text(
            """
            DO $$
            BEGIN
              IF to_regclass('public.test_data') IS NOT NULL
                 AND to_regclass('public.test_client_data') IS NULL
                 AND to_regclass('public."test_3Ddata"') IS NULL THEN
                ALTER TABLE test_data RENAME TO test_client_data;
              END IF;
              IF to_regclass('public."test_3Ddata"') IS NOT NULL
                 AND to_regclass('public.test_client_data') IS NULL THEN
                ALTER TABLE "test_3Ddata" RENAME TO test_client_data;
              END IF;
              IF to_regclass('public.test_offline_data') IS NOT NULL
                 AND to_regclass('public.test_offline_client_data') IS NULL
                 AND to_regclass('public."test_offline_3Ddata"') IS NULL THEN
                ALTER TABLE test_offline_data RENAME TO test_offline_client_data;
              END IF;
              IF to_regclass('public."test_offline_3Ddata"') IS NOT NULL
                 AND to_regclass('public.test_offline_client_data') IS NULL THEN
                ALTER TABLE "test_offline_3Ddata" RENAME TO test_offline_client_data;
              END IF;
              IF to_regclass('public.test_online_data') IS NOT NULL
                 AND to_regclass('public.test_online_client_data') IS NULL
                 AND to_regclass('public."test_online_3Ddata"') IS NULL THEN
                ALTER TABLE test_online_data RENAME TO test_online_client_data;
              END IF;
              IF to_regclass('public."test_online_3Ddata"') IS NOT NULL
                 AND to_regclass('public.test_online_client_data') IS NULL THEN
                ALTER TABLE "test_online_3Ddata" RENAME TO test_online_client_data;
              END IF;
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'test_tasks'
                  AND column_name = 'test_data_id'
              ) AND NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'test_tasks'
                  AND column_name IN ('test_client_data_id', 'test_3Ddata_id')
              ) THEN
                ALTER TABLE test_tasks DROP CONSTRAINT IF EXISTS test_tasks_test_data_id_fkey;
                ALTER TABLE test_tasks RENAME COLUMN test_data_id TO test_client_data_id;
              END IF;
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'test_tasks'
                  AND column_name = 'test_3Ddata_id'
              ) AND NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'test_tasks'
                  AND column_name = 'test_client_data_id'
              ) THEN
                ALTER TABLE test_tasks DROP CONSTRAINT IF EXISTS "test_tasks_test_3Ddata_id_fkey";
                ALTER TABLE test_tasks RENAME COLUMN "test_3Ddata_id" TO test_client_data_id;
              END IF;
            END $$;
            """
        )
    )
    Base.metadata.create_all(bind=conn)
    conn.execute(text("ALTER TABLE test_tasks ADD COLUMN IF NOT EXISTS sub_type VARCHAR(32)"))
    conn.execute(text("UPDATE test_tasks SET sub_type = 'client' WHERE sub_type = '3d'"))
    conn.execute(
        text(
            """
            UPDATE test_tasks
            SET config = jsonb_set(COALESCE(config, '{}'::jsonb), '{sub_type}', '"client"')
            WHERE config->>'sub_type' = '3d'
            """
        )
    )
    conn.execute(
        text(
            """
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'test_tasks' AND column_name = 'status'
                  AND data_type IN ('character varying', 'text')
              ) THEN
                ALTER TABLE test_tasks ALTER COLUMN status DROP DEFAULT;
                ALTER TABLE test_tasks ALTER COLUMN status TYPE INTEGER USING (
                  CASE status
                    WHEN 'pending' THEN 0
                    WHEN 'running' THEN 1
                    WHEN 'completed' THEN 2
                    ELSE 0
                  END
                );
                ALTER TABLE test_tasks ALTER COLUMN status SET DEFAULT 0;
              END IF;
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'task_executions' AND column_name = 'status'
                  AND data_type IN ('character varying', 'text')
              ) THEN
                ALTER TABLE task_executions ALTER COLUMN status DROP DEFAULT;
                ALTER TABLE task_executions ALTER COLUMN status TYPE INTEGER USING (
                  CASE status
                    WHEN 'pending' THEN 0
                    WHEN 'failed' THEN 0
                    WHEN 'running' THEN 1
                    WHEN 'completed' THEN 2
                    ELSE 0
                  END
                );
                ALTER TABLE task_executions ALTER COLUMN status SET DEFAULT 1;
              END IF;
            END $$;
            """
        )
    )
    conn.execute(text("ALTER TABLE test_tasks DROP COLUMN IF EXISTS input_oss_path"))
    conn.execute(text("ALTER TABLE task_executions DROP COLUMN IF EXISTS report_oss_path"))
    conn.execute(
        text(
            """
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'task_executions'
                  AND column_name = 'report_data'
              ) AND NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'task_executions'
                  AND column_name = 'ai_report'
              ) THEN
                ALTER TABLE task_executions RENAME COLUMN report_data TO ai_report;
              END IF;
            END $$;
            """
        )
    )
    conn.execute(text("ALTER TABLE task_executions ADD COLUMN IF NOT EXISTS ai_report TEXT"))
    conn.execute(
        text(
            """
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'task_executions'
                  AND column_name = 'ai_report'
                  AND data_type = 'jsonb'
              ) THEN
                ALTER TABLE task_executions
                  ALTER COLUMN ai_report TYPE TEXT USING ai_report::text;
              END IF;
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'task_executions'
                  AND column_name = 'report_data'
              ) THEN
                UPDATE task_executions
                SET ai_report = report_data::text
                WHERE ai_report IS NULL AND report_data IS NOT NULL;
                ALTER TABLE task_executions DROP COLUMN report_data;
              END IF;
            END $$;
            """
        )
    )
    conn.execute(text("ALTER TABLE task_executions DROP COLUMN IF EXISTS status"))
    conn.execute(text("ALTER TABLE task_executions DROP COLUMN IF EXISTS summary"))
    conn.execute(text("ALTER TABLE task_executions ADD COLUMN IF NOT EXISTS phase VARCHAR(32) NOT NULL DEFAULT 'queued'"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_task_executions_phase ON task_executions (phase)"))
    conn.execute(
        text(
            """
            UPDATE task_executions
            SET phase = 'done'
            WHERE ai_report IS NOT NULL AND btrim(ai_report) <> ''
              AND phase IS DISTINCT FROM 'done'
              AND phase IS DISTINCT FROM 'failed'
            """
        )
    )
    conn.execute(text("UPDATE task_executions SET celery_task_id = '' WHERE celery_task_id = 'dispatching'"))
    conn.execute(
        text(
            """
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'task_executions'
                  AND column_name = 'execution_time'
                  AND data_type = 'integer'
              ) THEN
                ALTER TABLE task_executions DROP COLUMN execution_time;
              END IF;
            END $$;
            """
        )
    )
    conn.execute(text("ALTER TABLE task_executions ADD COLUMN IF NOT EXISTS execution_time TIMESTAMP"))
    conn.execute(
        text(
            """
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'test_tasks'
                  AND column_name = 'created_at'
                  AND data_type = 'timestamp with time zone'
              ) THEN
                ALTER TABLE test_tasks
                  ALTER COLUMN created_at TYPE TIMESTAMP
                  USING date_trunc('second', created_at AT TIME ZONE 'Asia/Shanghai');
              END IF;
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'test_tasks'
                  AND column_name = 'updated_at'
                  AND data_type = 'timestamp with time zone'
              ) THEN
                ALTER TABLE test_tasks
                  ALTER COLUMN updated_at TYPE TIMESTAMP
                  USING date_trunc('second', updated_at AT TIME ZONE 'Asia/Shanghai');
              ELSE
                UPDATE test_tasks SET updated_at = date_trunc('second', updated_at);
              END IF;
            END $$;
            """
        )
    )
    conn.execute(text("ALTER TABLE task_executions DROP COLUMN IF EXISTS started_at"))
    conn.execute(text("ALTER TABLE task_executions DROP COLUMN IF EXISTS finished_at"))
    conn.execute(text("ALTER TABLE task_executions DROP CONSTRAINT IF EXISTS task_executions_task_id_key"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_task_executions_task_id ON task_executions (task_id)"))
    conn.execute(text("ALTER TABLE test_tasks ADD COLUMN IF NOT EXISTS test_client_data_id INTEGER"))
    conn.execute(text("ALTER TABLE test_tasks DROP CONSTRAINT IF EXISTS test_tasks_test_data_id_fkey"))
    conn.execute(text('ALTER TABLE test_tasks DROP CONSTRAINT IF EXISTS "test_tasks_test_3Ddata_id_fkey"'))
    conn.execute(text("ALTER TABLE test_tasks DROP CONSTRAINT IF EXISTS test_tasks_test_client_data_id_fkey"))
    conn.execute(
        text(
            """
            UPDATE test_tasks t
            SET test_client_data_id = NULL
            WHERE t.test_client_data_id IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM test_client_data d WHERE d.id = t.test_client_data_id
              )
            """
        )
    )
    conn.execute(
        text(
            "ALTER TABLE test_tasks ADD CONSTRAINT test_tasks_test_client_data_id_fkey "
            "FOREIGN KEY (test_client_data_id) REFERENCES test_client_data(id) ON DELETE SET NULL"
        )
    )
    conn.execute(text("ALTER TABLE test_client_data ADD COLUMN IF NOT EXISTS online_engineering_id VARCHAR(64)"))
    conn.execute(text("ALTER TABLE test_client_data ADD COLUMN IF NOT EXISTS offline_engineering_id VARCHAR(64)"))
    conn.execute(
        text(
            """
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'test_client_data' AND column_name = 'engineering_id'
              ) THEN
                UPDATE test_client_data SET online_engineering_id = engineering_id
                WHERE online_engineering_id IS NULL AND engineering_id IS NOT NULL;
                UPDATE test_client_data SET offline_engineering_id = engineering_id
                WHERE offline_engineering_id IS NULL AND engineering_id IS NOT NULL;
                ALTER TABLE test_client_data DROP COLUMN engineering_id;
              END IF;
            END $$;
            """
        )
    )
    for table_name in ("test_online_client_data", "test_offline_client_data"):
        quoted = f'"{table_name}"'
        conn.execute(text(f"ALTER TABLE {quoted} ADD COLUMN IF NOT EXISTS id INTEGER"))
        conn.execute(text(f"CREATE SEQUENCE IF NOT EXISTS {table_name}_id_seq"))
        conn.execute(text(f"ALTER TABLE {quoted} ALTER COLUMN id SET DEFAULT nextval('{table_name}_id_seq'::regclass)"))
        conn.execute(text(f"UPDATE {quoted} SET id = nextval('{table_name}_id_seq') WHERE id IS NULL"))
        conn.execute(text(f"ALTER SEQUENCE {table_name}_id_seq OWNED BY {quoted}.id"))
        conn.execute(
            text(
                f"SELECT setval('{table_name}_id_seq', "
                f"COALESCE((SELECT MAX(id) FROM {quoted}), 1), "
                f"EXISTS (SELECT 1 FROM {quoted}))"
            )
        )
        conn.execute(text(f"ALTER TABLE {quoted} ALTER COLUMN id SET NOT NULL"))
        conn.execute(text(f"DROP INDEX IF EXISTS ix_{table_name}_engineering_id"))
        conn.execute(
            text(
                f"""
                DO $$
                BEGIN
                  IF NOT EXISTS (
                    SELECT 1
                    FROM pg_constraint con
                    JOIN pg_class c ON c.oid = con.conrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public'
                      AND c.relname = '{table_name}'
                      AND con.contype = 'p'
                  ) THEN
                    ALTER TABLE {quoted} ADD CONSTRAINT {table_name}_pkey PRIMARY KEY (id);
                  END IF;
                END $$;
                """
            )
        )
    conn.execute(text("ALTER TABLE task_executions ADD COLUMN IF NOT EXISTS compare_json_result TEXT"))
    for table_name in ("test_tasks", "task_executions"):
        conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS data_name VARCHAR(512)"))
        conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS online_engineering_id VARCHAR(64)"))
        conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS offline_engineering_id VARCHAR(64)"))
    conn.execute(
        text(
            """
            UPDATE test_tasks t
            SET data_name = d.name,
                online_engineering_id = d.online_engineering_id,
                offline_engineering_id = d.offline_engineering_id
            FROM test_client_data d
            WHERE t.test_client_data_id = d.id
              AND t.online_engineering_id IS NULL
            """
        )
    )
    conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN IF NOT EXISTS data_name VARCHAR(512)"))
    conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN IF NOT EXISTS online_engineering_id VARCHAR(64)"))
    conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN IF NOT EXISTS offline_engineering_id VARCHAR(64)"))
    conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN IF NOT EXISTS target VARCHAR(32)"))
    conn.execute(text("ALTER TABLE test_tasks ADD COLUMN IF NOT EXISTS delete BOOLEAN NOT NULL DEFAULT false"))
    conn.execute(text("ALTER TABLE test_tasks ADD COLUMN IF NOT EXISTS system_owned BOOLEAN NOT NULL DEFAULT false"))
    conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN IF NOT EXISTS catalog_run BOOLEAN NOT NULL DEFAULT false"))
    conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN IF NOT EXISTS enabled BOOLEAN NOT NULL DEFAULT true"))
    conn.execute(text("ALTER TABLE task_executions ADD COLUMN IF NOT EXISTS schedule_id INTEGER"))
    conn.execute(
        text(
            """
            DO $$
            DECLARE
              col_type text;
            BEGIN
              SELECT data_type INTO col_type
              FROM information_schema.columns
              WHERE table_schema = 'public'
                AND table_name = 'scheduled_tasks'
                AND column_name = 'enabled';
              IF col_type = 'boolean' THEN
                UPDATE scheduled_tasks s
                SET enabled = FALSE,
                    updated_at = NOW()
                WHERE s.enabled
                  AND s.online_engineering_id IS NOT NULL
                  AND s.offline_engineering_id IS NOT NULL
                  AND EXISTS (
                    SELECT 1
                    FROM scheduled_tasks o
                    WHERE o.enabled
                      AND o.online_engineering_id = s.online_engineering_id
                      AND o.offline_engineering_id = s.offline_engineering_id
                      AND o.id < s.id
                  );
              ELSIF col_type IN ('integer', 'smallint', 'bigint') THEN
                UPDATE scheduled_tasks s
                SET enabled = 0,
                    updated_at = NOW()
                WHERE s.enabled = 1
                  AND s.online_engineering_id IS NOT NULL
                  AND s.offline_engineering_id IS NOT NULL
                  AND EXISTS (
                    SELECT 1
                    FROM scheduled_tasks o
                    WHERE o.enabled = 1
                      AND o.online_engineering_id = s.online_engineering_id
                      AND o.offline_engineering_id = s.offline_engineering_id
                      AND o.id < s.id
                  );
              END IF;
            END $$;
            """
        )
    )
