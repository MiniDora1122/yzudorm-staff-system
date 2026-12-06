"""Store the last reported attendance queue counts."""
from alembic import op
import sqlalchemy as sa

revision = "20261206_terminal_queue_status"
down_revision = "20261206_work_log_mail_setup"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("attendance_devices", sa.Column("queue_status", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("attendance_devices") as batch:
        batch.drop_column("queue_status")
