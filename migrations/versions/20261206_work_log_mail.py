"""Add work-log mail options, schedule and delivery records."""
from alembic import op
import sqlalchemy as sa

revision = "20261206_work_log_mail"
down_revision = "20261206_attendance_workflow"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "work_log_mail_options",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.UniqueConstraint("kind", "name", name="uq_work_log_mail_option_name"),
    )
    op.create_table(
        "work_log_mail_schedule",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("needs_approval", sa.Boolean(), nullable=False),
        sa.Column("send_time", sa.Time(), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
    )
    op.create_table(
        "work_log_mail_batches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("work_date", sa.Date(), nullable=False),
        sa.Column("scheduled_date", sa.Date(), unique=True),
        sa.Column("delivery_key", sa.String(64), unique=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("approved_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True)),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("result", sa.String(255)),
    )
    op.create_index("ix_work_log_mail_batches_work_date", "work_log_mail_batches", ["work_date"])
    op.create_index("ix_work_log_mail_batches_status", "work_log_mail_batches", ["status"])


def downgrade():
    op.drop_table("work_log_mail_batches")
    op.drop_table("work_log_mail_schedule")
    op.drop_table("work_log_mail_options")
