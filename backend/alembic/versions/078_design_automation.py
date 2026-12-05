"""Automation checkpoints and DOM evidence for UI comparison."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "078_design_automation"
down_revision = "077_design_comparison"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("design_comparisons", sa.Column("automation", postgresql.JSONB(), nullable=False, server_default="{}"))
    op.add_column("design_comparisons", sa.Column("pages", postgresql.JSONB(), nullable=False, server_default="[]"))


def downgrade():
    op.drop_column("design_comparisons", "pages")
    op.drop_column("design_comparisons", "automation")
