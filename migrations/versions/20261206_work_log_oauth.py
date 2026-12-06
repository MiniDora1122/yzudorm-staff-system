"""Store encrypted delegated Microsoft mail authorizations."""
from alembic import op
import sqlalchemy as sa

revision = "20261206_work_log_oauth"
down_revision = "20261206_work_log_mail"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "work_log_mail_authorizations",
        sa.Column("sender_id", sa.Integer(), sa.ForeignKey("work_log_mail_options.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("encrypted_token", sa.Text(), nullable=False),
    )


def downgrade():
    op.drop_table("work_log_mail_authorizations")
