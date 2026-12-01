from sqlalchemy import CheckConstraint, UniqueConstraint

from video_streaming.workflows.repository import (
    Base,
    CapacityPoolAuditRecord,
    CapacityPoolRecord,
    CapacityReservationRecord,
    TenantCapacityPolicyRecord,
)


def test_capacity_reservation_tables_are_registered_with_base_metadata():
    assert {
        "workflow_capacity_pools",
        "workflow_capacity_pool_audit",
        "workflow_tenant_capacity_policies",
        "workflow_capacity_reservations",
    }.issubset(Base.metadata.tables)


def test_capacity_pools_fail_closed_and_keep_unsupported_adapters_disabled():
    table = CapacityPoolRecord.__table__
    assert table.c.enabled.default.arg is False
    assert any(
        isinstance(constraint, CheckConstraint)
        and "pool_kind = 'CPU' OR enabled = false" in str(constraint.sqltext)
        for constraint in table.constraints
    )


def test_capacity_pool_changes_have_an_append_only_operator_audit():
    table = CapacityPoolAuditRecord.__table__
    assert {
        "pool_id",
        "operator_issuer",
        "operator_subject",
        "reason",
        "previous_cpu_capacity_units",
        "previous_enabled",
        "cpu_capacity_units",
        "enabled",
        "policy_version",
    }.issubset(table.c.keys())
    assert table.c.reason.nullable is False
    assert table.c.operator_issuer.nullable is False
    assert table.c.operator_subject.nullable is False
    assert any(
        index.name == "ix_workflow_capacity_pool_audit_pool_created"
        for index in table.indexes
    )


def test_tenant_capacity_policy_rejects_negative_attempt_or_cpu_budgets():
    table = TenantCapacityPolicyRecord.__table__
    checks = [
        str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    ]
    assert "max_active_attempts >= 0" in checks
    assert "max_cpu_units >= 0" in checks


def test_capacity_reservation_is_unique_per_attempt_and_lease_fenced():
    table = CapacityReservationRecord.__table__
    unique_attempt = any(
        isinstance(constraint, UniqueConstraint)
        and tuple(column.name for column in constraint.columns) == ("attempt_id",)
        for constraint in table.constraints
    )
    foreign_key_targets = {
        element.target_fullname
        for constraint in table.foreign_key_constraints
        for element in constraint.elements
    }
    assert unique_attempt
    assert {
        "workflow_jobs.id",
        "workflow_jobs.owner_tenant_id",
        "workflow_workflows.id",
        "workflow_workflows.job_id",
        "workflow_stages.id",
        "workflow_stages.workflow_id",
        "workflow_attempts.id",
        "workflow_attempts.stage_id",
        "workflow_capacity_pools.pool_id",
    }.issubset(foreign_key_targets)
    assert table.c.lease_owner.nullable is False
    assert table.c.lease_token_hash.nullable is False
    assert table.c.lease_expires_at.nullable is False
