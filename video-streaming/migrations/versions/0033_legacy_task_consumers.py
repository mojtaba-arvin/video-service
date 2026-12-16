"""Track every output consumer of a shared legacy input execution.

Revision ID: 0033_legacy_task_consumers
Revises: 0032_legacy_task_scratch
"""
from alembic import op
import sqlalchemy as sa


revision = "0033_legacy_task_consumers"
down_revision = "0032_legacy_task_scratch"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_legacy_task_consumers",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("execution_id", sa.String(length=36), nullable=False),
        sa.Column("consumer_key", sa.String(length=128), nullable=False),
        sa.Column(
            "state", sa.String(length=16), nullable=False,
            server_default="PENDING",
        ),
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
            "length(consumer_key) BETWEEN 1 AND 128",
            name="ck_workflow_legacy_task_consumer_key",
        ),
        sa.CheckConstraint(
            "state IN ('PENDING', 'COMPLETE', 'FAILED', 'CANCELLED')",
            name="ck_workflow_legacy_task_consumer_state",
        ),
        sa.CheckConstraint(
            "(state = 'PENDING' AND terminal_at IS NULL) OR "
            "(state IN ('COMPLETE', 'FAILED', 'CANCELLED') "
            "AND terminal_at IS NOT NULL)",
            name="ck_workflow_legacy_task_consumer_terminal",
        ),
        sa.ForeignKeyConstraint(
            ["execution_id"],
            ["workflow_legacy_task_executions.id"],
            ondelete="RESTRICT",
            name="fk_workflow_legacy_task_consumer_execution",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "execution_id", "consumer_key",
            name="uq_workflow_legacy_task_consumer_key",
        ),
    )
    op.create_index(
        "ix_workflow_legacy_task_consumer_state",
        "workflow_legacy_task_consumers",
        ["execution_id", "state", "consumer_key"],
        unique=False,
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_legacy_task_consumers, "
        "workflow_legacy_task_executions IN ACCESS EXCLUSIVE MODE"
    ))
    consumer_rows = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_legacy_task_consumers"
    )).scalar_one()
    if consumer_rows:
        raise RuntimeError(
            "cannot downgrade while legacy task consumer records exist"
        )

    op.drop_index(
        "ix_workflow_legacy_task_consumer_state",
        table_name="workflow_legacy_task_consumers",
    )
    op.drop_table("workflow_legacy_task_consumers")
