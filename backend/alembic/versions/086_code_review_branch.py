"""Store the branch entered for a single-commit review."""
from alembic import op
import sqlalchemy as sa

revision = "086_code_review_branch"
down_revision = "085_code_review_commits"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("code_reviews", sa.Column("branch", sa.String(255), nullable=True))


def downgrade():
    op.drop_column("code_reviews", "branch")
