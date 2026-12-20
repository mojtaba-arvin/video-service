"""Persist reconciliation callback results so finalization can be retried.

Revision ID: 0037_upload_admission_reconciliation_results
Revises: 0036_upload_admission_queue
Create Date: 2026-12-20
"""
from alembic import op
import sqlalchemy as sa


revision = "0037_upload_admission_reconciliation_results"
down_revision = "0036_upload_admission_queue"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_upload_admission_requests",
        sa.Column("reconciliation_result", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "workflow_upload_admission_requests",
        sa.Column("reconciliation_result_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_workflow_upload_admission_reconciliation_result",
        "workflow_upload_admission_requests",
        "reconciliation_result IS NULL OR "
        "reconciliation_result IN ('COMMITTED', 'CLEANED')",
    )
    op.create_check_constraint(
        "ck_workflow_upload_admission_reconciliation_result_timestamp",
        "workflow_upload_admission_requests",
        "(reconciliation_result IS NULL AND reconciliation_result_at IS NULL) "
        "OR (reconciliation_result IS NOT NULL AND reconciliation_result_at IS NOT NULL)",
    )


def downgrade():
    op.drop_constraint(
        "ck_workflow_upload_admission_reconciliation_result_timestamp",
        "workflow_upload_admission_requests",
        type_="check",
    )
    op.drop_constraint(
        "ck_workflow_upload_admission_reconciliation_result",
        "workflow_upload_admission_requests",
        type_="check",
    )
    op.drop_column(
        "workflow_upload_admission_requests",
        "reconciliation_result_at",
    )
    op.drop_column(
        "workflow_upload_admission_requests",
        "reconciliation_result",
    )
