"""Preserve existing visible children when enabling granular menu settings."""
from alembic import op

revision = "067_module_children_visibility"
down_revision = "066_business_test_navigation"
branch_labels = None
depends_on = None

CHILDREN = {
    "/tasks": ["/tasks/client-upload", "/tasks/frame-upload"],
    "/business-tests": ["/business-tests/requirements", "/business-tests/generation", "/business-tests/review"],
    "/project-config": ["/project-config/database-connections", "/project-config/comparison-environments", "/project-config/frame-data"],
}


def upgrade():
    for parent, children in CHILDREN.items():
        for child in children:
            op.execute(f"""UPDATE platform_role_module_visibility SET modules = modules || '["{child}"]'::jsonb
                WHERE modules @> '["{parent}"]'::jsonb AND NOT modules @> '["{child}"]'::jsonb""")


def downgrade():
    for children in CHILDREN.values():
        for child in children:
            op.execute(f"UPDATE platform_role_module_visibility SET modules = modules - '{child}'")
