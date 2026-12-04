"""Persist PostgreSQL-authoritative workflow capacity pools and reservations.

Revision ID: 0019_capacity_reservations
Revises: 0018_cdn_delivery_telemetry
"""

from alembic import op
import sqlalchemy as sa


revision = "0019_capacity_reservations"
down_revision = "0018_cdn_delivery_telemetry"
branch_labels = None
depends_on = None


def upgrade():
    # Denormalize tenant ownership onto Outbox rows so tenant-head discovery
    # can use an ordered composite index and a bounded per-tenant LIMIT.
    op.add_column(
        "workflow_outbox",
        sa.Column(
            "tenant_id",
            sa.String(length=255),
            nullable=False,
            server_default=sa.text("'system'"),
        ),
    )
    op.execute("""
        UPDATE workflow_outbox
        SET tenant_id = COALESCE(
            (SELECT owner_tenant_id
             FROM workflow_jobs
             WHERE workflow_jobs.id = workflow_outbox.job_id),
            'system'
        )
    """)
    op.create_index(
        "ix_workflow_outbox_tenant_head",
        "workflow_outbox",
        ["tenant_id", "state", "available_at", "created_at", "id"],
    )
    op.create_index(
        "ix_workflow_outbox_tenant_expired_lease",
        "workflow_outbox",
        [
            "tenant_id", "lease_expires_at", "available_at",
            "created_at", "id",
        ],
        postgresql_where=sa.text(
            "state = 'PROCESSING' AND lease_expires_at IS NOT NULL"
        ),
    )
    op.create_table(
        "workflow_capacity_pools",
        sa.Column("pool_id", sa.String(length=128), primary_key=True),
        sa.Column("pool_kind", sa.String(length=16), nullable=False),
        sa.Column("cpu_capacity_units", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "pool_kind IN ('CPU', 'GPU', 'SPOT')",
            name="ck_workflow_capacity_pool_kind",
        ),
        sa.CheckConstraint(
            "cpu_capacity_units > 0",
            name="ck_workflow_capacity_pool_cpu_positive",
        ),
        sa.CheckConstraint(
            "pool_kind = 'CPU' OR enabled = false",
            name="ck_workflow_capacity_pool_unsupported_disabled",
        ),
        sa.CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_capacity_pool_policy_version",
        ),
    )
    op.create_table(
        "workflow_capacity_pool_audit",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("pool_id", sa.String(length=128), nullable=False),
        sa.Column("pool_kind", sa.String(length=16), nullable=False),
        sa.Column("operator_issuer", sa.String(length=512), nullable=False),
        sa.Column("operator_subject", sa.String(length=255), nullable=False),
        sa.Column("reason", sa.String(length=1000), nullable=False),
        sa.Column("previous_cpu_capacity_units", sa.Integer(), nullable=True),
        sa.Column("previous_enabled", sa.Boolean(), nullable=True),
        sa.Column("cpu_capacity_units", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "pool_kind IN ('CPU', 'GPU', 'SPOT')",
            name="ck_workflow_capacity_pool_audit_kind",
        ),
        sa.CheckConstraint(
            "cpu_capacity_units > 0",
            name="ck_workflow_capacity_pool_audit_cpu_positive",
        ),
        sa.CheckConstraint(
            "pool_kind = 'CPU' OR enabled = false",
            name="ck_workflow_capacity_pool_audit_unsupported_disabled",
        ),
        sa.CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_capacity_pool_audit_policy_version",
        ),
    )
    op.create_index(
        "ix_workflow_capacity_pool_audit_pool_created",
        "workflow_capacity_pool_audit",
        ["pool_id", "created_at"],
    )
    op.create_table(
        "workflow_tenant_capacity_policies",
        sa.Column("tenant_id", sa.String(length=255), primary_key=True),
        sa.Column("max_active_attempts", sa.Integer(), nullable=False),
        sa.Column("max_cpu_units", sa.Integer(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "max_active_attempts >= 0",
            name="ck_workflow_tenant_capacity_attempts_nonnegative",
        ),
        sa.CheckConstraint(
            "max_cpu_units >= 0",
            name="ck_workflow_tenant_capacity_cpu_nonnegative",
        ),
        sa.CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_tenant_capacity_policy_version",
        ),
    )
    op.create_table(
        "workflow_tenant_capacity_policy_audit",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("operator_issuer", sa.String(length=512), nullable=False),
        sa.Column("operator_subject", sa.String(length=255), nullable=False),
        sa.Column("reason", sa.String(length=1000), nullable=False),
        sa.Column("previous_max_active_attempts", sa.Integer(), nullable=True),
        sa.Column("previous_max_cpu_units", sa.Integer(), nullable=True),
        sa.Column("max_active_attempts", sa.Integer(), nullable=False),
        sa.Column("max_cpu_units", sa.Integer(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "max_active_attempts >= 0",
            name="ck_workflow_tenant_capacity_audit_attempts_nonnegative",
        ),
        sa.CheckConstraint(
            "max_cpu_units >= 0",
            name="ck_workflow_tenant_capacity_audit_cpu_nonnegative",
        ),
        sa.CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_tenant_capacity_audit_policy_version",
        ),
    )
    op.create_index(
        "ix_workflow_tenant_capacity_audit_tenant_created",
        "workflow_tenant_capacity_policy_audit",
        ["tenant_id", "created_at"],
    )
    op.create_table(
        "workflow_tenant_dispatch_cursors",
        sa.Column("tenant_id", sa.String(length=255), primary_key=True),
        sa.Column("last_claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "workflow_capacity_reservations",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("workflow_id", sa.String(length=36), nullable=False),
        sa.Column("stage_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("pool_id", sa.String(length=128), nullable=False),
        sa.Column("cpu_units", sa.Integer(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=255), nullable=False),
        sa.Column("lease_token_hash", sa.String(length=64), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("decision_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "attempt_id",
            name="uq_workflow_capacity_reservation_attempt",
        ),
        sa.ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["workflow_jobs.id", "workflow_jobs.owner_tenant_id"],
            ondelete="CASCADE",
            name="fk_workflow_capacity_reservation_job_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["workflow_id", "job_id"],
            ["workflow_workflows.id", "workflow_workflows.job_id"],
            ondelete="CASCADE",
            name="fk_workflow_capacity_reservation_workflow_job",
        ),
        sa.ForeignKeyConstraint(
            ["stage_id", "workflow_id"],
            ["workflow_stages.id", "workflow_stages.workflow_id"],
            ondelete="CASCADE",
            name="fk_workflow_capacity_reservation_stage_workflow",
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id", "stage_id"],
            ["workflow_attempts.id", "workflow_attempts.stage_id"],
            ondelete="CASCADE",
            name="fk_workflow_capacity_reservation_attempt_stage",
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"],
            ["workflow_capacity_pools.pool_id"],
            ondelete="RESTRICT",
            name="fk_workflow_capacity_reservation_pool",
        ),
        sa.CheckConstraint(
            "cpu_units > 0",
            name="ck_workflow_capacity_reservation_cpu_positive",
        ),
        sa.CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_capacity_reservation_policy_version",
        ),
        sa.CheckConstraint(
            "state IN ('RESERVED', 'RELEASED', 'EXPIRED', 'RECONCILE_REQUIRED')",
            name="ck_workflow_capacity_reservation_state",
        ),
        sa.CheckConstraint(
            "lease_owner IS NOT NULL AND lease_token_hash IS NOT NULL "
            "AND lease_expires_at IS NOT NULL",
            name="ck_workflow_capacity_reservation_lease_complete",
        ),
        sa.CheckConstraint(
            "(state = 'RESERVED' AND released_at IS NULL) OR "
            "(state IN ('RELEASED', 'EXPIRED') AND released_at IS NOT NULL) OR "
            "state = 'RECONCILE_REQUIRED'",
            name="ck_workflow_capacity_reservation_release_state",
        ),
    )
    op.create_index(
        "ix_workflow_capacity_reservations_pool_state_expiry",
        "workflow_capacity_reservations",
        ["pool_id", "state", "lease_expires_at"],
    )
    op.create_index(
        "ix_workflow_capacity_reservations_tenant_state",
        "workflow_capacity_reservations",
        ["tenant_id", "state"],
    )
    op.execute("""
        CREATE FUNCTION workflow_reject_capacity_audit_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'capacity audit records are append-only';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER workflow_capacity_pool_audit_immutable
        BEFORE UPDATE OR DELETE ON workflow_capacity_pool_audit
        FOR EACH ROW EXECUTE FUNCTION workflow_reject_capacity_audit_mutation()
    """)
    op.execute("""
        CREATE TRIGGER workflow_tenant_capacity_policy_audit_immutable
        BEFORE UPDATE OR DELETE ON workflow_tenant_capacity_policy_audit
        FOR EACH ROW EXECUTE FUNCTION workflow_reject_capacity_audit_mutation()
    """)


def downgrade():
    # A downgrade is safe only while every capacity table is empty. Check all
    # tables before dropping anything so a refusal cannot leave a partial
    # rollback. This also preserves released reservations and append-only audit
    # history; operators must explicitly archive/reconcile retained data before
    # choosing a destructive schema rollback.
    bind = op.get_bind()
    # Prevent a concurrent capacity write from committing after the emptiness
    # checks but before DROP TABLE removes its reservation or audit history.
    bind.execute(
        sa.text(
            "LOCK TABLE workflow_capacity_reservations, workflow_capacity_pools, "
            "workflow_capacity_pool_audit, workflow_tenant_capacity_policies, "
            "workflow_tenant_capacity_policy_audit, workflow_tenant_dispatch_cursors "
            "IN ACCESS EXCLUSIVE MODE"
        )
    )
    retained_rows = {}
    for table_name in (
        "workflow_capacity_reservations",
        "workflow_capacity_pools",
        "workflow_capacity_pool_audit",
        "workflow_tenant_capacity_policies",
        "workflow_tenant_capacity_policy_audit",
        "workflow_tenant_dispatch_cursors",
    ):
        retained_rows[table_name] = bind.execute(
            sa.text(f"SELECT COUNT(*) FROM {table_name}")
        ).scalar_one()

    populated = {
        table_name: count
        for table_name, count in retained_rows.items()
        if count
    }
    if populated:
        details = ", ".join(
            f"{table_name}={count}" for table_name, count in sorted(populated.items())
        )
        raise RuntimeError(
            "Refusing to downgrade capacity reservations while retained capacity "
            f"data exists ({details}); archive/reconcile it explicitly first."
        )

    # Only remove the denormalized dispatch index after all destructive
    # capacity-history guards have passed; a refused downgrade is read-only.
    op.drop_index(
        "ix_workflow_outbox_tenant_expired_lease",
        table_name="workflow_outbox",
    )
    op.drop_index(
        "ix_workflow_outbox_tenant_head",
        table_name="workflow_outbox",
    )
    op.drop_column("workflow_outbox", "tenant_id")

    op.execute(
        "DROP TRIGGER IF EXISTS workflow_tenant_capacity_policy_audit_immutable "
        "ON workflow_tenant_capacity_policy_audit"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS workflow_capacity_pool_audit_immutable "
        "ON workflow_capacity_pool_audit"
    )
    op.execute("DROP FUNCTION IF EXISTS workflow_reject_capacity_audit_mutation()")
    op.drop_index(
        "ix_workflow_capacity_reservations_tenant_state",
        table_name="workflow_capacity_reservations",
    )
    op.drop_index(
        "ix_workflow_capacity_reservations_pool_state_expiry",
        table_name="workflow_capacity_reservations",
    )
    op.drop_table("workflow_capacity_reservations")
    op.drop_index(
        "ix_workflow_tenant_capacity_audit_tenant_created",
        table_name="workflow_tenant_capacity_policy_audit",
    )
    op.drop_table("workflow_tenant_capacity_policy_audit")
    op.drop_index(
        "ix_workflow_capacity_pool_audit_pool_created",
        table_name="workflow_capacity_pool_audit",
    )
    op.drop_table("workflow_capacity_pool_audit")
    op.drop_table("workflow_tenant_dispatch_cursors")
    op.drop_table("workflow_tenant_capacity_policies")
    op.drop_table("workflow_capacity_pools")
