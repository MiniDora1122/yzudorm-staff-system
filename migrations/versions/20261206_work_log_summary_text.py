"""allow work-log summaries to contain all relevant key points

Revision ID: 20261206_work_log_summary_text
Revises: 20261205_work_log_workflow
"""
from alembic import op
import sqlalchemy as sa


revision = "20261206_work_log_summary_text"
down_revision = "20261205_work_log_workflow"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # SQLite does not enforce VARCHAR length.  A previous interrupted
        # batch migration may leave an empty temporary table behind; remove
        # SQLite does not enforce VARCHAR length. Remove only non-canonical
        # leftovers from an interrupted batch migration.
        inspector = sa.inspect(bind)
        for table_name in ("_alembic_tmp_work_logs", "_alembic_tmp_work_log_revisions"):
            if inspector.has_table(table_name):
                op.drop_table(table_name)
        return
    with op.batch_alter_table("work_logs") as batch_op:
        batch_op.alter_column("concise_content", existing_type=sa.String(length=30), type_=sa.Text())
    with op.batch_alter_table("work_log_revisions") as batch_op:
        batch_op.alter_column("concise_content", existing_type=sa.String(length=30), type_=sa.Text())


def downgrade():
    if op.get_bind().dialect.name == "sqlite":
        return
    with op.batch_alter_table("work_log_revisions") as batch_op:
        batch_op.alter_column("concise_content", existing_type=sa.Text(), type_=sa.String(length=30))
    with op.batch_alter_table("work_logs") as batch_op:
        batch_op.alter_column("concise_content", existing_type=sa.Text(), type_=sa.String(length=30))
