"""Drop business automation cases and common-case scripts."""
from alembic import op

revision = "074_drop_business_automation"
down_revision = "073_frame_task_type_unique"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_index("uq_automation_case_active", table_name="automation_runs")
    op.drop_index("ix_automation_runs_case_id", table_name="automation_runs")
    op.drop_table("automation_runs")
    op.drop_index("ix_automation_cases_task_id", table_name="automation_cases")
    op.drop_table("automation_cases")
    op.drop_index("ix_automation_tasks_owner_key", table_name="automation_tasks")
    op.drop_table("automation_tasks")
    op.drop_index("uq_business_common_case_owner_name", table_name="business_common_cases")
    op.drop_index("ix_business_common_cases_owner_key", table_name="business_common_cases")
    op.drop_table("business_common_cases")


def downgrade():
    raise NotImplementedError("业务自动化测试和通用用例已删除，不能从这条迁移恢复")
