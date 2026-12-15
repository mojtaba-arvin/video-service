"""Generalize scratch ownership and add host-local cleanup claims.

Revision ID: 0027_host_local_scratch_reaper
Revises: 0026_attempt_scratch_ownership
"""
from alembic import op
import sqlalchemy as sa


revision = "0027_host_local_scratch_reaper"
down_revision = "0026_attempt_scratch_ownership"
branch_labels = None
depends_on = None


_OLD_TABLE = "workflow_attempt_scratch_ownership"
_TABLE = "workflow_scratch_ownership"


def upgrade():
    op.rename_table(_OLD_TABLE, _TABLE)
    op.drop_index(
        "ix_workflow_attempt_scratch_worker_state",
        table_name=_TABLE,
    )
    op.drop_constraint(
        "uq_workflow_attempt_scratch_identity",
        _TABLE,
        type_="unique",
    )
    op.drop_constraint(
        "workflow_attempt_scratch_ownership_attempt_id_fkey",
        _TABLE,
        type_="foreignkey",
    )
    for name in (
        "ck_workflow_attempt_scratch_purpose",
        "ck_workflow_attempt_scratch_state",
        "ck_workflow_attempt_scratch_child_identity",
        "ck_workflow_attempt_scratch_root_identity",
        "ck_workflow_attempt_scratch_lease_hash",
    ):
        op.drop_constraint(name, _TABLE, type_="check")

    op.add_column(_TABLE, sa.Column("owner_kind", sa.String(length=16), nullable=True))
    op.add_column(_TABLE, sa.Column("owner_id", sa.String(length=36), nullable=True))
    op.add_column(_TABLE, sa.Column("stage_id", sa.String(length=36), nullable=True))
    op.add_column(_TABLE, sa.Column("ingestion_id", sa.String(length=36), nullable=True))
    op.add_column(_TABLE, sa.Column("claim_token_sha256", sa.String(length=64), nullable=True))
    op.add_column(_TABLE, sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(_TABLE, sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True))

    bind = op.get_bind()
    bind.execute(sa.text(
        """
        UPDATE workflow_scratch_ownership AS scratch
        SET owner_kind = 'ATTEMPT',
            owner_id = scratch.attempt_id,
            stage_id = attempt.stage_id
        FROM workflow_attempts AS attempt
        WHERE attempt.id = scratch.attempt_id
        """
    ))
    missing_stage = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_scratch_ownership WHERE stage_id IS NULL"
    )).scalar_one()
    if missing_stage:
        raise RuntimeError(
            "cannot generalize scratch ownership while an Attempt has no Stage identity"
        )

    duplicates = bind.execute(sa.text(
        """
        SELECT attempt_id, purpose, child_name
        FROM workflow_scratch_ownership
        GROUP BY attempt_id, purpose, child_name
        HAVING COUNT(*) > 1
        LIMIT 1
        """
    )).first()
    if duplicates:
        raise RuntimeError(
            "cannot generalize scratch ownership while one Attempt has multiple "
            "directories for the same purpose; inspect the ownership ledger first"
        )

    op.alter_column(_TABLE, "owner_kind", nullable=False)
    op.alter_column(_TABLE, "owner_id", nullable=False)
    op.alter_column(_TABLE, "stage_id", nullable=False)
    op.alter_column(_TABLE, "attempt_id", existing_type=sa.String(length=36), nullable=True)

    op.create_unique_constraint(
        "uq_workflow_scratch_owner_purpose",
        _TABLE,
        ["owner_kind", "owner_id", "purpose", "child_name"],
    )
    op.create_check_constraint(
        "ck_workflow_scratch_owner_kind",
        _TABLE,
        "owner_kind IN ('ATTEMPT', 'INGESTION')",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_owner_identity",
        _TABLE,
        "(owner_kind = 'ATTEMPT' AND owner_id = attempt_id "
        "AND attempt_id IS NOT NULL AND stage_id IS NOT NULL "
        "AND ingestion_id IS NULL) OR "
        "(owner_kind = 'INGESTION' AND owner_id = ingestion_id "
        "AND attempt_id IS NULL AND stage_id IS NULL "
        "AND ingestion_id IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_purpose",
        _TABLE,
        "length(purpose) BETWEEN 1 AND 32",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_state",
        _TABLE,
        "state IN ('ALLOCATING', 'ACTIVE', 'CLEANUP_PENDING', "
        "'CLEANED', 'QUARANTINED', 'MISSING')",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_child_identity",
        _TABLE,
        "(state IN ('ALLOCATING', 'QUARANTINED', 'MISSING') "
        "AND child_device IS NULL AND child_inode IS NULL) OR "
        "(state IN ('ACTIVE', 'CLEANUP_PENDING', 'CLEANED', "
        "'QUARANTINED', 'MISSING') AND child_device IS NOT NULL "
        "AND child_inode IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_root_identity",
        _TABLE,
        "root_device > 0 AND root_inode > 0",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_lease_hash",
        _TABLE,
        "length(lease_identity_sha256) = 64",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_claim_identity",
        _TABLE,
        "(claim_token_sha256 IS NULL AND claim_expires_at IS NULL) OR "
        "(claim_token_sha256 IS NOT NULL AND "
        "length(claim_token_sha256) = 64 AND claim_expires_at IS NOT NULL)",
    )
    op.create_foreign_key(
        "fk_workflow_scratch_attempt_stage",
        _TABLE,
        "workflow_attempts",
        ["attempt_id", "stage_id"],
        ["id", "stage_id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_workflow_scratch_ingestion",
        _TABLE,
        "workflow_ingestions",
        ["ingestion_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_workflow_scratch_reaper",
        _TABLE,
        [
            "worker_id", "boot_id", "state", "next_retry_at",
            "claim_expires_at", "updated_at",
        ],
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_scratch_ownership IN ACCESS EXCLUSIVE MODE"
    ))
    count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_scratch_ownership"
    )).scalar_one()
    if count:
        raise RuntimeError(
            "cannot downgrade while durable scratch ownership history exists"
        )

    op.drop_index("ix_workflow_scratch_reaper", table_name=_TABLE)
    op.drop_constraint("fk_workflow_scratch_ingestion", _TABLE, type_="foreignkey")
    op.drop_constraint("fk_workflow_scratch_attempt_stage", _TABLE, type_="foreignkey")
    for name in (
        "ck_workflow_scratch_claim_identity",
        "ck_workflow_scratch_lease_hash",
        "ck_workflow_scratch_root_identity",
        "ck_workflow_scratch_child_identity",
        "ck_workflow_scratch_state",
        "ck_workflow_scratch_purpose",
        "ck_workflow_scratch_owner_identity",
        "ck_workflow_scratch_owner_kind",
    ):
        op.drop_constraint(name, _TABLE, type_="check")
    op.drop_constraint("uq_workflow_scratch_owner_purpose", _TABLE, type_="unique")
    for name in (
        "next_retry_at",
        "claim_expires_at",
        "claim_token_sha256",
        "ingestion_id",
        "stage_id",
        "owner_id",
        "owner_kind",
    ):
        op.drop_column(_TABLE, name)
    op.alter_column(_TABLE, "attempt_id", existing_type=sa.String(length=36), nullable=False)
    op.rename_table(_TABLE, _OLD_TABLE)
    op.create_foreign_key(
        "workflow_attempt_scratch_ownership_attempt_id_fkey",
        _OLD_TABLE,
        "workflow_attempts",
        ["attempt_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_workflow_attempt_scratch_identity",
        _OLD_TABLE,
        ["attempt_id", "purpose", "child_name"],
    )
    op.create_check_constraint(
        "ck_workflow_attempt_scratch_purpose",
        _OLD_TABLE,
        "length(purpose) BETWEEN 1 AND 32",
    )
    op.create_check_constraint(
        "ck_workflow_attempt_scratch_state",
        _OLD_TABLE,
        "state IN ('ALLOCATING', 'ACTIVE', 'CLEANUP_PENDING', 'CLEANED', 'QUARANTINED')",
    )
    op.create_check_constraint(
        "ck_workflow_attempt_scratch_child_identity",
        _OLD_TABLE,
        "(state IN ('ALLOCATING', 'QUARANTINED') AND child_device IS NULL AND child_inode IS NULL) OR "
        "(state IN ('ACTIVE', 'CLEANUP_PENDING', 'CLEANED', 'QUARANTINED') AND child_device IS NOT NULL AND child_inode IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_workflow_attempt_scratch_root_identity",
        _OLD_TABLE,
        "root_device > 0 AND root_inode > 0",
    )
    op.create_check_constraint(
        "ck_workflow_attempt_scratch_lease_hash",
        _OLD_TABLE,
        "length(lease_identity_sha256) = 64",
    )
    op.create_index(
        "ix_workflow_attempt_scratch_worker_state",
        _OLD_TABLE,
        ["worker_id", "state", "updated_at"],
    )
