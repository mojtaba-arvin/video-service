import unittest

from sqlalchemy import CheckConstraint, UniqueConstraint

from video_streaming.workflows.repository import (
    Base,
    CapacityPoolAuditRecord,
    CapacityPoolRecord,
    CapacityReservationRecord,
    TenantCapacityPolicyRecord,
)


class CapacityReservationSchemaTests(unittest.TestCase):
    def test_capacity_reservation_tables_are_registered_with_base_metadata(self):
        self.assertTrue(
            {
                "workflow_capacity_pools",
                "workflow_capacity_pool_audit",
                "workflow_tenant_capacity_policies",
                "workflow_capacity_reservations",
                "workflow_tenant_dispatch_cursors",
            }.issubset(Base.metadata.tables)
        )

    def test_capacity_pools_fail_closed_and_keep_unsupported_adapters_disabled(self):
        table = CapacityPoolRecord.__table__
        self.assertIs(table.c.enabled.default.arg, False)
        self.assertTrue(
            any(
                isinstance(constraint, CheckConstraint)
                and "pool_kind = 'CPU' OR enabled = false"
                in str(constraint.sqltext)
                for constraint in table.constraints
            )
        )

    def test_capacity_pool_changes_have_an_append_only_operator_audit(self):
        table = CapacityPoolAuditRecord.__table__
        self.assertTrue(
            {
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
        )
        self.assertFalse(table.c.reason.nullable)
        self.assertFalse(table.c.operator_issuer.nullable)
        self.assertFalse(table.c.operator_subject.nullable)
        self.assertTrue(
            any(
                index.name == "ix_workflow_capacity_pool_audit_pool_created"
                for index in table.indexes
            )
        )

    def test_tenant_capacity_policy_rejects_negative_attempt_or_cpu_budgets(self):
        table = TenantCapacityPolicyRecord.__table__
        checks = [
            str(constraint.sqltext)
            for constraint in table.constraints
            if isinstance(constraint, CheckConstraint)
        ]
        self.assertIn("max_active_attempts >= 0", checks)
        self.assertIn("max_cpu_units >= 0", checks)

    def test_capacity_reservation_is_unique_per_attempt_and_lease_fenced(self):
        table = CapacityReservationRecord.__table__
        unique_attempt = any(
            isinstance(constraint, UniqueConstraint)
            and tuple(column.name for column in constraint.columns) == ("attempt_id",)
            for constraint in table.constraints
        )
        foreign_key_pairs = {
            constraint.name: tuple(
                (
                    element.parent.name,
                    element.column.table.name,
                    element.column.name,
                )
                for element in constraint.elements
            )
            for constraint in table.foreign_key_constraints
        }
        self.assertTrue(unique_attempt)
        self.assertEqual(
            foreign_key_pairs[
                "fk_workflow_capacity_reservation_job_tenant"
            ],
            (
                ("job_id", "workflow_jobs", "id"),
                ("tenant_id", "workflow_jobs", "owner_tenant_id"),
            ),
        )
        self.assertEqual(
            foreign_key_pairs[
                "fk_workflow_capacity_reservation_workflow_job"
            ],
            (
                ("workflow_id", "workflow_workflows", "id"),
                ("job_id", "workflow_workflows", "job_id"),
            ),
        )
        self.assertEqual(
            foreign_key_pairs[
                "fk_workflow_capacity_reservation_stage_workflow"
            ],
            (
                ("stage_id", "workflow_stages", "id"),
                ("workflow_id", "workflow_stages", "workflow_id"),
            ),
        )
        self.assertEqual(
            foreign_key_pairs[
                "fk_workflow_capacity_reservation_attempt_stage"
            ],
            (
                ("attempt_id", "workflow_attempts", "id"),
                ("stage_id", "workflow_attempts", "stage_id"),
            ),
        )
        self.assertEqual(
            foreign_key_pairs[
                "fk_workflow_capacity_reservation_pool"
            ],
            (("pool_id", "workflow_capacity_pools", "pool_id"),),
        )
        self.assertFalse(table.c.lease_owner.nullable)
        self.assertFalse(table.c.lease_token_hash.nullable)
        self.assertFalse(table.c.lease_expires_at.nullable)
