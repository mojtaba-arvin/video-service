"""Track supervisor scans that cannot find local Attempt cgroups.

Revision ID: 0022_supervisor_scope_scan
Revises: 0021_attempt_termination_receipts
Create Date: 2026-12-03
"""
from alembic import op
import sqlalchemy as sa


revision = "0022_supervisor_scope_scan"
down_revision = "0021_term_receipts"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_capacity_reservations",
        sa.Column(
            "supervisor_scan_attempted_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_workflow_capacity_reservations_supervisor_scan",
        "workflow_capacity_reservations",
        ["state", "lease_expires_at", "supervisor_scan_attempted_at"],
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_capacity_reservations IN ACCESS EXCLUSIVE MODE"
    ))
    scan_history = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_capacity_reservations "
        "WHERE supervisor_scan_attempted_at IS NOT NULL"
    )).scalar_one()
    if scan_history > 0:
        raise RuntimeError(
            "cannot downgrade while supervisor missing-scope scan history exists"
        )
    op.drop_index(
        "ix_workflow_capacity_reservations_supervisor_scan",
        table_name="workflow_capacity_reservations",
    )
    op.drop_column(
        "workflow_capacity_reservations",
        "supervisor_scan_attempted_at",
    )
