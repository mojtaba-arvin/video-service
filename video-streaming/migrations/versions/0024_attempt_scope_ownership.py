"""Persist Attempt cgroup ownership independently of worker leases.

Revision ID: 0024_attempt_scope_ownership
Revises: 0023_attempt_term_receipts
"""

from alembic import op
import sqlalchemy as sa


revision = "0024_attempt_scope_ownership"
down_revision = "0023_attempt_term_receipts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_attempt_scope_ownership",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("attempt_id", sa.String(length=36), nullable=False),
        sa.Column("stage_id", sa.String(length=36), nullable=False),
        sa.Column("workflow_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("worker_id", sa.String(length=255), nullable=False),
        sa.Column("lease_identity_sha256", sa.String(length=64), nullable=False),
        sa.Column("scope_id", sa.String(length=255), nullable=False),
        sa.Column("scope_device", sa.BigInteger(), nullable=False),
        sa.Column("scope_inode", sa.BigInteger(), nullable=False),
        sa.Column("boot_id", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("scan_attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scan_retry_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=128), nullable=True),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cleanup_completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["attempt_id", "stage_id"],
            ["workflow_attempts.id", "workflow_attempts.stage_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_scope_ownership_attempt_stage",
        ),
        sa.ForeignKeyConstraint(
            ["stage_id", "workflow_id"],
            ["workflow_stages.id", "workflow_stages.workflow_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_scope_ownership_stage_workflow",
        ),
        sa.ForeignKeyConstraint(
            ["workflow_id", "job_id"],
            ["workflow_workflows.id", "workflow_workflows.job_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_scope_ownership_workflow_job",
        ),
        sa.UniqueConstraint(
            "attempt_id",
            name="uq_workflow_attempt_scope_ownership_attempt",
        ),
        sa.UniqueConstraint(
            "worker_id", "boot_id", "scope_id",
            name="uq_workflow_attempt_scope_ownership_name",
        ),
        sa.UniqueConstraint(
            "worker_id", "boot_id", "scope_device", "scope_inode",
            name="uq_workflow_attempt_scope_ownership_inode",
        ),
        sa.CheckConstraint(
            "length(lease_identity_sha256) = 64",
            name="ck_workflow_attempt_scope_ownership_lease_hash",
        ),
        sa.CheckConstraint(
            "length(worker_id) > 0 AND length(scope_id) > 0",
            name="ck_workflow_attempt_scope_ownership_identity",
        ),
        sa.CheckConstraint(
            "scope_device > 0 AND scope_inode > 0",
            name="ck_workflow_attempt_scope_ownership_inode",
        ),
        sa.CheckConstraint(
            "state IN ('REGISTERED', 'TERMINATION_PENDING', "
            "'RECEIPT_PERSISTED', 'CLEANUP_PENDING', 'CLEANED', 'MISSING')",
            name="ck_workflow_attempt_scope_ownership_state",
        ),
    )
    op.create_index(
        "ix_workflow_attempt_scope_ownership_scan",
        "workflow_attempt_scope_ownership",
        ["worker_id", "state", "scan_retry_after", "scan_attempted_at"],
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_attempt_scope_ownership IN ACCESS EXCLUSIVE MODE"
    ))
    count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_attempt_scope_ownership"
    )).scalar_one()
    if count:
        raise RuntimeError(
            "cannot downgrade while durable Attempt scope ownership records exist"
        )
    op.drop_index(
        "ix_workflow_attempt_scope_ownership_scan",
        table_name="workflow_attempt_scope_ownership",
    )
    op.drop_table("workflow_attempt_scope_ownership")
