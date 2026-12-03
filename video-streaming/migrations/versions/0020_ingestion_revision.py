"""Persist monotonic revisions for durable incremental ingestion.

Revision ID: 0020_ingestion_revision
Revises: 0019_capacity_reservations
"""

from alembic import op
import sqlalchemy as sa


revision = "0020_ingestion_revision"
down_revision = "0019_capacity_reservations"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_workflows",
        sa.Column(
            "dispatch_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.alter_column(
        "workflow_workflows",
        "dispatch_enabled",
        server_default=None,
    )
    op.add_column(
        "workflow_ingestions",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_workflow_ingestion_revision",
        "workflow_ingestions",
        "revision >= 0",
    )
    op.alter_column(
        "workflow_ingestions",
        "revision",
        server_default=None,
    )
    op.execute("""
        CREATE OR REPLACE FUNCTION prevent_workflow_stage_input_contract_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            IF OLD.input_contract_json::text IS DISTINCT FROM NEW.input_contract_json::text THEN
                RAISE EXCEPTION 'workflow Stage input contract is immutable';
            END IF;
            RETURN NEW;
        END;
        $function$;
    """)
    op.execute("""
        CREATE TRIGGER trg_workflow_stage_input_contract_immutable
        BEFORE UPDATE OF input_contract_json ON workflow_stages
        FOR EACH ROW
        EXECUTE FUNCTION prevent_workflow_stage_input_contract_mutation();
    """)


def downgrade():
    bind = op.get_bind()
    # Protect both tables before checking state or dropping any schema objects.
    # This keeps the guard and destructive DDL on one stable database snapshot.
    bind.execute(sa.text(
        "LOCK TABLE workflow_workflows, workflow_ingestions "
        "IN ACCESS EXCLUSIVE MODE"
    ))
    disabled_workflow_count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_workflows WHERE dispatch_enabled = false"
    )).scalar_one()
    if disabled_workflow_count > 0:
        raise RuntimeError(
            "cannot downgrade while workflows with auto-dispatch disabled exist"
        )
    ingestion_count = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_ingestions"
    )).scalar_one()
    if ingestion_count > 0:
        raise RuntimeError(
            "cannot downgrade while incremental ingestion sessions exist"
        )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_workflow_stage_input_contract_immutable "
        "ON workflow_stages"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS prevent_workflow_stage_input_contract_mutation()"
    )
    op.drop_column("workflow_workflows", "dispatch_enabled")
    op.drop_constraint(
        "ck_workflow_ingestion_revision",
        "workflow_ingestions",
        type_="check",
    )
    op.drop_column("workflow_ingestions", "revision")
