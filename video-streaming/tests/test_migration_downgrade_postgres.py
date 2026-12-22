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
from uuid import uuid4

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

    def _prepare_0027_scratch_schema(self, connection):
        schema = "scratch_migration_" + uuid4().hex
        connection.execute(text('CREATE SCHEMA "{}"'.format(schema)))
        connection.execute(text(
            'SET LOCAL search_path TO "{}", public'.format(schema)
        ))
        connection.execute(text(
            """CREATE TABLE workflow_attempts (
                id varchar(36) PRIMARY KEY,
                stage_id varchar(36) NOT NULL,
                CONSTRAINT uq_workflow_attempt_id_stage
                    UNIQUE (id, stage_id)
            )"""
        ))
        connection.execute(text(
            "CREATE TABLE workflow_ingestions (id varchar(36) PRIMARY KEY)"
        ))
        migration_26 = _load_migration("0026_attempt_scratch_ownership.py")
        migration_27 = _load_migration("0027_host_local_scratch_reaper.py")
        operations = Operations(MigrationContext.configure(connection))
        with patch.object(migration_26, "op", operations):
            migration_26.upgrade()
        return migration_27, operations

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


    def test_0027_legacy_attempt_view_supports_previous_worker_dml(self):
        with self.engine.connect() as connection:
            try:
                migration, operations = self._prepare_0027_scratch_schema(
                    connection
                )
                connection.execute(text(
                    "INSERT INTO workflow_attempts (id, stage_id) "
                    "VALUES ('attempt-1', 'stage-1')"
                ))
                with patch.object(migration, "op", operations):
                    migration.upgrade()

                lease_hash = "a" * 64
                inserted_id = connection.execute(
                    text(
                        """INSERT INTO workflow_attempt_scratch_ownership (
                            id, attempt_id, purpose, root_path, root_device,
                            root_inode, child_name, child_device, child_inode,
                            worker_id, boot_id, lease_identity_sha256, state,
                            cleanup_attempts, last_error_code, registered_at,
                            updated_at, cleanup_completed_at
                        ) VALUES (
                            :id, :attempt_id, 'input', '/tmp/scratch', 1, 2,
                            'attempt-child', NULL, NULL, 'legacy-worker',
                            'legacy-boot', :lease_hash, 'ALLOCATING', 0, NULL,
                            CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL
                        ) RETURNING id"""
                    ),
                    {
                        "id": "legacy-scratch",
                        "attempt_id": "attempt-1",
                        "lease_hash": lease_hash,
                    },
                ).scalar_one()
                self.assertEqual(inserted_id, "legacy-scratch")

                row = connection.execute(
                    text(
                        "SELECT state, child_device, child_inode "
                        "FROM workflow_attempt_scratch_ownership WHERE id=:id"
                    ),
                    {"id": inserted_id},
                ).one()
                self.assertEqual(row.state, "ALLOCATING")
                self.assertIsNone(row.child_device)
                self.assertIsNone(row.child_inode)

                connection.execute(
                    text(
                        """UPDATE workflow_attempt_scratch_ownership
                        SET child_device=11, child_inode=22, state='ACTIVE',
                            updated_at=CURRENT_TIMESTAMP
                        WHERE id=:id"""
                    ),
                    {"id": inserted_id},
                )
                connection.execute(
                    text(
                        """UPDATE workflow_attempt_scratch_ownership
                        SET state='CLEANUP_PENDING', cleanup_attempts=1,
                            last_error_code='cleanup_retry',
                            updated_at=CURRENT_TIMESTAMP
                        WHERE id=:id"""
                    ),
                    {"id": inserted_id},
                )
                connection.execute(
                    text(
                        """UPDATE workflow_attempt_scratch_ownership
                        SET state='CLEANED', cleanup_completed_at=CURRENT_TIMESTAMP,
                            last_error_code=NULL, updated_at=CURRENT_TIMESTAMP
                        WHERE id=:id"""
                    ),
                    {"id": inserted_id},
                )
                row = connection.execute(
                    text(
                        "SELECT state, child_device, child_inode "
                        "FROM workflow_attempt_scratch_ownership WHERE id=:id"
                    ),
                    {"id": inserted_id},
                ).one()
                self.assertEqual(row.state, "CLEANED")
                self.assertEqual((row.child_device, row.child_inode), (11, 22))

                base = connection.execute(
                    text(
                        """SELECT owner_kind, owner_id, stage_id, attempt_id
                        FROM workflow_scratch_ownership WHERE id=:id"""
                    ),
                    {"id": inserted_id},
                ).one()
                self.assertEqual(
                    tuple(base),
                    ("ATTEMPT", "attempt-1", "stage-1", "attempt-1"),
                )

                connection.execute(
                    text(
                        "DELETE FROM workflow_attempt_scratch_ownership WHERE id=:id"
                    ),
                    {"id": inserted_id},
                )
                self.assertEqual(
                    connection.execute(
                        text(
                            "SELECT COUNT(*) FROM workflow_scratch_ownership "
                            "WHERE id=:id"
                        ),
                        {"id": inserted_id},
                    ).scalar_one(),
                    0,
                )
            finally:
                connection.rollback()

    def test_0027_downgrade_preserves_missing_outcome_for_both_identity_shapes(self):
        with self.engine.connect() as connection:
            try:
                migration, operations = self._prepare_0027_scratch_schema(
                    connection
                )
                connection.execute(text(
                    "INSERT INTO workflow_attempts (id, stage_id) "
                    "VALUES ('attempt-1', 'stage-1')"
                ))
                with patch.object(migration, "op", operations):
                    migration.upgrade()

                lease_hash = "b" * 64
                for (
                    record_id, child_name, child_device, child_inode,
                    last_error_code,
                ) in (
                    ("missing-no-child", "missing-no-child", None, None, None),
                    (
                        "missing-with-child", "missing-with-child", 11, 22,
                        "scratch_child_missing",
                    ),
                ):
                    connection.execute(
                        text(
                            """INSERT INTO workflow_scratch_ownership (
                                id, owner_kind, owner_id, attempt_id, stage_id,
                                ingestion_id, purpose, root_path, root_device,
                                root_inode, child_name, child_device, child_inode,
                                worker_id, boot_id, lease_identity_sha256, state,
                                cleanup_attempts, last_error_code, registered_at,
                                updated_at, cleanup_completed_at
                            ) VALUES (
                                :id, 'ATTEMPT', 'attempt-1', 'attempt-1',
                                'stage-1', NULL, 'input', '/tmp/scratch', 1, 2,
                                :child_name, :child_device, :child_inode,
                                'legacy-worker', 'legacy-boot', :lease_hash,
                                'MISSING', 0, :last_error_code,
                                CURRENT_TIMESTAMP, CURRENT_TIMESTAMP,
                                CURRENT_TIMESTAMP
                            )"""
                        ),
                        {
                            "id": record_id,
                            "child_name": child_name,
                            "child_device": child_device,
                            "child_inode": child_inode,
                            "last_error_code": last_error_code,
                            "lease_hash": lease_hash,
                        },
                    )

                with patch.object(migration, "op", operations):
                    migration.downgrade()

                rows = {
                    row.id: row
                    for row in connection.execute(
                        text(
                            """SELECT id, state, child_device, child_inode,
                                last_error_code
                            FROM workflow_attempt_scratch_ownership"""
                        )
                    )
                }
                without_identity = rows["missing-no-child"]
                self.assertEqual(without_identity.state, "QUARANTINED")
                self.assertIsNone(without_identity.child_device)
                self.assertIsNone(without_identity.child_inode)
                self.assertEqual(
                    without_identity.last_error_code, "scratch_child_missing"
                )

                with_identity = rows["missing-with-child"]
                self.assertEqual(with_identity.state, "CLEANED")
                self.assertEqual(
                    (with_identity.child_device, with_identity.child_inode),
                    (11, 22),
                )
                self.assertEqual(
                    with_identity.last_error_code, "scratch_child_missing"
                )
            finally:
                connection.rollback()


    def test_0038_host_fence_audit_is_append_only_and_downgrade_refuses_live_evidence(self):
        migration = _load_migration("0038_upload_admission_host_fencing.py")
        schema = "scratch_upload_fence_" + uuid4().hex
        with self.engine.connect() as connection:
            try:
                connection.execute(text('CREATE SCHEMA "{}"'.format(schema)))
                connection.execute(text(
                    'SET LOCAL search_path TO "{}", public'.format(schema)
                ))
                connection.execute(text(
                    """CREATE TABLE workflow_upload_admission_requests (
                        id varchar(36) PRIMARY KEY,
                        attempt_number integer NOT NULL,
                        attempts integer NOT NULL,
                        generation integer NOT NULL,
                        worker_id varchar(255),
                        boot_id varchar(64),
                        state varchar(24) NOT NULL,
                        lease_expires_at timestamptz,
                        CONSTRAINT ck_workflow_upload_admission_counters
                        CHECK (attempt_number >= 0 AND attempts >= 0
                               AND generation >= 0)
                    )"""
                ))
                operations = Operations(MigrationContext.configure(connection))
                with patch.object(migration, "op", operations):
                    migration.upgrade()

                    connection.execute(text(
                        """INSERT INTO workflow_upload_admission_requests (
                            id, attempt_number, attempts, generation, worker_id,
                            boot_id, state, lease_expires_at, owner_fence_epoch,
                            last_heartbeat_at
                        ) VALUES (
                            'request-1', 0, 1, 1, 'worker-a', 'boot-a',
                            'RESERVED', CURRENT_TIMESTAMP + INTERVAL '1 hour',
                            1, CURRENT_TIMESTAMP
                        )"""
                    ))
                    connection.execute(text(
                        """INSERT INTO workflow_upload_admission_host_fence_counters
                        (worker_id, fence_epoch, updated_at)
                        VALUES ('worker-a', 1, CURRENT_TIMESTAMP)"""
                    ))
                    connection.execute(text(
                        """INSERT INTO workflow_upload_admission_host_fences (
                            id, worker_id, boot_id, fence_epoch, operator_id,
                            reason, evidence_ref, fenced_at
                        ) VALUES (
                            'fence-1', 'worker-a', 'boot-a', 1, 'operator',
                            'host termination verified', 'INC-582-1',
                            CURRENT_TIMESTAMP
                        )"""
                    ))

                    savepoint = connection.begin_nested()
                    try:
                        with self.assertRaises(Exception):
                            connection.execute(text(
                                "UPDATE workflow_upload_admission_host_fences "
                                "SET reason='rewritten' WHERE id='fence-1'"
                            ))
                    finally:
                        savepoint.rollback()

                    with self.assertRaisesRegex(
                        RuntimeError, "host-fencing evidence remains"
                    ):
                        migration.downgrade()

                    connection.execute(text(
                        "TRUNCATE TABLE workflow_upload_admission_host_fences, "
                        "workflow_upload_admission_host_fence_counters"
                    ))
                    connection.execute(text(
                        """UPDATE workflow_upload_admission_requests
                        SET owner_fence_epoch=0, last_heartbeat_at=NULL
                        WHERE id='request-1'"""
                    ))
                    migration.downgrade()

                self.assertTrue(connection.execute(text(
                    """SELECT to_regclass(:fences_table) IS NULL
                    AND to_regclass(:counters_table) IS NULL
                    AND NOT EXISTS (
                        SELECT 1 FROM pg_attribute
                        WHERE attrelid = to_regclass(:requests_table)
                        AND attname IN ('owner_fence_epoch', 'last_heartbeat_at')
                        AND NOT attisdropped
                    )"""
                ), {
                    "fences_table": schema + ".workflow_upload_admission_host_fences",
                    "counters_table": schema + ".workflow_upload_admission_host_fence_counters",
                    "requests_table": schema + ".workflow_upload_admission_requests",
                }).scalar())
            finally:
                connection.rollback()


    def test_0039_scratch_usage_observations_are_retained_on_downgrade(self):
        migration = _load_migration("0039_attempt_scratch_usage_observations.py")
        schema = "scratch_usage_migration_" + uuid4().hex
        with self.engine.connect() as connection:
            try:
                connection.execute(text('CREATE SCHEMA "{}"'.format(schema)))
                connection.execute(text(
                    'SET LOCAL search_path TO "{}", public'.format(schema)
                ))
                connection.execute(text(
                    "CREATE TABLE workflow_scratch_ownership (id varchar(36) PRIMARY KEY)"
                ))
                operations = Operations(MigrationContext.configure(connection))
                with patch.object(migration, "op", operations):
                    migration.upgrade()
                    connection.execute(text(
                        """INSERT INTO workflow_scratch_ownership (
                            id, current_allocated_bytes,
                            sampled_high_water_allocated_bytes,
                            accounting_sampled_at, accounting_interval_ms,
                            accounting_status, accounting_error_code
                        ) VALUES (
                            'scratch-1', 4096, 8192, CURRENT_TIMESTAMP,
                            1000, 'AVAILABLE', NULL
                        )"""
                    ))
                    with self.assertRaisesRegex(RuntimeError, "observations remain"):
                        migration.downgrade()

                    connection.execute(text(
                        "DELETE FROM workflow_scratch_ownership WHERE id='scratch-1'"
                    ))
                    migration.downgrade()

                self.assertTrue(connection.execute(text(
                    """SELECT NOT EXISTS (
                        SELECT 1 FROM pg_attribute
                        WHERE attrelid = to_regclass(:table_name)
                        AND attname IN (
                            'current_allocated_bytes',
                            'sampled_high_water_allocated_bytes',
                            'accounting_sampled_at',
                            'accounting_interval_ms',
                            'accounting_status',
                            'accounting_error_code'
                        )
                        AND NOT attisdropped
                    )"""
                ), {"table_name": schema + ".workflow_scratch_ownership"}).scalar())
            finally:
                connection.rollback()


if __name__ == "__main__":
    unittest.main()
