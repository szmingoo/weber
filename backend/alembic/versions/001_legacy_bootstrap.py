"""Legacy schema bootstrap previously run inside FastAPI lifespan."""

from alembic import op

from app.db.legacy_bootstrap import apply_legacy_schema

revision = "001_legacy"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_legacy_schema(op.get_bind())


def downgrade() -> None:
    pass
