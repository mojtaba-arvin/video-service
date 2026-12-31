"""Persist the resource profile used by each provider Attempt.

Revision ID: 0042_attempt_resource_profiles
Revises: 0041_provider_plan_outputs
"""
from alembic import op
import sqlalchemy as sa


revision = "0042_attempt_resource_profiles"
down_revision = "0041_provider_plan_outputs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_attempts",
        sa.Column(
            "resource_profile",
            sa.String(length=32),
            nullable=False,
            server_default="legacy",
        ),
    )
    op.create_check_constraint(
        "ck_workflow_attempts_resource_profile",
        "workflow_attempts",
        "resource_profile IN ('legacy', 'control', 'probe', 'thumbnail', 'package', 'transcode', 'upload')",
    )
    op.create_index(
        "ix_workflow_attempts_resource_profile_state",
        "workflow_attempts",
        ["resource_profile", "state"],
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_attempts IN ACCESS EXCLUSIVE MODE"
    ))
    process_attempts = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_attempts "
        "WHERE resource_profile NOT IN ('legacy', 'control')"
    )).scalar_one()
    if process_attempts:
        raise RuntimeError(
            "Refusing to remove resource profiles while process Attempts exist"
        )
    op.drop_index(
        "ix_workflow_attempts_resource_profile_state",
        table_name="workflow_attempts",
    )
    op.drop_constraint(
        "ck_workflow_attempts_resource_profile",
        "workflow_attempts",
        type_="check",
    )
    op.drop_column("workflow_attempts", "resource_profile")
