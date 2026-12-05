"""Allow one live frame-upload task per CAD/CATIA type."""
from alembic import op
import sqlalchemy as sa

revision = "073_frame_task_type_unique"
down_revision = "072_business_common_cases"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("uq_frame_task_type_live", "frame_upload_tasks", ["task_type"], unique=True,
                    postgresql_where=sa.text('"delete" = false'))


def downgrade():
    op.drop_index("uq_frame_task_type_live", table_name="frame_upload_tasks")
