"""Persist private source locators for legacy task re-fetch.

Revision ID: 0034_legacy_task_source_refs
Revises: 0033_legacy_task_consumers
"""
from alembic import op
import sqlalchemy as sa


revision = "0034_legacy_task_source_refs"
down_revision = "0033_legacy_task_consumers"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_legacy_task_executions",
        sa.Column("source_bucket", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "workflow_legacy_task_executions",
        sa.Column("source_object_key", sa.String(length=1024), nullable=True),
    )
    op.add_column(
        "workflow_legacy_task_executions",
        sa.Column("source_file_name", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "workflow_legacy_task_executions",
        sa.Column("source_input_type", sa.String(length=32), nullable=True),
    )
    op.create_check_constraint(
        "ck_workflow_legacy_task_source_reference",
        "workflow_legacy_task_executions",
        "(source_bucket IS NULL AND source_object_key IS NULL "
        "AND source_file_name IS NULL AND source_input_type IS NULL) OR "
        "(source_bucket IS NOT NULL AND length(source_bucket) > 0 "
        "AND source_object_key IS NOT NULL AND length(source_object_key) > 0 "
        "AND source_file_name IS NOT NULL AND length(source_file_name) > 0 "
        "AND source_input_type IS NOT NULL "
        "AND source_input_type IN ('video', 'watermark'))",
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_legacy_task_executions IN ACCESS EXCLUSIVE MODE"
    ))
    source_rows = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_legacy_task_executions "
        "WHERE source_bucket IS NOT NULL OR source_object_key IS NOT NULL "
        "OR source_file_name IS NOT NULL OR source_input_type IS NOT NULL"
    )).scalar_one()
    if source_rows:
        raise RuntimeError(
            "cannot downgrade while legacy task source references exist"
        )

    op.drop_constraint(
        "ck_workflow_legacy_task_source_reference",
        "workflow_legacy_task_executions",
        type_="check",
    )
    op.drop_column("workflow_legacy_task_executions", "source_input_type")
    op.drop_column("workflow_legacy_task_executions", "source_file_name")
    op.drop_column("workflow_legacy_task_executions", "source_object_key")
    op.drop_column("workflow_legacy_task_executions", "source_bucket")
