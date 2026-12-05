"""Invalidate prepared JSON after switching away and back to an environment."""
from alembic import op
import sqlalchemy as sa

revision = "060_environment_revision"
down_revision = "059_client_environment"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("client_reparse_runs", sa.Column("environment_revision", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    op.drop_column("client_reparse_runs", "environment_revision")
