"""Store the network preset on automation runs."""
from alembic import op
import sqlalchemy as sa

revision = "091_weak_network"
down_revision = "090_drop_data_comparison_tables"


def upgrade():
    op.add_column("business_automation_runs", sa.Column("network_profile", sa.String(32), nullable=True))


def downgrade():
    op.drop_column("business_automation_runs", "network_profile")
