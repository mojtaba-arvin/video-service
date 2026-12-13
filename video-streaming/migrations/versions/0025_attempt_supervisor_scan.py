"""Persist fair scan cooldowns for legacy unreserved Attempts.

Revision ID: 0025_attempt_supervisor_scan
Revises: 0024_attempt_scope_ownership
"""

from alembic import op
import sqlalchemy as sa


revision = "0025_attempt_supervisor_scan"
down_revision = "0024_attempt_scope_ownership"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_attempts",
        sa.Column(
            "supervisor_scan_attempted_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_workflow_attempts_supervisor_scan",
        "workflow_attempts",
        [
            "lease_owner",
            "state",
            "lease_expires_at",
            "supervisor_scan_attempted_at",
        ],
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_attempts IN ACCESS EXCLUSIVE MODE"
    ))
    count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_attempts "
        "WHERE supervisor_scan_attempted_at IS NOT NULL"
    )).scalar_one()
    if count:
        raise RuntimeError(
            "cannot downgrade while unreserved Attempt supervisor scan history exists"
        )
    op.drop_index(
        "ix_workflow_attempts_supervisor_scan",
        table_name="workflow_attempts",
    )
    op.drop_column(
        "workflow_attempts",
        "supervisor_scan_attempted_at",
    )
