"""Record approved backup destinations.

Revision ID: 20261207_backup_directories
Revises: 20261206_terminal_queue_status
"""
from alembic import op
import sqlalchemy as sa


revision = "20261207_backup_directories"
down_revision = "20261206_terminal_queue_status"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("backup_runs", sa.Column("directory", sa.Text(), nullable=True))
    op.add_column("backup_policies", sa.Column("directory", sa.Text(), nullable=True))
    op.add_column("backup_policies", sa.Column("directory_changed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    with op.batch_alter_table("backup_policies") as batch:
        batch.drop_column("directory_changed_at")
        batch.drop_column("directory")
    with op.batch_alter_table("backup_runs") as batch:
        batch.drop_column("directory")
