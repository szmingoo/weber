"""Add schema column to api_interfaces for non-business case generation."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "012_api_interface_schema"
down_revision = "011_api_soft_delete"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "api_interfaces",
        sa.Column("schema", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("api_interfaces", "schema")
