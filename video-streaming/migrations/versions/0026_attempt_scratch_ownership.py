"""Persist durable identity for Attempt-owned scratch directories.

Revision ID: 0026_attempt_scratch_ownership
Revises: 0025_attempt_supervisor_scan
"""
from alembic import op
import sqlalchemy as sa


revision = "0026_attempt_scratch_ownership"
down_revision = "0025_attempt_supervisor_scan"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_attempt_scratch_ownership",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "attempt_id",
            sa.String(length=36),
            sa.ForeignKey("workflow_attempts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("root_path", sa.Text(), nullable=False),
        sa.Column("root_device", sa.BigInteger(), nullable=False),
        sa.Column("root_inode", sa.BigInteger(), nullable=False),
        sa.Column("child_name", sa.String(length=256), nullable=False),
        sa.Column("child_device", sa.BigInteger(), nullable=True),
        sa.Column("child_inode", sa.BigInteger(), nullable=True),
        sa.Column("worker_id", sa.String(length=255), nullable=False),
        sa.Column("boot_id", sa.String(length=64), nullable=False),
        sa.Column("lease_identity_sha256", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("cleanup_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error_code", sa.String(length=128), nullable=True),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cleanup_completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "attempt_id", "purpose", "child_name",
            name="uq_workflow_attempt_scratch_identity",
        ),
        sa.CheckConstraint(
            "length(purpose) BETWEEN 1 AND 32",
            name="ck_workflow_attempt_scratch_purpose",
        ),
        sa.CheckConstraint(
            "state IN ('ALLOCATING', 'ACTIVE', 'CLEANUP_PENDING', 'CLEANED', 'QUARANTINED')",
            name="ck_workflow_attempt_scratch_state",
        ),
        sa.CheckConstraint(
            "(state IN ('ALLOCATING', 'QUARANTINED') AND child_device IS NULL AND child_inode IS NULL) OR "
            "(state IN ('ACTIVE', 'CLEANUP_PENDING', 'CLEANED', 'QUARANTINED') AND child_device IS NOT NULL AND child_inode IS NOT NULL)",
            name="ck_workflow_attempt_scratch_child_identity",
        ),
        sa.CheckConstraint(
            "root_device > 0 AND root_inode > 0",
            name="ck_workflow_attempt_scratch_root_identity",
        ),
        sa.CheckConstraint(
            "length(lease_identity_sha256) = 64",
            name="ck_workflow_attempt_scratch_lease_hash",
        ),
    )
    op.create_index(
        "ix_workflow_attempt_scratch_worker_state",
        "workflow_attempt_scratch_ownership",
        ["worker_id", "state", "updated_at"],
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_attempt_scratch_ownership IN ACCESS EXCLUSIVE MODE"
    ))
    count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_attempt_scratch_ownership"
    )).scalar_one()
    if count:
        raise RuntimeError(
            "cannot downgrade while durable Attempt scratch ownership history exists"
        )
    op.drop_index(
        "ix_workflow_attempt_scratch_worker_state",
        table_name="workflow_attempt_scratch_ownership",
    )
    op.drop_table("workflow_attempt_scratch_ownership")
