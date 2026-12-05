"""Store branch security and performance scans separately from code reviews."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "087_code_scans"
down_revision = "086_code_review_branch"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "code_scans",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("repository_url", sa.String(1024), nullable=False),
        sa.Column("branch", sa.String(255), nullable=False),
        sa.Column("head_sha", sa.String(40), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime()),
        sa.Column("finished_at", sa.DateTime()),
    )
    op.create_index("ix_code_scans_owner_key", "code_scans", ["owner_key"])
    op.create_index("uq_code_scans_active_target", "code_scans", ["owner_key", "kind", "repository_url", "branch"],
                    unique=True, postgresql_where=sa.text("status IN ('queued','pulling','scanning','cleaning')"))


def downgrade():
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/code-scans' "
               "- '/code-scans/security' - '/code-scans/performance'")
    op.drop_table("code_scans")
