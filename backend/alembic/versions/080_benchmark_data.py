"""Uploaded benchmark data and its submenu."""
from alembic import op
import sqlalchemy as sa

revision = "080_benchmark_data"
down_revision = "079_security_testing"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("benchmark_data",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_key", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("file_key", sa.String(32), nullable=False, unique=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer()), sa.Column("height", sa.Integer()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_benchmark_data_owner_key", "benchmark_data", ["owner_key"])
    op.create_index("uq_benchmark_data_owner_name", "benchmark_data", ["owner_key", sa.text("lower(name)")], unique=True)
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/benchmark/data"]'::jsonb
        WHERE modules @> '["/benchmark"]'::jsonb AND NOT modules @> '["/benchmark/data"]'::jsonb""")


def downgrade():
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/benchmark/data'")
    op.drop_table("benchmark_data")
