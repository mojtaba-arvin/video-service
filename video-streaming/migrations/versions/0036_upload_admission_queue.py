"""Persist fair incremental-upload queue requests, tenant cursors and fencing.

Revision ID: 0036_upload_admission_queue
Revises: 0035_legacy_consumer_results
"""

from alembic import op
import sqlalchemy as sa


revision = "0036_upload_admission_queue"
down_revision = "0035_legacy_consumer_results"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_upload_admission_tenant_cursors",
        sa.Column("tenant_key", sa.String(length=264), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=255), nullable=True),
        sa.Column("last_admitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "length(tenant_key) BETWEEN 1 AND 264",
            name="ck_workflow_upload_admission_cursor_key",
        ),
        sa.CheckConstraint(
            "(tenant_id IS NULL AND tenant_key = 'system') OR "
            "(tenant_id IS NOT NULL AND tenant_key = 'tenant:' || tenant_id)",
            name="ck_workflow_upload_admission_cursor_tenant_key",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            name="uq_workflow_upload_admission_cursor_tenant",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            name="uq_workflow_upload_admission_cursor_tenant",
        ),
    )
    op.create_index(
        "ix_workflow_upload_admission_cursor_lru",
        "workflow_upload_admission_tenant_cursors",
        ["last_admitted_at", "tenant_key"],
    )

    op.create_table(
        "workflow_upload_admission_requests",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("ingestion_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=255), nullable=True),
        sa.Column("tenant_key", sa.String(length=264), nullable=False),
        sa.Column("chunk_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("idempotency_key_sha256", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=255), nullable=True),
        sa.Column("boot_id", sa.String(length=64), nullable=True),
        sa.Column("process_pid", sa.BigInteger(), nullable=True),
        sa.Column("process_start_ticks", sa.BigInteger(), nullable=True),
        sa.Column("pid_namespace_inode", sa.BigInteger(), nullable=True),
        sa.Column("lease_token_sha256", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("upload_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("upload_finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("object_uri", sa.String(length=2048), nullable=True),
        sa.Column("last_error", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "ingestion_id", "chunk_id", "attempt_number",
            name="uq_workflow_upload_admission_attempt",
        ),
        sa.UniqueConstraint(
            "idempotency_key_sha256",
            name="uq_workflow_upload_admission_idempotency",
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_id", "job_id"],
            ["workflow_ingestions.id", "workflow_ingestions.job_id"],
            ondelete="CASCADE",
            name="fk_workflow_upload_admission_ingestion_job",
        ),
        sa.ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["workflow_jobs.id", "workflow_jobs.owner_tenant_id"],
            ondelete="CASCADE",
            name="fk_workflow_upload_admission_job_tenant",
        ),
        sa.CheckConstraint(
            "tenant_id IS NULL OR length(tenant_id) > 0",
            name="ck_workflow_upload_admission_tenant",
        ),
        sa.CheckConstraint(
            "length(tenant_key) BETWEEN 1 AND 264",
            name="ck_workflow_upload_admission_tenant_key_length",
        ),
        sa.CheckConstraint(
            "(tenant_id IS NULL AND tenant_key = 'system') OR "
            "(tenant_id IS NOT NULL AND tenant_key = 'tenant:' || tenant_id)",
            name="ck_workflow_upload_admission_tenant_key",
        ),
        sa.CheckConstraint(
            "length(chunk_id) = 36",
            name="ck_workflow_upload_admission_chunk_id",
        ),
        sa.CheckConstraint(
            "attempt_number >= 0 AND attempts >= 0 AND generation >= 0",
            name="ck_workflow_upload_admission_counters",
        ),
        sa.CheckConstraint(
            "length(idempotency_key_sha256) = 64",
            name="ck_workflow_upload_admission_idempotency_hash",
        ),
        sa.CheckConstraint(
            "state IN ('QUEUED', 'RESERVED', 'RELEASED', 'CANCELLED', "
            "'EXPIRED', 'RECONCILE_REQUIRED')",
            name="ck_workflow_upload_admission_state",
        ),
        sa.CheckConstraint(
            "((state IN ('RESERVED', 'RECONCILE_REQUIRED') "
            "AND worker_id IS NOT NULL AND length(worker_id) > 0 "
            "AND boot_id IS NOT NULL AND length(boot_id) > 0 "
            "AND process_pid > 0 AND process_start_ticks > 0 "
            "AND pid_namespace_inode > 0 "
            "AND lease_token_sha256 IS NOT NULL "
            "AND length(lease_token_sha256) = 64 "
            "AND lease_expires_at IS NOT NULL AND reserved_at IS NOT NULL) "
            "OR (state IN ('QUEUED', 'RELEASED', 'CANCELLED', 'EXPIRED') "
            "AND worker_id IS NULL AND boot_id IS NULL "
            "AND process_pid IS NULL AND process_start_ticks IS NULL "
            "AND pid_namespace_inode IS NULL "
            "AND lease_token_sha256 IS NULL AND lease_expires_at IS NULL))",
            name="ck_workflow_upload_admission_lease_state",
        ),
        sa.CheckConstraint(
            "upload_finished_at IS NULL OR upload_started_at IS NOT NULL",
            name="ck_workflow_upload_admission_upload_timestamps",
        ),
    )
    op.create_index(
        "ix_workflow_upload_admission_ready",
        "workflow_upload_admission_requests",
        ["state", "available_at", "created_at", "id"],
        postgresql_where=sa.text("state = 'QUEUED'"),
    )
    op.create_index(
        "ix_workflow_upload_admission_tenant_head",
        "workflow_upload_admission_requests",
        ["tenant_key", "state", "available_at", "created_at", "id"],
        postgresql_where=sa.text("state = 'QUEUED'"),
    )
    op.create_index(
        "ix_workflow_upload_admission_expired_lease",
        "workflow_upload_admission_requests",
        ["state", "lease_expires_at", "created_at", "id"],
        postgresql_where=sa.text(
            "state IN ('RESERVED', 'RECONCILE_REQUIRED') "
            "AND lease_expires_at IS NOT NULL"
        ),
    )
    op.create_index(
        "ix_workflow_upload_admission_ingestion",
        "workflow_upload_admission_requests",
        ["ingestion_id", "state"],
    )

    op.get_bind().exec_driver_sql("""
        CREATE FUNCTION workflow_validate_upload_admission_tenant()
        RETURNS trigger AS $upload_admission$
        DECLARE
            authoritative_tenant_id VARCHAR(255);
            expected_tenant_key VARCHAR(264);
        BEGIN
            SELECT owner_tenant_id
            INTO authoritative_tenant_id
            FROM workflow_jobs
            WHERE id = NEW.job_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'upload admission Job does not exist';
            END IF;
            IF authoritative_tenant_id IS DISTINCT FROM NEW.tenant_id THEN
                RAISE EXCEPTION 'upload admission tenant does not match Job owner';
            END IF;
            IF authoritative_tenant_id IS NULL THEN
                expected_tenant_key := 'system';
            ELSE
                expected_tenant_key := 'tenant:' || authoritative_tenant_id;
            END IF;
            IF NEW.tenant_key IS DISTINCT FROM expected_tenant_key THEN
                RAISE EXCEPTION 'upload admission tenant key does not match Job owner';
            END IF;
            RETURN NEW;
        END;
        $upload_admission$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER workflow_upload_admission_tenant_owner
        BEFORE INSERT OR UPDATE OF job_id, tenant_id, tenant_key
        ON workflow_upload_admission_requests
        FOR EACH ROW EXECUTE FUNCTION workflow_validate_upload_admission_tenant()
    """)


def downgrade():
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "LOCK TABLE workflow_upload_admission_requests, "
            "workflow_upload_admission_tenant_cursors "
            "IN ACCESS EXCLUSIVE MODE"
        )
    )
    retained = {
        "workflow_upload_admission_requests": bind.execute(
            sa.text("SELECT COUNT(*) FROM workflow_upload_admission_requests")
        ).scalar_one(),
        "workflow_upload_admission_tenant_cursors": bind.execute(
            sa.text("SELECT COUNT(*) FROM workflow_upload_admission_tenant_cursors")
        ).scalar_one(),
    }
    populated = {name: count for name, count in retained.items() if count}
    if populated:
        details = ", ".join(
            "{}={}".format(name, count)
            for name, count in sorted(populated.items())
        )
        raise RuntimeError(
            "Refusing to downgrade upload admission while queue or cursor "
            "records remain ({}); reconcile/archive them explicitly first."
            .format(details)
        )

    op.execute(
        "DROP TRIGGER IF EXISTS workflow_upload_admission_tenant_owner "
        "ON workflow_upload_admission_requests"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS workflow_validate_upload_admission_tenant()"
    )
    op.drop_index(
        "ix_workflow_upload_admission_ingestion",
        table_name="workflow_upload_admission_requests",
    )
    op.drop_index(
        "ix_workflow_upload_admission_expired_lease",
        table_name="workflow_upload_admission_requests",
    )
    op.drop_index(
        "ix_workflow_upload_admission_tenant_head",
        table_name="workflow_upload_admission_requests",
    )
    op.drop_index(
        "ix_workflow_upload_admission_ready",
        table_name="workflow_upload_admission_requests",
    )
    op.drop_table("workflow_upload_admission_requests")
    op.drop_index(
        "ix_workflow_upload_admission_cursor_lru",
        table_name="workflow_upload_admission_tenant_cursors",
    )
    op.drop_table("workflow_upload_admission_tenant_cursors")
