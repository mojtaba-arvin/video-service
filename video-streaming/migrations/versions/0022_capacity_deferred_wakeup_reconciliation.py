"""Persist and reconcile capacity-deferred workflow wake-ups.

Revision ID: 0022_capacity_deferred_wakeup_reconciliation
Revises: 0021_tenant_expired_lease_index
"""

from alembic import op
import sqlalchemy as sa


revision = "0022_capacity_deferred_wakeup_reconciliation"
down_revision = "0021_tenant_expired_lease_index"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_stages",
        sa.Column("capacity_retry_not_before", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "workflow_stages",
        sa.Column(
            "capacity_deferral_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "workflow_stages",
        sa.Column("capacity_retry_reason_codes", sa.JSON(), nullable=True),
    )
    op.add_column(
        "workflow_stages",
        sa.Column("capacity_deferral_stage_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "workflow_stages",
        sa.Column(
            "capacity_wakeup_sequence",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.create_index(
        "ix_workflow_stages_capacity_retry_due",
        "workflow_stages",
        ["capacity_retry_not_before", "status", "id"],
        postgresql_where=sa.text("capacity_retry_not_before IS NOT NULL"),
    )

    # Existing capacity deferral events predate durable retry intent. Re-arm
    # still-claimable stages immediately so a lost legacy countdown cannot
    # strand them during rollout. Terminal/active stages retain only the
    # historical budget count and are never reopened by this migration.
    op.execute(
        """
        UPDATE workflow_stages AS stage
        SET capacity_deferral_count = (
            SELECT COUNT(*)
            FROM workflow_events AS event
            WHERE event.stage_id = stage.id
              AND event.event_type = 'ATTEMPT_CAPACITY_DEFERRED'
        ),
        capacity_retry_reason_codes = (
            SELECT event.payload_json -> 'reason_codes'
            FROM workflow_events AS event
            WHERE event.stage_id = stage.id
              AND event.event_type = 'ATTEMPT_CAPACITY_DEFERRED'
            ORDER BY event.occurred_at DESC
            LIMIT 1
        ),
        capacity_retry_not_before = CASE
            WHEN stage.status IN ('PENDING', 'RETRY_WAIT') THEN CURRENT_TIMESTAMP
            ELSE NULL
        END,
        capacity_deferral_stage_version = CASE
            WHEN stage.status IN ('PENDING', 'RETRY_WAIT') THEN stage.version
            ELSE NULL
        END
        WHERE EXISTS (
            SELECT 1
            FROM workflow_events AS event
            WHERE event.stage_id = stage.id
              AND event.event_type = 'ATTEMPT_CAPACITY_DEFERRED'
        )
        """
    )


def downgrade():
    op.drop_index(
        "ix_workflow_stages_capacity_retry_due",
        table_name="workflow_stages",
    )
    op.drop_column("workflow_stages", "capacity_wakeup_sequence")
    op.drop_column("workflow_stages", "capacity_deferral_stage_version")
    op.drop_column("workflow_stages", "capacity_retry_reason_codes")
    op.drop_column("workflow_stages", "capacity_deferral_count")
    op.drop_column("workflow_stages", "capacity_retry_not_before")
