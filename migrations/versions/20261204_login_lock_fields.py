"""add persistent login lock fields

Revision ID: 20261204_login_lock_fields
Revises: 20261203_add_work_log_duty_shift
"""
from alembic import op
import sqlalchemy as sa


revision = "20261204_login_lock_fields"
down_revision = "20261203_add_work_log_duty_shift"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("users")}
    if "failed_login_count" not in columns:
        op.add_column("users", sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default="0"))
    if "login_locked_until" not in columns:
        op.add_column("users", sa.Column("login_locked_until", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("users")}
    if "login_locked_until" in columns:
        op.drop_column("users", "login_locked_until")
    if "failed_login_count" in columns:
        op.drop_column("users", "failed_login_count")
