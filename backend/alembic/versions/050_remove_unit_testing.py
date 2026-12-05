"""Remove only the retired unit-testing tables and schedule references."""

from alembic import op

revision = "050_remove_unit_testing"
down_revision = "036_api_case_verification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Keep interfaces, API cases, performance reports and comparison history.
    op.execute("DELETE FROM scheduled_tasks WHERE target = 'unit_test'")
    op.execute("ALTER TABLE scheduled_tasks DROP COLUMN IF EXISTS unit_test_repo_id")
    op.execute(
        "DROP TABLE IF EXISTS unit_test_dep_caches, unit_test_repairs, "
        "unit_test_executions, unit_test_files, unit_test_generations, "
        "unit_test_repo_dependencies, unit_test_must_list, unit_test_repos"
    )


def downgrade() -> None:
    raise RuntimeError("Removed unit-testing data cannot be restored by a downgrade")
