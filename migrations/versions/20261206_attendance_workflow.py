"""Link attendance steps, work logs and manual corrections."""
from contextlib import contextmanager

from alembic import op
import sqlalchemy as sa

revision = "20261206_attendance_workflow"
down_revision = "20261206_work_log_summary_text"
branch_labels = None
depends_on = None


@contextmanager
def _batch_with_references():
    if op.get_bind().dialect.name == "sqlite":
        with op.get_context().autocommit_block():
            op.execute("PRAGMA foreign_keys=OFF")
            try:
                yield
            finally:
                op.execute("PRAGMA foreign_keys=ON")
    else:
        yield


def _alter(*, upgrade):
    with _batch_with_references(), op.batch_alter_table("attendance_events") as batch:
        batch.alter_column("device_id", existing_type=sa.Integer(), nullable=upgrade)
        batch.alter_column("device_sequence", existing_type=sa.Integer(), nullable=upgrade)
        if upgrade:
            batch.add_column(sa.Column("punch_step", sa.String(9)))
            batch.add_column(sa.Column("resume_event_uuid", sa.String(36)))
            batch.add_column(sa.Column("corrected_at", sa.DateTime(timezone=True)))
        else:
            batch.drop_column("corrected_at")
            batch.drop_column("resume_event_uuid")
            batch.drop_column("punch_step")


def upgrade():
    _alter(upgrade=True)
    op.add_column("shift_types", sa.Column("is_one_off", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("attendance_reconciliations", sa.Column("needs_review", sa.Boolean(), nullable=False, server_default=sa.false()))
    if op.get_bind().dialect.name == "sqlite":
        op.execute("ALTER TABLE work_logs ADD COLUMN clock_in_event_id INTEGER REFERENCES attendance_events(id)")
    else:
        op.add_column("work_logs", sa.Column("clock_in_event_id", sa.Integer(),
                                            sa.ForeignKey("attendance_events.id", name="fk_work_logs_clock_in")))
    op.create_index("uq_work_logs_clock_in", "work_logs", ["clock_in_event_id"], unique=True)


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM attendance_events WHERE device_id IS NULL LIMIT 1")).first():
        raise RuntimeError("Manual attendance records require the attendance workflow schema.")
    if op.get_bind().execute(sa.text("SELECT 1 FROM attendance_events WHERE punch_step IS NOT NULL OR corrected_at IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Attendance workflow progress and corrections require this schema.")
    if op.get_bind().execute(sa.text("SELECT 1 FROM shift_types WHERE is_one_off LIMIT 1")).first():
        raise RuntimeError("One-off shifts require the attendance workflow schema.")
    if op.get_bind().dialect.name == "sqlite":
        convention = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}
        foreign_key = next(key for key in sa.inspect(op.get_bind()).get_foreign_keys("work_logs")
                           if key["constrained_columns"] == ["clock_in_event_id"])
        with _batch_with_references(), op.batch_alter_table("work_logs", naming_convention=convention) as batch:
            batch.drop_index("uq_work_logs_clock_in")
            batch.drop_constraint(foreign_key["name"] or "fk_work_logs_clock_in_event_id_attendance_events", type_="foreignkey")
            batch.drop_column("clock_in_event_id")
    else:
        op.drop_index("uq_work_logs_clock_in", table_name="work_logs")
        op.drop_constraint("fk_work_logs_clock_in", "work_logs", type_="foreignkey")
        op.drop_column("work_logs", "clock_in_event_id")
    op.drop_column("attendance_reconciliations", "needs_review")
    op.drop_column("shift_types", "is_one_off")
    _alter(upgrade=False)
