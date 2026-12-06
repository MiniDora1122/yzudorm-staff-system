"""add duty shift to work logs

Revision ID: 20261203_add_work_log_duty_shift
Revises: 20261202_work_logs
"""
from alembic import op
import sqlalchemy as sa


revision = "20261203_add_work_log_duty_shift"
down_revision = "20261202_work_logs"
branch_labels = None
depends_on = None


def upgrade():
    # The unreleased work-log migration already contains this column in fresh checkouts;
    # older installations need the repair without attempting a duplicate ALTER.
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("work_logs")}
    if "duty_shift" not in columns:
        op.add_column("work_logs", sa.Column("duty_shift", sa.String(length=20), nullable=True))


def downgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("work_logs")}
    if "duty_shift" in columns:
        op.drop_column("work_logs", "duty_shift")
