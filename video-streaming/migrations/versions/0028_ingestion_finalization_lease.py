"""Add expiring ownership to incremental-ingestion finalization.

Revision ID: 0028_ingestion_finalization_lease
Revises: 0027_host_local_scratch_reaper
"""
from alembic import op
import sqlalchemy as sa


revision = "0028_ingestion_finalization_lease"
down_revision = "0027_host_local_scratch_reaper"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_ingestions",
        sa.Column("finalization_token_sha256", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "workflow_ingestions",
        sa.Column("finalization_lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "workflow_ingestions",
        sa.Column("finalization_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_workflow_ingestion_finalization_lease",
        "workflow_ingestions",
        "(finalization_token_sha256 IS NULL AND finalization_lease_expires_at IS NULL) OR "
        "(finalization_token_sha256 IS NOT NULL AND "
        "length(finalization_token_sha256) = 64 AND "
        "finalization_lease_expires_at IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_workflow_ingestion_finalization_attempts",
        "workflow_ingestions",
        "finalization_attempts >= 0",
    )
    op.create_index(
        "ix_workflow_ingestions_finalization_lease",
        "workflow_ingestions",
        ["state", "finalization_lease_expires_at"],
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_ingestions IN ACCESS EXCLUSIVE MODE"
    ))
    active = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_ingestions "
        "WHERE state = 'FINALIZING' AND finalization_lease_expires_at IS NOT NULL"
    )).scalar_one()
    if active:
        raise RuntimeError(
            "cannot downgrade while finalization lease records are active"
        )
    op.drop_index(
        "ix_workflow_ingestions_finalization_lease",
        table_name="workflow_ingestions",
    )
    op.drop_constraint(
        "ck_workflow_ingestion_finalization_attempts",
        "workflow_ingestions",
        type_="check",
    )
    op.drop_constraint(
        "ck_workflow_ingestion_finalization_lease",
        "workflow_ingestions",
        type_="check",
    )
    op.drop_column("workflow_ingestions", "finalization_attempts")
    op.drop_column("workflow_ingestions", "finalization_lease_expires_at")
    op.drop_column("workflow_ingestions", "finalization_token_sha256")
