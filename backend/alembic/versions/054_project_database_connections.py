"""Project database connections and sidebar entry."""
from alembic import op
import sqlalchemy as sa

revision = "054_project_db_connections"
down_revision = "053_platform_app_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_database_connections",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("database_type", sa.String(32), nullable=False),
        sa.Column("profiles_encrypted", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("uq_project_database_connections_name", "project_database_connections", [sa.text("lower(name)")], unique=True)
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/project-config"]'::jsonb
        WHERE role = 'user' AND NOT modules @> '["/project-config"]'::jsonb""")


def downgrade() -> None:
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/project-config'")
    op.drop_table("project_database_connections")
