"""Group requirement reviews under business testing without losing role access."""
from alembic import op

revision = "066_business_test_navigation"
down_revision = "065_functional_testing"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/business-tests"]'::jsonb
        WHERE modules @> '["/requirement-reviews"]'::jsonb AND NOT modules @> '["/business-tests"]'::jsonb""")
    op.execute("UPDATE platform_role_module_visibility SET modules = modules - '/requirement-reviews'")


def downgrade():
    op.execute("""UPDATE platform_role_module_visibility SET modules = modules || '["/requirement-reviews"]'::jsonb
        WHERE modules @> '["/business-tests"]'::jsonb AND NOT modules @> '["/requirement-reviews"]'::jsonb""")
