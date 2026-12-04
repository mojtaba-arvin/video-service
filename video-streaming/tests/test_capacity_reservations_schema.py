import os
import unittest
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import CheckConstraint, UniqueConstraint, create_engine, text
from sqlalchemy.exc import DBAPIError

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
            tuple(
                (element.parent.name, element.target_fullname)
                for element in constraint.elements
            )
            for constraint in table.foreign_key_constraints
        }
        self.assertTrue(unique_attempt)
        expected_foreign_key_pairs = {
            (
                ("job_id", "workflow_jobs.id"),
                ("tenant_id", "workflow_jobs.owner_tenant_id"),
            ),
            (
                ("workflow_id", "workflow_workflows.id"),
                ("job_id", "workflow_workflows.job_id"),
            ),
            (
                ("stage_id", "workflow_stages.id"),
                ("workflow_id", "workflow_stages.workflow_id"),
            ),
            (
                ("attempt_id", "workflow_attempts.id"),
                ("stage_id", "workflow_attempts.stage_id"),
            ),
            (("pool_id", "workflow_capacity_pools.pool_id"),),
        }
        self.assertTrue(expected_foreign_key_pairs.issubset(foreign_key_pairs))
        self.assertFalse(table.c.lease_owner.nullable)
        self.assertFalse(table.c.lease_token_hash.nullable)
        self.assertFalse(table.c.lease_expires_at.nullable)

    @unittest.skipUnless(
        os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
        "append-only audit triggers require migrated PostgreSQL",
    )
    def test_capacity_audit_tables_reject_update_and_delete(self):
        engine = create_engine(
            os.environ["WORKFLOW_DATABASE_URL"], pool_pre_ping=True, future=True
        )
        now = datetime.now(timezone.utc)
        pool_audit_id = str(uuid4())
        tenant_audit_id = str(uuid4())
        tenant_id = "audit-immutable-" + str(uuid4())
        try:
            with engine.connect() as connection:
                transaction = connection.begin()
                connection.execute(text("""
                    INSERT INTO workflow_capacity_pool_audit (
                        id, pool_id, pool_kind, operator_issuer,
                        operator_subject, reason, previous_cpu_capacity_units,
                        previous_enabled, cpu_capacity_units, enabled,
                        policy_version, created_at
                    ) VALUES (
                        :id, :pool_id, 'CPU', 'test-issuer', 'test-subject',
                        'immutability test', NULL, NULL, 1, false, 1, :created_at
                    )
                """), {
                    "id": pool_audit_id,
                    "pool_id": "audit-pool-" + pool_audit_id,
                    "created_at": now,
                })
                connection.execute(text("""
                    INSERT INTO workflow_tenant_capacity_policy_audit (
                        id, tenant_id, operator_issuer, operator_subject,
                        reason, previous_max_active_attempts,
                        previous_max_cpu_units, max_active_attempts,
                        max_cpu_units, policy_version, created_at
                    ) VALUES (
                        :id, :tenant_id, 'test-issuer', 'test-subject',
                        'immutability test', NULL, NULL, 1, 1, 1, :created_at
                    )
                """), {
                    "id": tenant_audit_id,
                    "tenant_id": tenant_id,
                    "created_at": now,
                })
                cases = (
                    (
                        "workflow_capacity_pool_audit",
                        pool_audit_id,
                    ),
                    (
                        "workflow_tenant_capacity_policy_audit",
                        tenant_audit_id,
                    ),
                )
                for table_name, row_id in cases:
                    for statement in (
                        "UPDATE {} SET reason = 'mutated' WHERE id = :id".format(
                            table_name
                        ),
                        "DELETE FROM {} WHERE id = :id".format(table_name),
                    ):
                        savepoint = connection.begin_nested()
                        with self.assertRaisesRegex(
                                DBAPIError, "capacity audit records are append-only"
                        ):
                            connection.execute(text(statement), {"id": row_id})
                        savepoint.rollback()
                transaction.rollback()
        finally:
            engine.dispose()
