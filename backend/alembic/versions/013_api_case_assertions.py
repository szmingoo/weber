"""Add assertions column to api_test_cases for expected-result checks."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "013_api_case_assertions"
down_revision = "012_api_interface_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "api_test_cases",
        sa.Column(
            "assertions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("api_test_cases", "assertions")
