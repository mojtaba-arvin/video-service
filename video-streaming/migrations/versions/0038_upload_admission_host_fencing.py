"""Persist audited host-boot fencing for cross-host upload admission.

Revision ID: 0038_upload_admission_host_fencing
Revises: 0036_upload_admission_queue
"""

from alembic import op
import sqlalchemy as sa


revision = "0038_upload_admission_host_fencing"
down_revision = "0037_upload_admission_reconciliation_results"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_upload_admission_requests",
        sa.Column(
            "owner_fence_epoch",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "workflow_upload_admission_requests",
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.drop_constraint(
        "ck_workflow_upload_admission_counters",
        "workflow_upload_admission_requests",
        type_="check",
    )
    op.create_check_constraint(
        "ck_workflow_upload_admission_counters",
        "workflow_upload_admission_requests",
        "attempt_number >= 0 AND attempts >= 0 AND generation >= 0 "
        "AND owner_fence_epoch >= 0",
    )
    op.create_index(
        "ix_workflow_upload_admission_owner",
        "workflow_upload_admission_requests",
        ["worker_id", "boot_id", "state"],
        postgresql_where=sa.text(
            "state IN ('RESERVED', 'RECONCILE_REQUIRED')"
        ),
    )

    op.create_table(
        "workflow_upload_admission_host_fence_counters",
        sa.Column("worker_id", sa.String(length=255), primary_key=True, nullable=False),
        sa.Column("fence_epoch", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "length(worker_id) BETWEEN 1 AND 255",
            name="ck_workflow_upload_admission_fence_counter_worker",
        ),
        sa.CheckConstraint(
            "fence_epoch >= 0",
            name="ck_workflow_upload_admission_fence_counter_epoch",
        ),
    )

    op.create_table(
        "workflow_upload_admission_host_fences",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("worker_id", sa.String(length=255), nullable=False),
        sa.Column("boot_id", sa.String(length=64), nullable=False),
        sa.Column("fence_epoch", sa.Integer(), nullable=False),
        sa.Column("operator_id", sa.String(length=255), nullable=False),
        sa.Column("reason", sa.String(length=1000), nullable=False),
        sa.Column("evidence_ref", sa.String(length=2048), nullable=False),
        sa.Column("fenced_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "worker_id", "boot_id",
            name="uq_workflow_upload_admission_host_fence_boot",
        ),
        sa.UniqueConstraint(
            "worker_id", "fence_epoch",
            name="uq_workflow_upload_admission_host_fence_epoch",
        ),
        sa.CheckConstraint(
            "length(worker_id) BETWEEN 1 AND 255",
            name="ck_workflow_upload_admission_host_fence_worker",
        ),
        sa.CheckConstraint(
            "length(boot_id) BETWEEN 1 AND 64",
            name="ck_workflow_upload_admission_host_fence_boot_id",
        ),
        sa.CheckConstraint(
            "fence_epoch > 0",
            name="ck_workflow_upload_admission_host_fence_epoch",
        ),
        sa.CheckConstraint(
            "length(operator_id) BETWEEN 1 AND 255",
            name="ck_workflow_upload_admission_host_fence_operator",
        ),
        sa.CheckConstraint(
            "length(reason) BETWEEN 1 AND 1000",
            name="ck_workflow_upload_admission_host_fence_reason",
        ),
        sa.CheckConstraint(
            "length(evidence_ref) BETWEEN 1 AND 2048",
            name="ck_workflow_upload_admission_host_fence_evidence",
        ),
    )
    op.create_index(
        "ix_workflow_upload_admission_host_fence_lookup",
        "workflow_upload_admission_host_fences",
        ["worker_id", "boot_id", "fence_epoch"],
    )
    op.execute(
        """
        CREATE FUNCTION workflow_reject_upload_admission_host_fence_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $
        BEGIN
            RAISE EXCEPTION 'upload admission host fence records are append-only';
        END;
        $
        """
    )
    op.execute(
        """
        CREATE TRIGGER workflow_upload_admission_host_fences_append_only
        BEFORE UPDATE OR DELETE ON workflow_upload_admission_host_fences
        FOR EACH ROW EXECUTE FUNCTION
        workflow_reject_upload_admission_host_fence_mutation()
        """
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "LOCK TABLE workflow_upload_admission_requests, "
            "workflow_upload_admission_host_fences, "
            "workflow_upload_admission_host_fence_counters "
            "IN ACCESS EXCLUSIVE MODE"
        )
    )
    retained = {
        "host_fences": bind.execute(
            sa.text("SELECT COUNT(*) FROM workflow_upload_admission_host_fences")
        ).scalar_one(),
        "host_fence_counters": bind.execute(
            sa.text("SELECT COUNT(*) FROM workflow_upload_admission_host_fence_counters")
        ).scalar_one(),
        "request_fence_observations": bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM workflow_upload_admission_requests "
                "WHERE owner_fence_epoch > 0 OR last_heartbeat_at IS NOT NULL"
            )
        ).scalar_one(),
    }
    populated = {name: count for name, count in retained.items() if count}
    if populated:
        details = ", ".join(
            "{}={}".format(name, count)
            for name, count in sorted(populated.items())
        )
        raise RuntimeError(
            "Refusing to downgrade while host-fencing evidence remains "
            "({}); reconcile or explicitly retain the records first."
            .format(details)
        )

    op.execute(
        "DROP TRIGGER workflow_upload_admission_host_fences_append_only "
        "ON workflow_upload_admission_host_fences"
    )
    op.execute(
        "DROP FUNCTION workflow_reject_upload_admission_host_fence_mutation()"
    )
    op.drop_index(
        "ix_workflow_upload_admission_host_fence_lookup",
        table_name="workflow_upload_admission_host_fences",
    )
    op.drop_table("workflow_upload_admission_host_fences")
    op.drop_table("workflow_upload_admission_host_fence_counters")
    op.drop_index(
        "ix_workflow_upload_admission_owner",
        table_name="workflow_upload_admission_requests",
    )
    op.drop_constraint(
        "ck_workflow_upload_admission_counters",
        "workflow_upload_admission_requests",
        type_="check",
    )
    op.create_check_constraint(
        "ck_workflow_upload_admission_counters",
        "workflow_upload_admission_requests",
        "attempt_number >= 0 AND attempts >= 0 AND generation >= 0",
    )
    op.drop_column("workflow_upload_admission_requests", "last_heartbeat_at")
    op.drop_column("workflow_upload_admission_requests", "owner_fence_epoch")
