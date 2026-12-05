"""Track new recordings separately from saved automation tasks."""
from alembic import op
import sqlalchemy as sa

revision = "082_automation_recording_drafts"
down_revision = "081_benchmark_comparisons"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("business_automation_cases", sa.Column("is_draft", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("business_automation_cases", "is_draft")
