"""Store backup directories added by administrators."""
from alembic import op
import sqlalchemy as sa

revision = "20261208_admin_backup_dirs"
down_revision = "20261207_backup_directories"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("backup_policies", sa.Column("added_directories", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("backup_policies") as batch:
        batch.drop_column("added_directories")
