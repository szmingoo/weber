"""Drop task_executions.ai_report (AI summary removed).

执行记录不再生成/存放 AI 总结，报告可用性改由 phase 判定。
删列前先把「仅靠 ai_report 判完成」的旧数据回填为终态 phase，
否则这些记录在删列后会永久停留在未完成状态、报告打不开。
"""

from alembic import op
import sqlalchemy as sa

revision = "024_drop_ai_report"
down_revision = "017_catalog_run_notified_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 用 IF EXISTS 兜底：全新库由 001_legacy 建列，此处必存在；
    # 若将来清理掉 legacy 建列逻辑，本迁移也不至于报错。
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'task_executions'
              AND column_name = 'ai_report'
          ) THEN
            UPDATE task_executions
            SET phase = 'done'
            WHERE ai_report IS NOT NULL
              AND btrim(ai_report) <> ''
              AND phase IS DISTINCT FROM 'done'
              AND phase IS DISTINCT FROM 'failed';
            ALTER TABLE task_executions DROP COLUMN ai_report;
          END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.add_column("task_executions", sa.Column("ai_report", sa.Text(), nullable=True))
