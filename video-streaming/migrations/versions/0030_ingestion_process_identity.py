"""Persist process-scope identity for ingestion finalization and scratch ownership.

Revision ID: 0030_ingestion_process_identity
Revises: 0029_ingestion_host_identity
"""
from alembic import op
import sqlalchemy as sa


revision = "0030_ingestion_process_identity"
down_revision = "0029_ingestion_host_identity"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_ingestions",
        sa.Column("finalization_process_pid", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "workflow_ingestions",
        sa.Column("finalization_process_start_ticks", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "workflow_ingestions",
        sa.Column("finalization_pid_namespace_inode", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("process_pid", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("process_start_ticks", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("pid_namespace_inode", sa.BigInteger(), nullable=True),
    )
    op.create_check_constraint(
        "ck_workflow_ingestion_finalization_process_identity",
        "workflow_ingestions",
        "(finalization_process_pid IS NULL AND "
        "finalization_process_start_ticks IS NULL AND "
        "finalization_pid_namespace_inode IS NULL) OR "
        "(finalization_process_pid > 0 AND "
        "finalization_process_start_ticks > 0 AND "
        "finalization_pid_namespace_inode > 0 AND "
        "finalization_worker_id IS NOT NULL AND "
        "finalization_boot_id IS NOT NULL AND "
        "finalization_token_sha256 IS NOT NULL AND "
        "finalization_lease_expires_at IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_process_identity",
        "workflow_scratch_ownership",
        "(process_pid IS NULL AND process_start_ticks IS NULL "
        "AND pid_namespace_inode IS NULL) OR "
        "(process_pid > 0 AND process_start_ticks > 0 "
        "AND pid_namespace_inode > 0)",
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_ingestions, workflow_scratch_ownership "
        "IN ACCESS EXCLUSIVE MODE"
    ))
    active_finalizers = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_ingestions "
        "WHERE state = 'FINALIZING' AND finalization_process_pid IS NOT NULL"
    )).scalar_one()
    active_scratch = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_scratch_ownership "
        "WHERE owner_kind = 'INGESTION' "
        "AND state IN ('ALLOCATING', 'ACTIVE', 'CLEANUP_PENDING') "
        "AND process_pid IS NOT NULL"
    )).scalar_one()
    if active_finalizers or active_scratch:
        raise RuntimeError(
            "cannot downgrade while process-owned ingestion finalization or scratch is active"
        )
    op.drop_constraint(
        "ck_workflow_scratch_process_identity",
        "workflow_scratch_ownership",
        type_="check",
    )
    op.drop_constraint(
        "ck_workflow_ingestion_finalization_process_identity",
        "workflow_ingestions",
        type_="check",
    )
    op.drop_column("workflow_scratch_ownership", "pid_namespace_inode")
    op.drop_column("workflow_scratch_ownership", "process_start_ticks")
    op.drop_column("workflow_scratch_ownership", "process_pid")
    op.drop_column("workflow_ingestions", "finalization_pid_namespace_inode")
    op.drop_column("workflow_ingestions", "finalization_process_start_ticks")
    op.drop_column("workflow_ingestions", "finalization_process_pid")
