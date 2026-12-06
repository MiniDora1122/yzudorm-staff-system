"""Add administrator-managed Microsoft mail settings."""
from alembic import op
import sqlalchemy as sa

revision = "20261206_work_log_mail_setup"
down_revision = "20261206_work_log_oauth"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "work_log_mail_microsoft_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(36), nullable=False),
        sa.Column("redirect_uri", sa.String(512), nullable=False),
        sa.Column("encrypted_secret", sa.Text(), nullable=False),
    )


def downgrade():
    op.drop_table("work_log_mail_microsoft_settings")
