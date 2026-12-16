"""Allow Ingestion-owned scratch rows and index the host-local reaper queue.

Revision ID: 0031_ingestion_scratch_index
Revises: 0030_ingestion_process_identity
"""
from alembic import op
import sqlalchemy as sa


revision = "0031_ingestion_scratch_index"
down_revision = "0030_ingestion_process_identity"
branch_labels = None
depends_on = None


def upgrade():
    # The ownership check constraint requires stage_id IS NULL for INGESTION
    # rows. Migration 0027 made the column NOT NULL, contradicting that model.
    op.alter_column(
        "workflow_scratch_ownership",
        "stage_id",
        existing_type=sa.String(length=36),
        existing_nullable=False,
        nullable=True,
    )
    op.create_index(
        "ix_workflow_ingestion_scratch_reaper",
        "workflow_scratch_ownership",
        [
            "owner_kind",
            "state",
            "next_retry_at",
            "claim_expires_at",
            "updated_at",
        ],
        unique=False,
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_scratch_ownership IN ACCESS EXCLUSIVE MODE"
    ))
    ingestion_rows = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_scratch_ownership "
        "WHERE owner_kind = 'INGESTION'"
    )).scalar_one()
    if ingestion_rows:
        raise RuntimeError(
            "cannot downgrade while Ingestion scratch ownership rows exist"
        )
    op.drop_index(
        "ix_workflow_ingestion_scratch_reaper",
        table_name="workflow_scratch_ownership",
    )
    op.alter_column(
        "workflow_scratch_ownership",
        "stage_id",
        existing_type=sa.String(length=36),
        existing_nullable=True,
        nullable=False,
    )
