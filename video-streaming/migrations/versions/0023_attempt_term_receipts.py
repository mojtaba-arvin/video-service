"""Persist append-only authenticated Attempt termination receipts.

Revision ID: 0023_attempt_term_receipts
Revises: 0022_capacity_retry_wakeup
"""

from alembic import op
import sqlalchemy as sa


revision = "0023_attempt_term_receipts"
down_revision = "0022_capacity_retry_wakeup"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_capacity_reservations",
        sa.Column(
            "termination_evidence_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "workflow_capacity_reservations",
        sa.Column("supervisor_scan_attempted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_workflow_capacity_reservations_supervisor_scan",
        "workflow_capacity_reservations",
        ["termination_evidence_required", "state", "lease_expires_at", "supervisor_scan_attempted_at"],
    )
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
            "length(signature_sha256) = 64",
            name="ck_workflow_attempt_termination_receipt_signature_hash",
        ),
        sa.CheckConstraint(
            "length(worker_id) > 0 AND length(key_id) > 0",
            name="ck_workflow_attempt_termination_receipt_identity",
        ),
        sa.CheckConstraint(
            "length(receipt_sha256) = 64",
            name="ck_workflow_attempt_termination_receipt_hash",
        ),
        sa.CheckConstraint(
            "scope_device > 0 AND scope_inode > 0 AND monotonic_ns > 0",
            name="ck_workflow_attempt_termination_receipt_scope_identity",
        ),
        sa.CheckConstraint(
            "outcome IN ('NATURAL_EXIT', 'CGROUP_KILL', 'SUPERVISOR_RESTART')",
            name="ck_workflow_attempt_termination_receipt_outcome",
        ),
    )
    op.create_index(
        "ix_workflow_attempt_termination_receipts_job_time",
        "workflow_attempt_termination_receipts",
        ["job_id", "created_at"],
    )
    op.execute(
        """
        CREATE FUNCTION workflow_reject_attempt_termination_receipt_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'Attempt termination receipts are append-only';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER workflow_attempt_termination_receipts_append_only
        BEFORE UPDATE OR DELETE ON workflow_attempt_termination_receipts
        FOR EACH ROW EXECUTE FUNCTION
        workflow_reject_attempt_termination_receipt_mutation()
        """
    )


def downgrade():
    bind = op.get_bind()
    # Match the repository's lock order: CapacityReservation before Receipt.
    # Hold both locks through all checks and DDL to prevent concurrent writes.
    bind.execute(sa.text(
        "LOCK TABLE workflow_capacity_reservations IN ACCESS EXCLUSIVE MODE"
    ))
    bind.execute(sa.text(
        "LOCK TABLE workflow_attempt_termination_receipts IN ACCESS EXCLUSIVE MODE"
    ))
    receipt_count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_attempt_termination_receipts"
    )).scalar_one()
    if receipt_count > 0:
        raise RuntimeError(
            "cannot downgrade while authenticated Attempt termination receipts exist"
        )

    scan_count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_capacity_reservations "
        "WHERE supervisor_scan_attempted_at IS NOT NULL"
    )).scalar_one()
    if scan_count > 0:
        raise RuntimeError(
            "cannot downgrade while supervisor missing-scope scan history exists"
        )
    evidence_required_count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_capacity_reservations "
        "WHERE termination_evidence_required IS TRUE "
        "AND state IN ('RESERVED', 'RECONCILE_REQUIRED')"
    )).scalar_one()
    if evidence_required_count > 0:
        raise RuntimeError(
            "cannot downgrade while cgroup termination evidence is required"
        )

    dialect = getattr(bind, "dialect", None)
    receipt_schema = None
    capacity_schema = None
    function_schema = None
    if dialect is not None and dialect.name == "postgresql":
        receipt_schema = bind.execute(sa.text(
            "SELECT namespace.nspname "
            "FROM pg_class AS relation "
            "JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace "
            "WHERE relation.oid = to_regclass("
            "'workflow_attempt_termination_receipts')"
        )).scalar_one_or_none()
        capacity_schema = bind.execute(sa.text(
            "SELECT namespace.nspname "
            "FROM pg_class AS relation "
            "JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace "
            "WHERE relation.oid = to_regclass('workflow_capacity_reservations')"
        )).scalar_one_or_none()
        function_schema = bind.execute(sa.text(
            "SELECT namespace.nspname "
            "FROM pg_proc AS procedure "
            "JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace "
            "WHERE procedure.oid = to_regprocedure("
            "'workflow_reject_attempt_termination_receipt_mutation()')"
        )).scalar_one_or_none()
    if dialect is not None:
        preparer = dialect.identifier_preparer
        receipt_table = (
            "{}.{}".format(
                preparer.quote_schema(receipt_schema),
                preparer.quote("workflow_attempt_termination_receipts"),
            )
            if receipt_schema else preparer.quote("workflow_attempt_termination_receipts")
        )
        receipt_function = (
            "{}.{}".format(
                preparer.quote_schema(function_schema),
                preparer.quote("workflow_reject_attempt_termination_receipt_mutation"),
            )
            if function_schema else preparer.quote(
                "workflow_reject_attempt_termination_receipt_mutation"
            )
        )
    else:
        receipt_table = "workflow_attempt_termination_receipts"
        receipt_function = "workflow_reject_attempt_termination_receipt_mutation"
    op.execute(
        "DROP TRIGGER IF EXISTS workflow_attempt_termination_receipts_append_only "
        "ON {}".format(receipt_table)
    )
    op.execute("DROP FUNCTION IF EXISTS {}()".format(receipt_function))
    receipt_ddl = {"schema": receipt_schema} if receipt_schema else {}
    capacity_ddl = {"schema": capacity_schema} if capacity_schema else {}
    op.drop_index(
        "ix_workflow_attempt_termination_receipts_job_time",
        table_name="workflow_attempt_termination_receipts",
        **receipt_ddl
    )
    op.drop_table("workflow_attempt_termination_receipts", **receipt_ddl)
    op.drop_index(
        "ix_workflow_capacity_reservations_supervisor_scan",
        table_name="workflow_capacity_reservations",
        **capacity_ddl
    )
    op.drop_column(
        "workflow_capacity_reservations",
        "supervisor_scan_attempted_at",
        **capacity_ddl
    )
    op.drop_column(
        "workflow_capacity_reservations",
        "termination_evidence_required",
        **capacity_ddl
    )
