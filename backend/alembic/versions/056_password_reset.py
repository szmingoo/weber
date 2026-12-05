"""Invalidate account sessions after password resets."""
from alembic import op
import sqlalchemy as sa

revision = "056_password_reset"
down_revision = "055_integration_testing"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("platform_users", sa.Column("auth_version", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    op.drop_column("platform_users", "auth_version")
