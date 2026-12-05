"""Add platform_users for self-service account registration."""

import sqlalchemy as sa
from alembic import op

revision = "051_platform_users"
down_revision = "050_remove_unit_testing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_users",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("phone", sa.String(length=11), nullable=False),
        sa.Column("username", sa.String(length=32), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_platform_users_phone", "platform_users", ["phone"], unique=True)
    op.create_index("ix_platform_users_username", "platform_users", ["username"], unique=True)
    op.create_index(
        "uq_platform_users_username_lower",
        "platform_users",
        [sa.text("lower(username)")],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_platform_users_username_lower", table_name="platform_users")
    op.drop_index("ix_platform_users_username", table_name="platform_users")
    op.drop_index("ix_platform_users_phone", table_name="platform_users")
    op.drop_table("platform_users")
