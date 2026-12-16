"""Persist execution identity for legacy Celery scratch owners.

Revision ID: 0032_legacy_task_scratch_ownership
Revises: 0031_ingestion_scratch_index
"""
from alembic import op
import sqlalchemy as sa


revision = "0032_legacy_task_scratch_ownership"
down_revision = "0031_ingestion_scratch_index"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_legacy_task_executions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("stage_key", sa.String(length=128), nullable=False),
        sa.Column("task_family", sa.String(length=32), nullable=False),
        sa.Column(
            "state", sa.String(length=24), nullable=False,
            server_default="PENDING",
        ),
        sa.Column(
            "attempt_generation", sa.Integer(), nullable=False,
            server_default="0",
        ),
        sa.Column("worker_id", sa.String(length=255), nullable=True),
        sa.Column("boot_id", sa.String(length=64), nullable=True),
        sa.Column("process_pid", sa.BigInteger(), nullable=True),
        sa.Column("process_start_ticks", sa.BigInteger(), nullable=True),
        sa.Column("pid_namespace_inode", sa.BigInteger(), nullable=True),
        sa.Column("lease_token_sha256", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_ref_sha256", sa.String(length=64), nullable=True),
        sa.Column("handoff_sha256", sa.String(length=64), nullable=True),
        sa.Column("handoff_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("last_error_code", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("terminal_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "length(stage_key) BETWEEN 1 AND 128",
            name="ck_workflow_legacy_task_stage_key",
        ),
        sa.CheckConstraint(
            "task_family IN ('DOWNLOAD_INPUT', 'PROCESS_OUTPUT')",
            name="ck_workflow_legacy_task_family",
        ),
        sa.CheckConstraint(
            "state IN ('PENDING', 'ACTIVE', 'HANDED_OFF', 'COMPLETE', "
            "'FAILED', 'CANCELLED', 'QUARANTINED')",
            name="ck_workflow_legacy_task_state",
        ),
        sa.CheckConstraint(
            "attempt_generation >= 0",
            name="ck_workflow_legacy_task_generation",
        ),
        sa.CheckConstraint(
            "(worker_id IS NULL AND boot_id IS NULL) OR "
            "(worker_id IS NOT NULL AND length(worker_id) > 0 "
            "AND boot_id IS NOT NULL AND length(boot_id) > 0)",
            name="ck_workflow_legacy_task_host_identity",
        ),
        sa.CheckConstraint(
            "(process_pid IS NULL AND process_start_ticks IS NULL "
            "AND pid_namespace_inode IS NULL) OR "
            "(process_pid > 0 AND process_start_ticks > 0 "
            "AND pid_namespace_inode > 0)",
            name="ck_workflow_legacy_task_process_identity",
        ),
        sa.CheckConstraint(
            "(lease_token_sha256 IS NULL AND lease_expires_at IS NULL) OR "
            "(lease_token_sha256 IS NOT NULL AND "
            "length(lease_token_sha256) = 64 AND lease_expires_at IS NOT NULL)",
            name="ck_workflow_legacy_task_lease",
        ),
        sa.CheckConstraint(
            "(state != 'ACTIVE') OR "
            "(worker_id IS NOT NULL AND boot_id IS NOT NULL "
            "AND process_pid IS NOT NULL AND process_start_ticks IS NOT NULL "
            "AND pid_namespace_inode IS NOT NULL "
            "AND lease_token_sha256 IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_workflow_legacy_task_active_identity",
        ),
        sa.CheckConstraint(
            "(source_ref_sha256 IS NULL OR length(source_ref_sha256) = 64)",
            name="ck_workflow_legacy_task_source_hash",
        ),
        sa.CheckConstraint(
            "(handoff_sha256 IS NULL AND handoff_size_bytes IS NULL) OR "
            "(handoff_sha256 IS NOT NULL AND length(handoff_sha256) = 64 "
            "AND handoff_size_bytes >= 0)",
            name="ck_workflow_legacy_task_handoff",
        ),
        sa.CheckConstraint(
            "(state != 'HANDED_OFF') OR "
            "(handoff_sha256 IS NOT NULL AND handoff_size_bytes IS NOT NULL)",
            name="ck_workflow_legacy_task_handoff_state",
        ),
        sa.CheckConstraint(
            "(state IN ('COMPLETE', 'FAILED', 'CANCELLED', 'QUARANTINED') "
            "AND terminal_at IS NOT NULL) OR "
            "(state NOT IN ('COMPLETE', 'FAILED', 'CANCELLED', 'QUARANTINED') "
            "AND terminal_at IS NULL)",
            name="ck_workflow_legacy_task_terminal",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["workflow_jobs.id"],
            ondelete="RESTRICT",
            name="fk_workflow_legacy_task_job",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "job_id", "stage_key",
            name="uq_workflow_legacy_task_job_stage",
        ),
    )
    op.create_index(
        "ix_workflow_legacy_task_reaper",
        "workflow_legacy_task_executions",
        ["worker_id", "boot_id", "state", "lease_expires_at", "updated_at"],
        unique=False,
    )

    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("legacy_task_execution_id", sa.String(length=36), nullable=True),
    )
    op.create_foreign_key(
        "fk_workflow_scratch_legacy_task_execution",
        "workflow_scratch_ownership",
        "workflow_legacy_task_executions",
        ["legacy_task_execution_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint(
        "ck_workflow_scratch_owner_kind",
        "workflow_scratch_ownership",
        type_="check",
    )
    op.drop_constraint(
        "ck_workflow_scratch_owner_identity",
        "workflow_scratch_ownership",
        type_="check",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_owner_kind",
        "workflow_scratch_ownership",
        "owner_kind IN ('ATTEMPT', 'INGESTION', 'LEGACY_TASK')",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_owner_identity",
        "workflow_scratch_ownership",
        "(owner_kind = 'ATTEMPT' AND owner_id = attempt_id "
        "AND attempt_id IS NOT NULL AND stage_id IS NOT NULL "
        "AND ingestion_id IS NULL AND legacy_task_execution_id IS NULL) OR "
        "(owner_kind = 'INGESTION' AND owner_id = ingestion_id "
        "AND attempt_id IS NULL AND stage_id IS NULL "
        "AND ingestion_id IS NOT NULL AND legacy_task_execution_id IS NULL) OR "
        "(owner_kind = 'LEGACY_TASK' AND owner_id = legacy_task_execution_id "
        "AND attempt_id IS NULL AND stage_id IS NULL "
        "AND ingestion_id IS NULL AND legacy_task_execution_id IS NOT NULL)",
    )
    op.create_index(
        "ix_workflow_legacy_task_scratch",
        "workflow_scratch_ownership",
        ["owner_kind", "legacy_task_execution_id", "state", "updated_at"],
        unique=False,
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_legacy_task_executions, "
        "workflow_scratch_ownership IN ACCESS EXCLUSIVE MODE"
    ))
    linked_rows = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_scratch_ownership "
        "WHERE owner_kind = 'LEGACY_TASK' "
        "OR legacy_task_execution_id IS NOT NULL"
    )).scalar_one()
    execution_rows = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_legacy_task_executions"
    )).scalar_one()
    if linked_rows or execution_rows:
        raise RuntimeError(
            "cannot downgrade while legacy task execution or scratch ownership rows exist"
        )

    op.drop_index(
        "ix_workflow_legacy_task_scratch",
        table_name="workflow_scratch_ownership",
    )
    op.drop_constraint(
        "ck_workflow_scratch_owner_kind",
        "workflow_scratch_ownership",
        type_="check",
    )
    op.drop_constraint(
        "ck_workflow_scratch_owner_identity",
        "workflow_scratch_ownership",
        type_="check",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_owner_kind",
        "workflow_scratch_ownership",
        "owner_kind IN ('ATTEMPT', 'INGESTION')",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_owner_identity",
        "workflow_scratch_ownership",
        "(owner_kind = 'ATTEMPT' AND owner_id = attempt_id "
        "AND attempt_id IS NOT NULL AND stage_id IS NOT NULL "
        "AND ingestion_id IS NULL) OR "
        "(owner_kind = 'INGESTION' AND owner_id = ingestion_id "
        "AND attempt_id IS NULL AND stage_id IS NULL "
        "AND ingestion_id IS NOT NULL)",
    )
    op.drop_constraint(
        "fk_workflow_scratch_legacy_task_execution",
        "workflow_scratch_ownership",
        type_="foreignkey",
    )
    op.drop_column(
        "workflow_scratch_ownership",
        "legacy_task_execution_id",
    )
    op.drop_index(
        "ix_workflow_legacy_task_reaper",
        table_name="workflow_legacy_task_executions",
    )
    op.drop_table("workflow_legacy_task_executions")
