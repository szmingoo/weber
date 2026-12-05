"""Allow multiple AI jobs per account; execution capacity belongs to the worker."""
from alembic import op
import sqlalchemy as sa

revision = "068_business_parallel_jobs"
down_revision = "067_module_children_visibility"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_index("uq_requirement_review_active_owner", table_name="requirement_reviews")
    op.drop_index("uq_functional_test_active_owner", table_name="functional_test_jobs")


def downgrade():
    op.create_index("uq_requirement_review_active_owner", "requirement_reviews", ["owner_key"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.create_index("uq_functional_test_active_owner", "functional_test_jobs", ["owner_key"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))
