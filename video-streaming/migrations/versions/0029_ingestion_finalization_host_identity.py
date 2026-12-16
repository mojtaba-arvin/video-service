"""Persist host identity for incremental-ingestion finalization leases.

Revision ID: 0029_ingestion_finalization_host_identity
Revises: 0028_ingestion_finalize_lease
"""
from alembic import op
import sqlalchemy as sa


revision = "0029_ingestion_finalization_host_identity"
down_revision = "0028_ingestion_finalize_lease"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_ingestions",
        sa.Column("finalization_worker_id", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "workflow_ingestions",
        sa.Column("finalization_boot_id", sa.String(length=64), nullable=True),
    )
    op.create_check_constraint(
        "ck_workflow_ingestion_finalization_host_identity",
        "workflow_ingestions",
        "(finalization_worker_id IS NULL AND finalization_boot_id IS NULL) OR "
        "(finalization_worker_id IS NOT NULL AND length(finalization_worker_id) > 0 "
        "AND finalization_boot_id IS NOT NULL AND length(finalization_boot_id) > 0)",
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_ingestions IN ACCESS EXCLUSIVE MODE"
    ))
    active = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_ingestions "
        "WHERE state = 'FINALIZING' AND finalization_worker_id IS NOT NULL"
    )).scalar_one()
    if active:
        raise RuntimeError(
            "cannot downgrade while host-owned ingestion finalization leases are active"
        )
    op.drop_constraint(
        "ck_workflow_ingestion_finalization_host_identity",
        "workflow_ingestions",
        type_="check",
    )
    op.drop_column("workflow_ingestions", "finalization_boot_id")
    op.drop_column("workflow_ingestions", "finalization_worker_id")
