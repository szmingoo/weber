"""Keep stopping reviews active until their execution resources are removed."""

from alembic import op
from sqlalchemy import text

revision = "084_code_review_stop"
down_revision = "083_code_reviews"
branch_labels = None
depends_on = None


def replace_active_index(states: str) -> None:
    op.drop_index("uq_code_reviews_active_owner", table_name="code_reviews")
    op.create_index(
        "uq_code_reviews_active_owner", "code_reviews", ["owner_key"], unique=True,
        postgresql_where=text(f"status IN ({states})"),
    )


def upgrade() -> None:
    replace_active_index("'queued', 'pulling', 'reviewing', 'stopping'")


def downgrade() -> None:
    op.execute("UPDATE code_reviews SET status = 'reviewing' WHERE status = 'stopping'")
    op.execute("UPDATE code_reviews SET status = 'failed' WHERE status = 'stopped'")
    replace_active_index("'queued', 'pulling', 'reviewing'")
