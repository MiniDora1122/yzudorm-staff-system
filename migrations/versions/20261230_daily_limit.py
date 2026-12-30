"""Add the configurable daily scheduling limit."""
from alembic import op
import sqlalchemy as sa

revision = "20261230_daily_limit"
down_revision = "20261208_admin_backup_dirs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("scheduling_policies", sa.Column(
        "daily_limit_enabled", sa.Boolean(), nullable=False, server_default=sa.true()
    ))
    op.add_column("scheduling_policies", sa.Column(
        "daily_hour_limit", sa.Numeric(4, 2), nullable=False, server_default="8"
    ))


def downgrade():
    with op.batch_alter_table("scheduling_policies") as batch:
        batch.drop_column("daily_hour_limit")
        batch.drop_column("daily_limit_enabled")
