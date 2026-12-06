"""make work log title optional for the content-first workflow

Revision ID: 20261205_work_log_workflow
Revises: 20261204_login_lock_fields
"""
from alembic import op
import sqlalchemy as sa


revision = "20261205_work_log_workflow"
down_revision = "20261204_login_lock_fields"
branch_labels = None
depends_on = None


def upgrade():
    # Titles are no longer part of the UI, but keep the legacy non-null column
    # so SQLite installations with child foreign keys can upgrade safely.
    pass


def downgrade():
    pass
