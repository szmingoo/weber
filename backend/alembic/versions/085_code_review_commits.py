"""Allow a review to target a single commit without a merge request."""
from alembic import op
import sqlalchemy as sa

revision = "085_code_review_commits"
down_revision = "084_code_review_stop"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("code_reviews", "mr_iid", existing_type=sa.Integer(), nullable=True)


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM code_reviews WHERE mr_iid IS NULL)")):
        raise RuntimeError("数据库中存在单提交审查记录，无法降级到仅支持 MR 的版本")
    op.alter_column("code_reviews", "mr_iid", existing_type=sa.Integer(), nullable=False)
