"""add duty staff and work logs

Revision ID: 20261202_work_logs
Revises: e36c84a91f20
"""
from alembic import op
import sqlalchemy as sa

revision = "20261202_work_logs"
down_revision = "e36c84a91f20"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    if sqlite:
        op.execute(sa.text("PRAGMA foreign_keys=OFF"))
    try:
        if sqlite:
            # A previously interrupted batch migration can leave this scratch table behind.
            op.execute(sa.text("DROP TABLE IF EXISTS _alembic_tmp_staff_profiles"))
        with op.batch_alter_table("staff_profiles", recreate="always") as batch:
            batch.add_column(sa.Column("staff_type", sa.String(length=20), nullable=False, server_default="STUDENT"))
            batch.add_column(sa.Column("employee_number", sa.String(length=30), nullable=True))
            batch.alter_column("student_number", existing_type=sa.String(length=30), nullable=True)
            batch.create_index("ix_staff_profiles_staff_type", ["staff_type"])
            batch.create_unique_constraint("uq_staff_profiles_employee_number", ["employee_number"])
    finally:
        if sqlite:
            op.execute(sa.text("PRAGMA foreign_keys=ON"))

    op.create_table(
        "work_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("author_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("work_date", sa.Date(), nullable=False),
        sa.Column("location", sa.String(length=120)),
        sa.Column("duty_shift", sa.String(length=20)),
        sa.Column("log_type", sa.String(length=30), nullable=False),
        sa.Column("shift_id", sa.Integer(), sa.ForeignKey("shifts.id")),
        sa.Column("attendance_event_id", sa.Integer(), sa.ForeignKey("attendance_events.id")),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("concise_content", sa.String(length=30)),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="DRAFT"),
        sa.Column("needs_follow_up", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("follow_up_due_at", sa.DateTime(timezone=True)),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("review_note", sa.String(length=1000)),
        sa.Column("deleted_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("delete_reason", sa.String(length=500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_work_logs_author_date", "work_logs", ["author_user_id", "work_date"])
    op.create_index("ix_work_logs_status_date", "work_logs", ["status", "work_date"])
    op.create_index("ix_work_logs_shift_id", "work_logs", ["shift_id"])
    op.create_index("ix_work_logs_attendance_event_id", "work_logs", ["attendance_event_id"])

    op.create_table(
        "work_log_comments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("work_log_id", sa.Integer(), sa.ForeignKey("work_logs.id"), nullable=False),
        sa.Column("author_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("body", sa.String(length=2000), nullable=False),
        sa.Column("internal", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_work_log_comments_work_log_id", "work_log_comments", ["work_log_id"])

    op.create_table(
        "work_log_revisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("work_log_id", sa.Integer(), sa.ForeignKey("work_logs.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("concise_content", sa.String(length=30)),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("changed_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reason", sa.String(length=500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_work_log_revisions_work_log_id", "work_log_revisions", ["work_log_id"])


def downgrade():
    op.drop_table("work_log_revisions")
    op.drop_table("work_log_comments")
    op.drop_table("work_logs")
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    if sqlite:
        op.execute(sa.text("PRAGMA foreign_keys=OFF"))
    try:
        with op.batch_alter_table("staff_profiles", recreate="always") as batch:
            batch.drop_constraint("uq_staff_profiles_employee_number", type_="unique")
            batch.drop_index("ix_staff_profiles_staff_type")
            batch.drop_column("employee_number")
            batch.drop_column("staff_type")
            batch.alter_column("student_number", existing_type=sa.String(length=30), nullable=False)
    finally:
        if sqlite:
            op.execute(sa.text("PRAGMA foreign_keys=ON"))
