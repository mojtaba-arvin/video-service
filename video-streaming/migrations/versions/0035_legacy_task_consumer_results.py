"""Persist bounded legacy consumer results for crash-safe task replay."""

from alembic import op
import sqlalchemy as sa


revision = "0035_legacy_consumer_results"
down_revision = "0034_legacy_task_source_refs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_legacy_task_consumer_results",
        sa.Column("task_id_sha256", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=False),
        sa.Column(
            "consumer_bindings",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'::json"),
        ),
        sa.Column("result_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "length(task_id_sha256) = 64",
            name="ck_workflow_legacy_task_consumer_result_task_digest",
        ),
        sa.CheckConstraint(
            "length(result_sha256) = 64",
            name="ck_workflow_legacy_task_consumer_result_payload_digest",
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name="ck_workflow_legacy_task_consumer_result_expiry",
        ),
    )
    op.create_index(
        "ix_workflow_legacy_task_consumer_results_expires_at",
        "workflow_legacy_task_consumer_results",
        ["expires_at"],
    )


def downgrade():
    connection = op.get_bind()
    connection.execute(
        sa.text(
            "LOCK TABLE workflow_legacy_task_consumer_results IN ACCESS EXCLUSIVE MODE"
        )
    )
    remaining = connection.execute(
        sa.text("SELECT COUNT(*) FROM workflow_legacy_task_consumer_results")
    ).scalar_one()
    if remaining:
        raise RuntimeError(
            "refusing to drop legacy task consumer results while replay records remain"
        )
    op.drop_index(
        "ix_workflow_legacy_task_consumer_results_expires_at",
        table_name="workflow_legacy_task_consumer_results",
    )
    op.drop_table("workflow_legacy_task_consumer_results")
