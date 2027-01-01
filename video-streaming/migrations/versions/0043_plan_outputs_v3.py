"""Persist immutable tenant-scoped PlanOutputs v3 documents.

Revision ID: 0043_plan_outputs_v3
Revises: 0041_provider_plan_outputs
"""
from alembic import op
import sqlalchemy as sa


revision = "0043_plan_outputs_v3"
down_revision = "0042_attempt_resource_profiles"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_plan_outputs_v3",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default=sa.text("3")),
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("source_ref_sha256", sa.String(length=64), nullable=False),
        sa.Column("request_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("plan_digest", sa.String(length=64), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("profile_evidence_json", sa.JSON(), nullable=False),
        sa.Column("price_card_versions_json", sa.JSON(), nullable=False),
        sa.Column("document_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "tenant_id", "source_ref_sha256", "request_key",
            name="uq_workflow_plan_outputs_v3_request",
        ),
        sa.CheckConstraint("schema_version = 3", name="ck_workflow_plan_outputs_v3_schema_version"),
        sa.CheckConstraint("length(source_ref_sha256) = 64", name="ck_workflow_plan_outputs_v3_source_sha256"),
        sa.CheckConstraint("length(request_hash) = 64", name="ck_workflow_plan_outputs_v3_request_hash"),
        sa.CheckConstraint("length(plan_digest) = 64", name="ck_workflow_plan_outputs_v3_plan_digest"),
    )
    op.create_index(
        "ix_workflow_plan_outputs_v3_tenant_created",
        "workflow_plan_outputs_v3",
        ["tenant_id", "created_at"],
        unique=False,
    )
    op.execute(sa.text("""
        CREATE FUNCTION reject_workflow_plan_outputs_v3_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'accepted PlanOutputs v3 documents are immutable';
        END;
        $$ LANGUAGE plpgsql
    """))
    op.execute(sa.text("""
        CREATE TRIGGER trg_workflow_plan_outputs_v3_immutable
        BEFORE UPDATE OR DELETE ON workflow_plan_outputs_v3
        FOR EACH ROW EXECUTE FUNCTION reject_workflow_plan_outputs_v3_mutation()
    """))


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_plan_outputs_v3 IN ACCESS EXCLUSIVE MODE"
    ))
    count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_plan_outputs_v3"
    )).scalar_one()
    if count:
        raise RuntimeError(
            "Refusing to remove persisted PlanOutputs v3 documents"
        )
    op.execute(sa.text(
        "DROP TRIGGER trg_workflow_plan_outputs_v3_immutable ON workflow_plan_outputs_v3"
    ))
    op.execute(sa.text(
        "DROP FUNCTION reject_workflow_plan_outputs_v3_mutation()"
    ))
    op.drop_index(
        "ix_workflow_plan_outputs_v3_tenant_created",
        table_name="workflow_plan_outputs_v3",
    )
    op.drop_table("workflow_plan_outputs_v3")
