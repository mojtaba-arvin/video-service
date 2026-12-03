"""Persist authenticated Attempt-bound worker-supervisor termination receipts.

Revision ID: 0021_term_receipts
Revises: 0020_ingestion_revision
"""
from alembic import op
import sqlalchemy as sa


revision = "0021_term_receipts"
down_revision = "0020_ingestion_revision"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_attempt_termination_receipts",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("attempt_id", sa.String(length=36), nullable=False),
        sa.Column("stage_id", sa.String(length=36), nullable=False),
        sa.Column("workflow_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("lease_identity_sha256", sa.String(length=64), nullable=False),
        sa.Column("worker_id", sa.String(length=255), nullable=False),
        sa.Column("scope_id", sa.String(length=255), nullable=False),
        sa.Column("scope_device", sa.BigInteger(), nullable=False),
        sa.Column("scope_inode", sa.BigInteger(), nullable=False),
        sa.Column("boot_id", sa.String(length=64), nullable=False),
        sa.Column("monotonic_ns", sa.BigInteger(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("process_exit_codes_json", sa.JSON(), nullable=False),
        sa.Column("key_id", sa.String(length=128), nullable=False),
        sa.Column("signature_sha256", sa.String(length=64), nullable=False),
        sa.Column("receipt_sha256", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["attempt_id", "stage_id"],
            ["workflow_attempts.id", "workflow_attempts.stage_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_termination_receipt_attempt_stage",
        ),
        sa.ForeignKeyConstraint(
            ["stage_id", "workflow_id"],
            ["workflow_stages.id", "workflow_stages.workflow_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_termination_receipt_stage_workflow",
        ),
        sa.ForeignKeyConstraint(
            ["workflow_id", "job_id"],
            ["workflow_workflows.id", "workflow_workflows.job_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_termination_receipt_workflow_job",
        ),
        sa.UniqueConstraint(
            "attempt_id",
            name="uq_workflow_attempt_termination_receipt_attempt",
        ),
        sa.UniqueConstraint(
            "receipt_sha256",
            name="uq_workflow_attempt_termination_receipt_hash",
        ),
        sa.CheckConstraint(
            "length(lease_identity_sha256) = 64",
            name="ck_workflow_attempt_termination_receipt_lease_hash",
        ),
        sa.CheckConstraint(
            "length(receipt_sha256) = 64",
            name="ck_workflow_attempt_termination_receipt_hash",
        ),
    )
    op.create_index(
        "ix_workflow_attempt_termination_receipts_job_time",
        "workflow_attempt_termination_receipts",
        ["job_id", "created_at"],
    )
    op.execute("""
        CREATE FUNCTION workflow_reject_attempt_termination_receipt_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'Attempt termination receipts are append-only';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER workflow_attempt_termination_receipts_append_only
        BEFORE UPDATE OR DELETE ON workflow_attempt_termination_receipts
        FOR EACH ROW EXECUTE FUNCTION
        workflow_reject_attempt_termination_receipt_mutation()
    """)


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_attempt_termination_receipts IN ACCESS EXCLUSIVE MODE"
    ))
    existing_receipt_count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_attempt_termination_receipts"
    )).scalar_one()
    if existing_receipt_count > 0:
        raise RuntimeError(
            "cannot downgrade while termination receipt history exists"
        )
    op.execute(
        "DROP TRIGGER IF EXISTS workflow_attempt_termination_receipts_append_only "
        "ON workflow_attempt_termination_receipts"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS "
        "workflow_reject_attempt_termination_receipt_mutation()"
    )
    op.drop_index(
        "ix_workflow_attempt_termination_receipts_job_time",
        table_name="workflow_attempt_termination_receipts",
    )
    op.drop_table("workflow_attempt_termination_receipts")
