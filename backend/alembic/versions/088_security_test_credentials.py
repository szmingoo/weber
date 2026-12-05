"""Persist encrypted security-test credentials for rescan."""
from alembic import op
import sqlalchemy as sa

revision = "088_security_test_credentials"
down_revision = "087_code_scans"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("security_test_runs", sa.Column("credentials_cipher", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("security_test_runs", "credentials_cipher")
