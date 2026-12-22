"""Persist sampled Attempt scratch allocation observations.

Revision ID: 0039_attempt_scratch_usage
Revises: 0038_upload_admission_host_fence

These observations are telemetry only. They do not enforce a filesystem quota.
"""
from alembic import op
import sqlalchemy as sa


revision = "0039_attempt_scratch_usage"
down_revision = "0038_upload_admission_host_fence"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("current_allocated_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("sampled_high_water_allocated_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("accounting_sampled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("accounting_interval_ms", sa.Integer(), nullable=True),
    )
    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("accounting_status", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "workflow_scratch_ownership",
        sa.Column("accounting_error_code", sa.String(length=128), nullable=True),
    )
    op.create_check_constraint(
        "ck_workflow_scratch_accounting_bytes",
        "workflow_scratch_ownership",
        "(current_allocated_bytes IS NULL OR current_allocated_bytes >= 0) "
        "AND (sampled_high_water_allocated_bytes IS NULL OR "
        "sampled_high_water_allocated_bytes >= 0)",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_accounting_interval",
        "workflow_scratch_ownership",
        "accounting_interval_ms IS NULL OR "
        "accounting_interval_ms BETWEEN 100 AND 300000",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_accounting_status",
        "workflow_scratch_ownership",
        "accounting_status IS NULL OR accounting_status IN "
        "('AVAILABLE', 'UNAVAILABLE')",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_accounting_observation",
        "workflow_scratch_ownership",
        "(accounting_status IS NULL AND current_allocated_bytes IS NULL "
        "AND sampled_high_water_allocated_bytes IS NULL "
        "AND accounting_sampled_at IS NULL AND accounting_interval_ms IS NULL "
        "AND accounting_error_code IS NULL) OR "
        "(accounting_status = 'AVAILABLE' AND current_allocated_bytes IS NOT NULL "
        "AND accounting_sampled_at IS NOT NULL AND accounting_interval_ms IS NOT NULL "
        "AND accounting_error_code IS NULL AND "
        "(sampled_high_water_allocated_bytes IS NULL OR "
        "current_allocated_bytes <= sampled_high_water_allocated_bytes)) OR "
        "(accounting_status = 'UNAVAILABLE' AND current_allocated_bytes IS NULL "
        "AND accounting_sampled_at IS NOT NULL AND accounting_interval_ms IS NOT NULL "
        "AND accounting_error_code IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_workflow_scratch_accounting_error_code",
        "workflow_scratch_ownership",
        "accounting_error_code IS NULL OR "
        "length(accounting_error_code) BETWEEN 1 AND 128",
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_scratch_ownership IN ACCESS EXCLUSIVE MODE"
    ))
    populated = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_scratch_ownership WHERE "
        "current_allocated_bytes IS NOT NULL OR "
        "sampled_high_water_allocated_bytes IS NOT NULL OR "
        "accounting_sampled_at IS NOT NULL OR accounting_interval_ms IS NOT NULL OR "
        "accounting_status IS NOT NULL OR accounting_error_code IS NOT NULL"
    )).scalar_one()
    if populated:
        raise RuntimeError(
            "cannot downgrade while Attempt scratch allocation observations remain"
        )

    for name in (
        "ck_workflow_scratch_accounting_error_code",
        "ck_workflow_scratch_accounting_observation",
        "ck_workflow_scratch_accounting_status",
        "ck_workflow_scratch_accounting_interval",
        "ck_workflow_scratch_accounting_bytes",
    ):
        op.drop_constraint(name, "workflow_scratch_ownership", type_="check")
    for name in (
        "accounting_error_code",
        "accounting_status",
        "accounting_interval_ms",
        "accounting_sampled_at",
        "sampled_high_water_allocated_bytes",
        "current_allocated_bytes",
    ):
        op.drop_column("workflow_scratch_ownership", name)
