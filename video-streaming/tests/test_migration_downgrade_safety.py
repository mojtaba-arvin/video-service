"""Fail closed before destructive schema downgrades discard live state."""

import importlib.util
import os
import unittest
from unittest.mock import patch


MIGRATION_DIR = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "migrations", "versions",
)


class _ScalarResult:
    def __init__(self, count):
        self.count = count

    def scalar_one(self):
        return self.count

    def first(self):
        return None if self.count == 0 else (self.count,)


class _Connection:
    def __init__(self, count):
        self.count = count
        self.statements = []

    def execute(self, statement):
        self.statements.append(str(statement))
        return _ScalarResult(self.count)


class _Operations:
    def __init__(self, count):
        self.connection = _Connection(count)
        self.calls = []

    def get_bind(self):
        return self.connection

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.calls.append((name, args, kwargs))
        return record


class _SelectiveConnection:
    def __init__(self):
        self.statements = []

    def execute(self, statement):
        sql = str(statement)
        self.statements.append(sql)
        if "FROM workflow_jobs" in sql:
            return _ScalarResult(1)
        return _ScalarResult(0)


class _SelectiveOperations(_Operations):
    def __init__(self):
        self.connection = _SelectiveConnection()
        self.calls = []


def _load_migration(filename):
    path = os.path.join(MIGRATION_DIR, filename)
    spec = importlib.util.spec_from_file_location(
        "migration_" + filename.replace(".", "_"), path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DestructiveDowngradeGuardTests(unittest.TestCase):
    CASES = (
        ("0006_job_tenant_ownership.py", "workflow_jobs", "owned Jobs"),
        ("0007_job_secret_store.py", "workflow_job_secrets", "encrypted Job secrets"),
        ("0008_attempt_leases.py", "workflow_attempts", "Attempt lease state"),
        ("0009_transactional_outbox.py", "workflow_outbox", "workflow Outbox"),
        ("0010_workflow_stage_dependencies.py", "workflow_stage_dependencies", "dependency edges"),
        ("0011_tenant_job_quotas.py", "workflow_tenant_job_quota_policies", "tenant quota policies"),
        ("0013_creative_project_revisions.py", "workflow_creative_project_revisions", "immutable creative project revision history"),
        ("0014_creative_project_typed_references.py", "workflow_creative_project_revision_references", "creative project revision references"),
        ("0015_creative_asset_provenance.py", "workflow_creative_asset_provenance", "asset provenance"),
        ("0017_incremental_ingestion.py", "workflow_ingestions", "incremental ingestion"),
        ("0018_cdn_delivery_telemetry.py", "cdn_delivery_events", "retained CDN delivery evidence"),
        ("0019_workflow_capacity_reservations.py", "workflow_capacity_reservations", "capacity reservations"),
        ("0020_ingestion_revision.py", "workflow_workflows", "auto-dispatch disabled"),
        (
            "0022_capacity_deferred_wakeup_reconciliation.py",
            "workflow_stages",
            "capacity wake-up recovery state exists",
        ),
        (
            "0023_attempt_term_receipts.py",
            "workflow_attempt_termination_receipts",
            "authenticated Attempt termination receipts",
        ),
        (
            "0024_attempt_scope_ownership.py",
            "workflow_attempt_scope_ownership",
            "durable Attempt scope ownership",
        ),
        (
            "0025_attempt_supervisor_scan.py",
            "workflow_attempts",
            "unreserved Attempt supervisor scan history",
        ),
        (
            "0026_attempt_scratch_ownership.py",
            "workflow_attempt_scratch_ownership",
            "durable Attempt scratch ownership history",
        ),
        (
            "0027_host_local_scratch_reaper.py",
            "workflow_scratch_ownership",
            "ingestion-owned scratch records",
        ),
        (
            "0038_upload_admission_host_fencing.py",
            "workflow_upload_admission_host_fences",
            "host-fencing evidence remains",
        ),
        (
            "0040_tenant_submission_rate_limits.py",
            "workflow_tenant_job_quota_policies",
            "tenant submission rate-limit policy or audit history",
        ),
    )

    def test_migration_revision_ids_fit_alembic_version_column(self):
        migration = _load_migration("0040_tenant_submission_rate_limits.py")
        self.assertLessEqual(len(migration.revision), 32)

    def test_submission_rate_migration_preserves_unknown_historical_audit_values(self):
        migration = _load_migration("0040_tenant_submission_rate_limits.py")
        operations = _Operations(count=0)
        with patch.object(migration, "op", operations):
            migration.upgrade()

        added_columns = {
            args[0]: args[1]
            for name, args, _kwargs in operations.calls
            if name == "add_column"
        }
        policy_rate = added_columns["workflow_tenant_job_quota_policies"]
        audit_rate = added_columns["workflow_tenant_job_quota_audit"]
        self.assertFalse(policy_rate.nullable)
        self.assertEqual(str(policy_rate.server_default.arg).strip(), "60")
        self.assertTrue(audit_rate.nullable)
        self.assertIsNone(audit_rate.server_default)

    def test_scratch_upgrade_exposes_legacy_attempt_table_contract(self):
        migration = _load_migration("0027_host_local_scratch_reaper.py")
        operations = _Operations(count=0)
        with patch.object(migration, "op", operations):
            migration.upgrade()

        statements = [
            args[0]
            for name, args, _kwargs in operations.calls
            if name == "execute"
        ]
        self.assertTrue(any("CREATE VIEW workflow_attempt_scratch_ownership" in sql for sql in statements))
        self.assertTrue(any("CREATE FUNCTION workflow_attempt_scratch_ownership_compat()" in sql for sql in statements))
        self.assertTrue(any("CREATE TRIGGER workflow_attempt_scratch_ownership_compat_trigger" in sql for sql in statements))

    def test_scratch_downgrade_preserves_attempt_history_and_removes_compatibility_view(self):
        migration = _load_migration("0027_host_local_scratch_reaper.py")
        operations = _Operations(count=0)
        with patch.object(migration, "op", operations):
            migration.downgrade()

        statements = [
            statement
            for statement in operations.connection.statements
        ] + [
            args[0]
            for name, args, _kwargs in operations.calls
            if name == "execute"
        ]
        self.assertTrue(any("owner_kind != 'ATTEMPT'" in str(sql) for sql in statements))
        self.assertTrue(any("DROP VIEW workflow_attempt_scratch_ownership" in str(sql) for sql in statements))
        self.assertTrue(any(name == "rename_table" for name, _args, _kwargs in operations.calls))

    def test_ingestion_revision_upgrade_retains_rolling_deploy_defaults(self):
        migration = _load_migration("0020_ingestion_revision.py")
        operations = _Operations(count=0)
        with patch.object(migration, "op", operations):
            migration.upgrade()

        added_columns = {
            args[0]: args[1]
            for name, args, _kwargs in operations.calls
            if name == "add_column"
        }
        self.assertEqual(
            str(added_columns["workflow_workflows"].server_default.arg).lower(),
            "true",
        )
        self.assertEqual(
            str(added_columns["workflow_ingestions"].server_default.arg),
            "0",
        )
        self.assertFalse(
            any(name == "alter_column" for name, _args, _kwargs in operations.calls)
        )

    def test_downgrade_refuses_to_discard_existing_state(self):
        for filename, table, message in self.CASES:
            with self.subTest(migration=filename):
                migration = _load_migration(filename)
                operations = _Operations(count=1)
                with patch.object(migration, "op", operations):
                    with self.assertRaisesRegex(RuntimeError, message):
                        migration.downgrade()
                self.assertTrue(operations.connection.statements)
                if filename == "0023_attempt_term_receipts.py":
                    self.assertIn(
                        "LOCK TABLE workflow_capacity_reservations",
                        operations.connection.statements[0],
                    )
                    self.assertIn(
                        "LOCK TABLE workflow_attempt_termination_receipts",
                        operations.connection.statements[1],
                    )
                else:
                    self.assertIn(table, operations.connection.statements[0])
                if filename == "0019_workflow_capacity_reservations.py":
                    self.assertIn(
                        "LOCK TABLE workflow_capacity_reservations",
                        operations.connection.statements[0],
                    )
                if filename == "0020_ingestion_revision.py":
                    self.assertIn(
                        "LOCK TABLE workflow_workflows, workflow_ingestions",
                        operations.connection.statements[0],
                    )
                if filename in (
                    "0015_creative_asset_provenance.py",
                    "0017_incremental_ingestion.py",
                ):
                    self.assertEqual(len(operations.calls), 1)
                    self.assertEqual(operations.calls[0][0], "execute")
                    self.assertIn("LOCK TABLE", operations.calls[0][1][0])
                else:
                    self.assertEqual(operations.calls, [])

    def test_provenance_downgrade_refuses_pinned_jobs(self):
        migration = _load_migration("0015_creative_asset_provenance.py")
        operations = _SelectiveOperations()
        with patch.object(migration, "op", operations):
            with self.assertRaisesRegex(RuntimeError, "ProjectRevision pins"):
                migration.downgrade()
        self.assertEqual(len(operations.connection.statements), 2)
        self.assertIn("workflow_jobs", operations.connection.statements[1])
        self.assertEqual(len(operations.calls), 1)
        self.assertEqual(operations.calls[0][0], "execute")
        self.assertIn("LOCK TABLE", operations.calls[0][1][0])

    def test_supervisor_scan_history_also_blocks_downgrade(self):
        class ScanHistoryConnection:
            def __init__(self):
                self.statements = []

            def execute(self, statement):
                sql = str(statement)
                self.statements.append(sql)
                if "FROM workflow_attempt_termination_receipts" in sql:
                    return _ScalarResult(0)
                return _ScalarResult(1)

        class ScanHistoryOperations(_Operations):
            def __init__(self):
                self.connection = ScanHistoryConnection()
                self.calls = []

        migration = _load_migration("0023_attempt_term_receipts.py")
        operations = ScanHistoryOperations()
        with patch.object(migration, "op", operations):
            with self.assertRaisesRegex(
                    RuntimeError, "supervisor missing-scope scan history"):
                migration.downgrade()

        self.assertEqual(len(operations.connection.statements), 4)
        self.assertIn(
            "LOCK TABLE workflow_capacity_reservations",
            operations.connection.statements[0],
        )
        self.assertIn(
            "LOCK TABLE workflow_attempt_termination_receipts",
            operations.connection.statements[1],
        )
        self.assertIn(
            "FROM workflow_attempt_termination_receipts",
            operations.connection.statements[2],
        )
        self.assertIn(
            "supervisor_scan_attempted_at",
            operations.connection.statements[3],
        )
        self.assertEqual(operations.calls, [])

    def test_empty_state_preserves_normal_downgrade_path(self):
        for filename, table, _ in self.CASES:
            with self.subTest(migration=filename):
                migration = _load_migration(filename)
                operations = _Operations(count=0)
                with patch.object(migration, "op", operations):
                    migration.downgrade()
                self.assertTrue(operations.connection.statements)
                self.assertTrue(operations.calls)


if __name__ == "__main__":
    unittest.main()
