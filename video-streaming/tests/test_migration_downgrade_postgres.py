"""Exercise destructive Alembic downgrade guards against real PostgreSQL.

The test uses temporary tables with the production table/constraint/index names,
so the migration's SQL COUNT and Alembic DDL execute on PostgreSQL without
mutating the CI database's durable workflow schema.
"""
import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


MIGRATION_DIR = (
    Path(__file__).resolve().parents[1] / "migrations" / "versions"
)


def _load_migration(filename):
    spec = importlib.util.spec_from_file_location(
        "postgres_migration_" + filename.replace(".", "_"),
        str(MIGRATION_DIR / filename),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PostgresMigrationDowngradeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database_url = os.environ.get("WORKFLOW_DATABASE_URL")
        if not database_url:
            raise unittest.SkipTest(
                "WORKFLOW_DATABASE_URL is required for PostgreSQL migration tests"
            )
        cls.engine = create_engine(database_url, pool_pre_ping=True, future=True)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "engine"):
            cls.engine.dispose()

    def _exercise(self, filename, setup, insert, error, cleanup, postcondition):
        migration = _load_migration(filename)
        with self.engine.connect() as connection:
            for statement in setup:
                connection.execute(text(statement))
            connection.execute(text(insert))
            operations = Operations(MigrationContext.configure(connection))
            with patch.object(migration, "op", operations):
                with self.assertRaisesRegex(RuntimeError, error):
                    migration.downgrade()

                # The guard must fail before any destructive DDL. Removing the
                # sentinel then exercises the real PostgreSQL downgrade path.
                cleanup_statements = (
                    cleanup if isinstance(cleanup, (list, tuple)) else [cleanup]
                )
                for statement in cleanup_statements:
                    connection.execute(text(statement))
                migration.downgrade()

            self.assertTrue(connection.execute(text(postcondition)).scalar())
            connection.rollback()

    def test_all_destructive_guards_refuse_live_state_then_downgrade_empty_state(self):
        cases = (
            (
                "0006_job_tenant_ownership.py",
                [
                    """CREATE TEMP TABLE workflow_jobs (
                        id varchar(36) PRIMARY KEY,
                        owner_tenant_id varchar(255),
                        owner_issuer varchar(512),
                        owner_subject varchar(255),
                        created_at timestamp,
                        CONSTRAINT ck_workflow_job_owner_identity_complete CHECK (
                            (owner_tenant_id IS NULL AND owner_issuer IS NULL
                             AND owner_subject IS NULL) OR
                            (owner_tenant_id IS NOT NULL AND owner_issuer IS NOT NULL
                             AND owner_subject IS NOT NULL)
                        )
                    )""",
                    "CREATE INDEX ix_workflow_jobs_owner_tenant_created "
                    "ON workflow_jobs(owner_tenant_id, created_at)",
                ],
                "INSERT INTO workflow_jobs VALUES "
                "('job', 'tenant', 'issuer', 'subject', CURRENT_TIMESTAMP)",
                "owned Jobs",
                "DELETE FROM workflow_jobs",
                "SELECT NOT EXISTS (SELECT 1 FROM pg_attribute "
                "WHERE attrelid = to_regclass('pg_temp.workflow_jobs') "
                "AND attname = 'owner_tenant_id' AND NOT attisdropped)",
            ),
            (
                "0007_job_secret_store.py",
                [
                    """CREATE TEMP TABLE workflow_jobs (
                        id varchar(36),
                        owner_tenant_id varchar(255),
                        owner_issuer varchar(512),
                        owner_subject varchar(255),
                        CONSTRAINT uq_workflow_jobs_secret_owner UNIQUE
                        (id, owner_tenant_id, owner_issuer, owner_subject)
                    )""",
                    "CREATE TEMP TABLE workflow_job_secrets (secret_id varchar(64))",
                    "CREATE INDEX ix_workflow_job_secrets_scope "
                    "ON workflow_job_secrets(secret_id)",
                ],
                "INSERT INTO workflow_job_secrets VALUES ('secret-1')",
                "encrypted Job secrets",
                "DELETE FROM workflow_job_secrets",
                "SELECT to_regclass('pg_temp.workflow_job_secrets') IS NULL",
            ),
            (
                "0008_attempt_leases.py",
                [
                    """CREATE TEMP TABLE workflow_attempts (
                        id varchar(36),
                        state varchar(32),
                        lease_owner varchar(255),
                        lease_token_hash varchar(64),
                        lease_expires_at timestamptz,
                        heartbeat_at timestamptz,
                        CONSTRAINT ck_workflow_attempt_lease_complete CHECK (
                            (lease_owner IS NULL AND lease_token_hash IS NULL
                             AND lease_expires_at IS NULL AND heartbeat_at IS NULL)
                            OR
                            (lease_owner IS NOT NULL AND lease_token_hash IS NOT NULL
                             AND lease_expires_at IS NOT NULL AND heartbeat_at IS NOT NULL)
                        )
                    )""",
                    "CREATE INDEX ix_workflow_attempts_lease_expiry "
                    "ON workflow_attempts(state, lease_expires_at)",
                ],
                "INSERT INTO workflow_attempts VALUES "
                "('attempt', 'RUNNING', 'worker', 'token', "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
                "leased or",
                "DELETE FROM workflow_attempts",
                "SELECT NOT EXISTS (SELECT 1 FROM pg_attribute "
                "WHERE attrelid = to_regclass('pg_temp.workflow_attempts') "
                "AND attname = 'lease_owner' AND NOT attisdropped)",
            ),
            (
                "0009_transactional_outbox.py",
                [
                    "CREATE TEMP TABLE workflow_outbox (id varchar(36))",
                    "CREATE INDEX ix_workflow_outbox_ready "
                    "ON workflow_outbox(id)",
                    "CREATE INDEX ix_workflow_outbox_job_created "
                    "ON workflow_outbox(id)",
                ],
                "INSERT INTO workflow_outbox VALUES ('outbox-1')",
                "Outbox",
                "DELETE FROM workflow_outbox",
                "SELECT to_regclass('pg_temp.workflow_outbox') IS NULL",
            ),
            (
                "0011_tenant_job_quotas.py",
                [
                    """CREATE TEMP TABLE workflow_tenant_job_quota_policies (
                        tenant_id varchar(255) PRIMARY KEY,
                        max_active_jobs integer NOT NULL,
                        policy_version integer NOT NULL,
                        updated_at timestamptz NOT NULL,
                        CONSTRAINT ck_workflow_tenant_job_quota_nonnegative
                        CHECK (max_active_jobs >= 0)
                    )""",
                ],
                "INSERT INTO workflow_tenant_job_quota_policies "
                "VALUES ('tenant-a', 3, 1, CURRENT_TIMESTAMP)",
                "tenant quota policies",
                "DELETE FROM workflow_tenant_job_quota_policies",
                "SELECT to_regclass('pg_temp.workflow_tenant_job_quota_policies') IS NULL",
            ),
            (
                "0010_workflow_stage_dependencies.py",
                [
                    """CREATE TEMP TABLE workflow_stages (
                        id varchar(36),
                        workflow_id varchar(36),
                        CONSTRAINT uq_workflow_stage_id_workflow
                        UNIQUE (id, workflow_id)
                    )""",
                    """CREATE TEMP TABLE workflow_stage_dependencies (
                        stage_id varchar(36),
                        depends_on_stage_id varchar(36),
                        workflow_id varchar(36),
                        CONSTRAINT ck_workflow_stage_dependency_not_self
                        CHECK (stage_id <> depends_on_stage_id)
                    )""",
                    "CREATE INDEX ix_workflow_stage_dependencies_workflow "
                    "ON workflow_stage_dependencies(workflow_id, stage_id)",
                ],
                "INSERT INTO workflow_stage_dependencies "
                "VALUES ('stage-a', 'stage-b', 'workflow')",
                "dependency edges",
                "DELETE FROM workflow_stage_dependencies",
                "SELECT to_regclass('pg_temp.workflow_stage_dependencies') IS NULL",
            ),
            (
                "0018_cdn_delivery_telemetry.py",
                [
                    """CREATE TEMP TABLE cdn_delivery_events (
                        id varchar(36) PRIMARY KEY,
                        ingested_at timestamptz NOT NULL,
                        expires_at timestamptz NOT NULL,
                        CONSTRAINT ck_cdn_delivery_expiry
                        CHECK (expires_at > ingested_at)
                    )""",
                    "CREATE INDEX ix_cdn_delivery_job_source_time "
                    "ON cdn_delivery_events(id)",
                    "CREATE INDEX ix_cdn_delivery_stage_time "
                    "ON cdn_delivery_events(id)",
                    "CREATE INDEX ix_cdn_delivery_session_time "
                    "ON cdn_delivery_events(id)",
                    "CREATE INDEX ix_cdn_delivery_expiry "
                    "ON cdn_delivery_events(expires_at)",
                ],
                "INSERT INTO cdn_delivery_events "
                "VALUES ('delivery-1', CURRENT_TIMESTAMP, "
                "CURRENT_TIMESTAMP + INTERVAL '1 day')",
                "retained CDN delivery evidence",
                "DELETE FROM cdn_delivery_events",
                "SELECT to_regclass('pg_temp.cdn_delivery_events') IS NULL",
            ),
            (
                "0022_capacity_deferred_wakeup_reconciliation.py",
                [
                    """CREATE TEMP TABLE workflow_stages (
                        id varchar(36),
                        status varchar(24),
                        capacity_retry_not_before timestamptz,
                        capacity_retry_scan_after timestamptz,
                        capacity_wakeup_dead_at timestamptz,
                        capacity_wakeup_sequence integer,
                        capacity_deferral_stage_version integer,
                        capacity_retry_reason_codes jsonb,
                        capacity_deferral_count integer
                    )""",
                    "CREATE INDEX ix_workflow_stages_capacity_retry_due "
                    "ON workflow_stages(capacity_retry_not_before, status, id) "
                    "WHERE capacity_retry_not_before IS NOT NULL",
                    "CREATE INDEX ix_workflow_stages_capacity_retry_scan "
                    "ON workflow_stages(status, capacity_retry_not_before, "
                    "capacity_retry_scan_after, capacity_wakeup_dead_at)",
                ],
                "INSERT INTO workflow_stages "
                "(id, status, capacity_wakeup_dead_at) "
                "VALUES ('stage-1', 'RETRY_WAIT', CURRENT_TIMESTAMP)",
                "capacity wake-up recovery state exists",
                "DELETE FROM workflow_stages",
                "SELECT to_regclass('pg_temp.workflow_stages') IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM pg_attribute WHERE "
                "attrelid = to_regclass('pg_temp.workflow_stages') "
                "AND attname IN ('capacity_retry_not_before', "
                "'capacity_retry_scan_after', 'capacity_wakeup_dead_at', "
                "'capacity_wakeup_sequence', 'capacity_deferral_stage_version', "
                "'capacity_retry_reason_codes', 'capacity_deferral_count') "
                "AND NOT attisdropped)",
            ),
            (
                "0025_attempt_supervisor_scan.py",
                [
                    """CREATE TEMP TABLE workflow_attempts (
                        id varchar(36) PRIMARY KEY,
                        lease_owner varchar(255),
                        state varchar(24),
                        lease_expires_at timestamptz,
                        supervisor_scan_attempted_at timestamptz
                    )""",
                    "CREATE INDEX ix_workflow_attempts_supervisor_scan "
                    "ON workflow_attempts(lease_owner, state, lease_expires_at, "
                    "supervisor_scan_attempted_at)",
                ],
                "INSERT INTO workflow_attempts "
                "(id, lease_owner, state, supervisor_scan_attempted_at) "
                "VALUES ('attempt-1', 'worker-a', 'FAILED', CURRENT_TIMESTAMP)",
                "unreserved Attempt supervisor scan history",
                "DELETE FROM workflow_attempts",
                "SELECT to_regclass('pg_temp.workflow_attempts') IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM pg_attribute WHERE "
                "attrelid = to_regclass('pg_temp.workflow_attempts') "
                "AND attname = 'supervisor_scan_attempted_at' AND NOT attisdropped)",
            ),
            (
                "0024_attempt_scope_ownership.py",
                [
                    """CREATE TEMP TABLE workflow_attempt_scope_ownership (
                        id varchar(36) PRIMARY KEY,
                        worker_id varchar(255),
                        state varchar(24),
                        scan_retry_after timestamptz,
                        scan_attempted_at timestamptz
                    )""",
                    "CREATE INDEX ix_workflow_attempt_scope_ownership_scan "
                    "ON workflow_attempt_scope_ownership(worker_id, state, "
                    "scan_retry_after, scan_attempted_at)",
                ],
                "INSERT INTO workflow_attempt_scope_ownership "
                "(id, worker_id, state) VALUES ('scope-1', 'worker-a', 'CLEANUP_PENDING')",
                "durable Attempt scope ownership",
                "DELETE FROM workflow_attempt_scope_ownership",
                "SELECT to_regclass('pg_temp.workflow_attempt_scope_ownership') IS NULL",
            ),
            (
                "0023_attempt_term_receipts.py",
                [
                    """CREATE TEMP TABLE workflow_capacity_reservations (
                        id varchar(36),
                        state varchar(24),
                        lease_expires_at timestamptz,
                        termination_evidence_required boolean NOT NULL DEFAULT false,
                        supervisor_scan_attempted_at timestamptz
                    )""",
                    "CREATE INDEX ix_workflow_capacity_reservations_supervisor_scan "
                    "ON workflow_capacity_reservations(termination_evidence_required, state, "
                    "lease_expires_at, supervisor_scan_attempted_at)",
                    """CREATE TEMP TABLE workflow_attempt_termination_receipts (
                        id varchar(36) PRIMARY KEY,
                        attempt_id varchar(36),
                        job_id varchar(36),
                        created_at timestamptz,
                        receipt_sha256 varchar(64),
                        CONSTRAINT uq_workflow_attempt_termination_receipt_attempt
                        UNIQUE (attempt_id),
                        CONSTRAINT uq_workflow_attempt_termination_receipt_hash
                        UNIQUE (receipt_sha256)
                    )""",
                    "CREATE INDEX ix_workflow_attempt_termination_receipts_job_time "
                    "ON workflow_attempt_termination_receipts(job_id, created_at)",
                    """CREATE FUNCTION pg_temp.workflow_reject_attempt_termination_receipt_mutation()
                        RETURNS trigger LANGUAGE plpgsql AS
                        'BEGIN RAISE EXCEPTION ''append-only termination receipts''; END;'""",
                    """CREATE TRIGGER workflow_attempt_termination_receipts_append_only
                        BEFORE UPDATE OR DELETE ON workflow_attempt_termination_receipts
                        FOR EACH ROW EXECUTE FUNCTION
                        pg_temp.workflow_reject_attempt_termination_receipt_mutation()""",
                ],
                "INSERT INTO workflow_attempt_termination_receipts "
                "(id, attempt_id, job_id, created_at, receipt_sha256) "
                "VALUES ('receipt-1', 'attempt-1', 'job-1', CURRENT_TIMESTAMP, "
                "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')",
                "authenticated Attempt termination receipts",
                [
                    "ALTER TABLE workflow_attempt_termination_receipts "
                    "DISABLE TRIGGER workflow_attempt_termination_receipts_append_only",
                    "DELETE FROM workflow_attempt_termination_receipts",
                    "ALTER TABLE workflow_attempt_termination_receipts "
                    "ENABLE TRIGGER workflow_attempt_termination_receipts_append_only",
                ],
                "SELECT to_regclass('pg_temp.workflow_capacity_reservations') IS NOT NULL "
                "AND to_regclass('pg_temp.workflow_attempt_termination_receipts') IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM pg_attribute WHERE "
                "attrelid = to_regclass('pg_temp.workflow_capacity_reservations') "
                "AND attname IN ('supervisor_scan_attempted_at', "
                "'termination_evidence_required') AND NOT attisdropped) "
                "AND to_regprocedure('pg_temp.workflow_reject_attempt_termination_receipt_mutation()') IS NULL",
            ),
            (
                "0023_attempt_term_receipts.py",
                [
                    """CREATE TEMP TABLE workflow_capacity_reservations (
                        id varchar(36),
                        state varchar(24),
                        lease_expires_at timestamptz,
                        termination_evidence_required boolean NOT NULL DEFAULT false,
                        supervisor_scan_attempted_at timestamptz
                    )""",
                    "CREATE INDEX ix_workflow_capacity_reservations_supervisor_scan "
                    "ON workflow_capacity_reservations(termination_evidence_required, state, "
                    "lease_expires_at, supervisor_scan_attempted_at)",
                    """CREATE TEMP TABLE workflow_attempt_termination_receipts (
                        id varchar(36) PRIMARY KEY,
                        attempt_id varchar(36),
                        job_id varchar(36),
                        created_at timestamptz,
                        receipt_sha256 varchar(64),
                        CONSTRAINT uq_workflow_attempt_termination_receipt_attempt
                        UNIQUE (attempt_id),
                        CONSTRAINT uq_workflow_attempt_termination_receipt_hash
                        UNIQUE (receipt_sha256)
                    )""",
                    "CREATE INDEX ix_workflow_attempt_termination_receipts_job_time "
                    "ON workflow_attempt_termination_receipts(job_id, created_at)",
                    """CREATE FUNCTION pg_temp.workflow_reject_attempt_termination_receipt_mutation()
                        RETURNS trigger LANGUAGE plpgsql AS
                        'BEGIN RAISE EXCEPTION ''append-only termination receipts''; END;'""",
                    """CREATE TRIGGER workflow_attempt_termination_receipts_append_only
                        BEFORE UPDATE OR DELETE ON workflow_attempt_termination_receipts
                        FOR EACH ROW EXECUTE FUNCTION
                        pg_temp.workflow_reject_attempt_termination_receipt_mutation()""",
                ],
                "INSERT INTO workflow_capacity_reservations "
                "(id, state, lease_expires_at, termination_evidence_required, supervisor_scan_attempted_at) "
                "VALUES ('reservation-1', 'RECONCILE_REQUIRED', CURRENT_TIMESTAMP, "
                "false, CURRENT_TIMESTAMP)",
                "supervisor missing-scope scan history",
                "DELETE FROM workflow_capacity_reservations",
                "SELECT to_regclass('pg_temp.workflow_capacity_reservations') IS NOT NULL "
                "AND to_regclass('pg_temp.workflow_attempt_termination_receipts') IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM pg_attribute WHERE "
                "attrelid = to_regclass('pg_temp.workflow_capacity_reservations') "
                "AND attname IN ('supervisor_scan_attempted_at', "
                "'termination_evidence_required') AND NOT attisdropped) "
                "AND to_regprocedure('pg_temp.workflow_reject_attempt_termination_receipt_mutation()') IS NULL",
            ),
            (
                "0023_attempt_term_receipts.py",
                [
                    """CREATE TEMP TABLE workflow_capacity_reservations (
                        id varchar(36),
                        state varchar(24),
                        lease_expires_at timestamptz,
                        termination_evidence_required boolean NOT NULL DEFAULT false,
                        supervisor_scan_attempted_at timestamptz
                    )""",
                    "CREATE INDEX ix_workflow_capacity_reservations_supervisor_scan "
                    "ON workflow_capacity_reservations(termination_evidence_required, state, "
                    "lease_expires_at, supervisor_scan_attempted_at)",
                    """CREATE TEMP TABLE workflow_attempt_termination_receipts (
                        id varchar(36) PRIMARY KEY,
                        attempt_id varchar(36),
                        job_id varchar(36),
                        created_at timestamptz,
                        receipt_sha256 varchar(64),
                        CONSTRAINT uq_workflow_attempt_termination_receipt_attempt
                        UNIQUE (attempt_id),
                        CONSTRAINT uq_workflow_attempt_termination_receipt_hash
                        UNIQUE (receipt_sha256)
                    )""",
                    "CREATE INDEX ix_workflow_attempt_termination_receipts_job_time "
                    "ON workflow_attempt_termination_receipts(job_id, created_at)",
                    """CREATE FUNCTION pg_temp.workflow_reject_attempt_termination_receipt_mutation()
                        RETURNS trigger LANGUAGE plpgsql AS
                        'BEGIN RAISE EXCEPTION ''append-only termination receipts''; END;'""",
                    """CREATE TRIGGER workflow_attempt_termination_receipts_append_only
                        BEFORE UPDATE OR DELETE ON workflow_attempt_termination_receipts
                        FOR EACH ROW EXECUTE FUNCTION
                        pg_temp.workflow_reject_attempt_termination_receipt_mutation()""",
                ],
                "INSERT INTO workflow_capacity_reservations "
                "(id, state, lease_expires_at, termination_evidence_required) "
                "VALUES ('reservation-1', 'RECONCILE_REQUIRED', CURRENT_TIMESTAMP, true)",
                "cgroup termination evidence is required",
                "DELETE FROM workflow_capacity_reservations",
                "SELECT to_regclass('pg_temp.workflow_capacity_reservations') IS NOT NULL "
                "AND to_regclass('pg_temp.workflow_attempt_termination_receipts') IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM pg_attribute WHERE "
                "attrelid = to_regclass('pg_temp.workflow_capacity_reservations') "
                "AND attname IN ('supervisor_scan_attempted_at', "
                "'termination_evidence_required') AND NOT attisdropped) "
                "AND to_regprocedure('pg_temp.workflow_reject_attempt_termination_receipt_mutation()') IS NULL",
            ),
        )
        for case in cases:
            with self.subTest(migration=case[0]):
                self._exercise(*case)


if __name__ == "__main__":
    unittest.main()
