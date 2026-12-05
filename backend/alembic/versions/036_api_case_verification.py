"""Remember the latest assertion result on each API test case."""

from alembic import op
import sqlalchemy as sa

revision = "036_api_case_verification"
down_revision = "024_drop_ai_report"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "api_test_cases",
        sa.Column("verification_status", sa.String(length=16), nullable=True),
    )
    # 已经跑过的用例，用最近一次运行明细回填，列表不用再跑一遍才有状态。
    op.execute(
        """
        UPDATE api_test_cases AS c
        SET verification_status = latest.status
        FROM (
            SELECT DISTINCT ON ((item->>'case_id')::int)
                (item->>'case_id')::int AS case_id,
                CASE
                    WHEN COALESCE((item->>'passed')::boolean, false) THEN 'passed'
                    ELSE 'failed'
                END AS status
            FROM api_case_runs AS r
            CROSS JOIN LATERAL jsonb_array_elements(
                CASE
                    WHEN jsonb_typeof(r.detail) = 'array' THEN r.detail
                    ELSE '[]'::jsonb
                END
            ) AS item
            WHERE item ? 'case_id'
              AND (item->>'case_id') ~ '^[0-9]+$'
            ORDER BY (item->>'case_id')::int, r.ran_at DESC, r.id DESC
        ) AS latest
        WHERE c.id = latest.case_id
        """
    )


def downgrade() -> None:
    op.drop_column("api_test_cases", "verification_status")
