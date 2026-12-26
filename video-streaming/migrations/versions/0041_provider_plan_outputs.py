"""Persist immutable provider PlanOutputs v2 documents and output identities.

Revision ID: 0041_provider_plan_outputs
Revises: 0040_tenant_rate_limits
"""
from alembic import op
import sqlalchemy as sa


revision = "0041_provider_plan_outputs"
down_revision = "0040_tenant_rate_limits"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_plan_outputs",
        sa.Column(
            "workflow_id",
            sa.String(length=36),
            sa.ForeignKey("workflow_workflows.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "schema_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("2"),
        ),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("document_json", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "schema_version = 2",
            name="ck_workflow_plan_outputs_schema_version",
        ),
        sa.CheckConstraint(
            "length(sha256) = 64",
            name="ck_workflow_plan_outputs_sha256_length",
        ),
    )
    op.add_column(
        "workflow_artifacts",
        sa.Column("output_id", sa.String(length=128), nullable=True),
    )
    op.create_index(
        "ix_workflow_artifacts_job_output_attempt",
        "workflow_artifacts",
        ["job_id", "output_id", "attempt_id"],
        unique=False,
    )

    # Accepted plan documents are immutable at the database boundary too.
    op.execute(sa.text("""
        CREATE FUNCTION reject_workflow_plan_outputs_update()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'accepted PlanOutputs v2 documents are immutable';
        END;
        $$ LANGUAGE plpgsql
    """))
    op.execute(sa.text("""
        CREATE TRIGGER trg_workflow_plan_outputs_immutable
        BEFORE UPDATE ON workflow_plan_outputs
        FOR EACH ROW EXECUTE FUNCTION reject_workflow_plan_outputs_update()
    """))


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_plan_outputs, workflow_artifacts "
        "IN ACCESS EXCLUSIVE MODE"
    ))
    plan_count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_plan_outputs"
    )).scalar_one()
    linked_artifact_count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_artifacts WHERE output_id IS NOT NULL"
    )).scalar_one()
    if plan_count or linked_artifact_count:
        raise RuntimeError(
            "Refusing to remove accepted PlanOutputs documents or output-linked artifacts"
        )

    op.execute(sa.text(
        "DROP TRIGGER trg_workflow_plan_outputs_immutable ON workflow_plan_outputs"
    ))
    op.execute(sa.text("DROP FUNCTION reject_workflow_plan_outputs_update()"))
    op.drop_index(
        "ix_workflow_artifacts_job_output_attempt",
        table_name="workflow_artifacts",
    )
    op.drop_column("workflow_artifacts", "output_id")
    op.drop_table("workflow_plan_outputs")
