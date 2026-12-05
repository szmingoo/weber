"""Store reusable natural-language business cases."""
from alembic import op
import sqlalchemy as sa

revision = "072_business_common_cases"
down_revision = "071_automation_testing"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("business_common_cases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("script_name", sa.String(128), nullable=False),
        sa.Column("steps", sa.Text(), nullable=False),
        sa.Column("expected", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False))
    op.create_index("ix_business_common_cases_owner_key", "business_common_cases", ["owner_key"])
    op.create_index("uq_business_common_case_owner_name", "business_common_cases", ["owner_key", sa.text("lower(script_name)")], unique=True)


def downgrade():
    op.drop_table("business_common_cases")
