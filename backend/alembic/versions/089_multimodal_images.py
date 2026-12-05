"""Store document images for multimodal requirement/case AI calls."""
from alembic import op
import sqlalchemy as sa

revision = "089_multimodal_images"
down_revision = "088_security_test_credentials"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("requirement_reviews", sa.Column("images", sa.JSON(), nullable=False, server_default="[]"))
    op.add_column("functional_test_jobs", sa.Column("images", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    op.drop_column("functional_test_jobs", "images")
    op.drop_column("requirement_reviews", "images")
