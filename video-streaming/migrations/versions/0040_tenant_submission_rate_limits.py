"""Add durable per-tenant rolling submission rate limits to job admission.

Revision ID: 0040_tenant_submission_rate_limits
Revises: 0039_attempt_scratch_usage
"""
from alembic import op
import sqlalchemy as sa


revision = "0040_tenant_submission_rate_limits"
down_revision = "0039_attempt_scratch_usage"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workflow_tenant_job_quota_policies",
        sa.Column(
            "max_submissions_per_minute",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("60"),
        ),
    )
    op.create_check_constraint(
        "ck_workflow_tenant_job_quota_rate_positive",
        "workflow_tenant_job_quota_policies",
        "max_submissions_per_minute >= 1",
    )
    op.add_column(
        "workflow_tenant_job_quota_audit",
        sa.Column(
            "previous_max_submissions_per_minute",
            sa.Integer(),
            nullable=True,
        ),
    )
    op.add_column(
        "workflow_tenant_job_quota_audit",
        sa.Column(
            "max_submissions_per_minute",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("60"),
        ),
    )
    op.create_check_constraint(
        "ck_workflow_tenant_job_quota_audit_rate_positive",
        "workflow_tenant_job_quota_audit",
        "max_submissions_per_minute >= 1",
    )
    op.create_check_constraint(
        "ck_workflow_tenant_job_quota_audit_previous_rate_positive",
        "workflow_tenant_job_quota_audit",
        "previous_max_submissions_per_minute IS NULL OR previous_max_submissions_per_minute >= 1",
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE workflow_tenant_job_quota_policies, "
        "workflow_tenant_job_quota_audit IN ACCESS EXCLUSIVE MODE"
    ))
    customized_policies = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_tenant_job_quota_policies "
        "WHERE max_submissions_per_minute <> 60"
    )).scalar_one()
    audit_events = bind.execute(sa.text(
        "SELECT COUNT(*) FROM workflow_tenant_job_quota_audit"
    )).scalar_one()
    if customized_policies or audit_events:
        raise RuntimeError(
            "Refusing to remove tenant submission rate-limit policy or audit "
            "history while configured values or audit events exist"
        )

    op.drop_constraint(
        "ck_workflow_tenant_job_quota_audit_previous_rate_positive",
        "workflow_tenant_job_quota_audit",
        type_="check",
    )
    op.drop_constraint(
        "ck_workflow_tenant_job_quota_audit_rate_positive",
        "workflow_tenant_job_quota_audit",
        type_="check",
    )
    op.drop_column(
        "workflow_tenant_job_quota_audit",
        "max_submissions_per_minute",
    )
    op.drop_column(
        "workflow_tenant_job_quota_audit",
        "previous_max_submissions_per_minute",
    )
    op.drop_constraint(
        "ck_workflow_tenant_job_quota_rate_positive",
        "workflow_tenant_job_quota_policies",
        type_="check",
    )
    op.drop_column(
        "workflow_tenant_job_quota_policies",
        "max_submissions_per_minute",
    )
