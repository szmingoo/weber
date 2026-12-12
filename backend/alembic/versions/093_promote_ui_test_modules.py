"""Preserve effective role permissions when UI test modules become top-level."""
from alembic import op

revision = "093_promote_ui_test_modules"
down_revision = "092_exploratory_tests"


def upgrade():
    op.execute("""
        UPDATE platform_role_module_visibility
        SET modules = CASE
            WHEN modules ?| ARRAY['/business-tests/automation', '/business-tests/weak-network', '/design-comparison']
            THEN modules - '/business-tests'
            ELSE modules || '["/business-tests/requirements", "/business-tests/generation", "/business-tests/review",
                              "/business-tests/automation", "/business-tests/weak-network", "/design-comparison"]'::jsonb
        END
        WHERE modules ? '/business-tests'
          AND NOT (modules ?| ARRAY['/business-tests/requirements', '/business-tests/generation', '/business-tests/review'])
    """)


def downgrade():
    # Expanded module keys also preserve the user's effective grants on the old menu.
    pass
