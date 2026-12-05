"""Remember removed frame files so existing tasks can report missing data."""
from alembic import op
import sqlalchemy as sa

revision = "064_frame_data_management"
down_revision = "063_frame_upload"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("frame_upload_files", sa.Column("deleted", sa.Boolean(), nullable=False, server_default="false"))
    op.create_index("ix_frame_upload_files_deleted", "frame_upload_files", ["deleted"])


def downgrade():
    op.drop_index("ix_frame_upload_files_deleted", "frame_upload_files")
    op.drop_column("frame_upload_files", "deleted")
