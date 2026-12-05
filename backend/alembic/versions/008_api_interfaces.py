"""Add api_interfaces and api_test_cases tables."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision = "008_api_interfaces"
down_revision = "007_schedule_anchor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_interfaces",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("method", sa.String(length=16), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_api_interfaces_name", "api_interfaces", ["name"])
    op.create_index("ix_api_interfaces_method", "api_interfaces", ["method"])

    op.create_table(
        "api_test_cases",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "interface_id",
            sa.Integer(),
            sa.ForeignKey("api_interfaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_api_test_cases_interface_id", "api_test_cases", ["interface_id"])


def downgrade() -> None:
    op.drop_index("ix_api_test_cases_interface_id", table_name="api_test_cases")
    op.drop_table("api_test_cases")
    op.drop_index("ix_api_interfaces_method", table_name="api_interfaces")
    op.drop_index("ix_api_interfaces_name", table_name="api_interfaces")
    op.drop_table("api_interfaces")
