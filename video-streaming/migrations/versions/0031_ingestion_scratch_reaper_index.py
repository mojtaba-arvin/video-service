"""Index terminal Ingestion scratch for bounded host-local reaping.

Revision ID: 0031_ingestion_scratch_reaper_index
Revises: 0030_ingestion_process_identity
"""
from alembic import op


revision = "0031_ingestion_scratch_reaper_index"
down_revision = "0030_ingestion_process_identity"
branch_labels = None
depends_on = None


def upgrade():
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
    op.drop_index(
        "ix_workflow_ingestion_scratch_reaper",
        table_name="workflow_scratch_ownership",
    )
