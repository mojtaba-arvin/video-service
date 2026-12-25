"""Durable node-claim, dependency, cancellation and idempotency tests."""

import os
import shutil
import tempfile
import unittest
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from dataclasses import replace
from unittest import mock
from unittest.mock import patch
from datetime import timedelta, timezone
from uuid import uuid4

from sqlalchemy import create_engine, delete, event, text, update, select, func, or_
from sqlalchemy.exc import DBAPIError

from video_streaming import settings
from video_streaming.execution.attempt_scratch import attempt_temporary_directory
from video_streaming.execution.errors import ProcessTreeTerminationError
from video_streaming.execution.scratch_reaper import AttemptScratchReaper
from video_streaming.workflows.execution_plan import PLAN_OPERATIONS
from video_streaming.workflows.domain import (
    ALLOWED_STAGE_TRANSITIONS,
    AttemptLeaseLost,
    AttemptState,
    CapacityUnavailable,
    JobState,
    InvalidStateTransition,
    StageState,
)
from video_streaming.workflows.executor import WorkflowNodeExecutor
from video_streaming.workflows.errors import PermanentOperationError
from video_streaming.workflows.repository import (
    AttemptRecord,
    AttemptScratchOwnershipRecord,
    AttemptScopeOwnershipRecord,
    AttemptTerminationReceiptRecord,
    StageRecord,
    WorkflowRecord,
    CapacityPoolAuditRecord,
    CapacityPoolRecord,
    CapacityReservationRecord,
    JobRecord,
    StageRecord,
    WorkflowRecord,
    TenantCapacityPolicyAuditRecord,
    TenantCapacityPolicyRecord,
    WorkflowEventRecord,
    WorkflowTenantDispatchCursorRecord,
    WorkflowRepository,
    utcnow,
)
from video_streaming.security import RequestPrincipal


VALID = {"valid": True, "errors": []}


def node(
        node_id, operation, dependencies=None, stage_key=None,
        resource_profile="control"):
    return {
        "node_id": node_id,
        "operation": operation,
        "stage_key": stage_key or node_id,
        "depends_on": list(dependencies or []),
        "parameters": {},
        "retry_policy": {
            "max_attempts": 3,
            "backoff": "exponential",
            "initial_delay_seconds": 1,
            "max_delay_seconds": 60,
        },
        "resource_profile": resource_profile,
    }


class WorkflowNodeExecutorTests(unittest.TestCase):
    def setUp(self):
        database_url = os.environ.get("WORKFLOW_DATABASE_URL")
        if database_url:
            self.engine = create_engine(
                database_url, pool_pre_ping=True, future=True
            )
        else:
            self.engine = create_engine(
                "sqlite:///:memory:",
                connect_args={"check_same_thread": False},
                future=True,
            )

            @event.listens_for(self.engine, "connect")
            def enable_foreign_keys(connection, _record):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

        self.repository = WorkflowRepository(
            None, engine=self.engine, create_schema=True
        )
        # The PostgreSQL acceptance job reuses one database across test cases.
        # Remove capacity fixtures so an enabled pool cannot alter unrelated
        # executor tests that intentionally use unowned legacy fixtures.
        with self.repository._session.begin() as session:
            for model in (
                    CapacityReservationRecord,
                    TenantCapacityPolicyRecord,
                    CapacityPoolRecord):
                session.query(model).delete(synchronize_session=False)
            # This PostgreSQL database is reused across test cases. Retire
            # RUNNING Attempts left by earlier cases before testing CPU-pool
            # activation, whose production guard correctly requires every
            # legacy unreserved Attempt to be drained first.
            session.query(AttemptRecord).filter(
                AttemptRecord.state == "RUNNING"
            ).update({
                AttemptRecord.state: "FAILED",
                AttemptRecord.lease_owner: None,
                AttemptRecord.lease_token_hash: None,
                AttemptRecord.lease_expires_at: None,
                AttemptRecord.heartbeat_at: None,
            }, synchronize_session=False)
            # Retire unowned legacy Jobs left by earlier cases in the shared
            # PostgreSQL acceptance database. The current case's own fixture
            # is created immediately after this cleanup and remains testable.
            session.query(JobRecord).filter(
                JobRecord.owner_tenant_id.is_(None),
                JobRecord.state.notin_((
                    "CANCELLED", "FAILED", "FINISHED",
                )),
            ).update({
                JobRecord.state: "FAILED",
                JobRecord.version: JobRecord.version + 1,
                JobRecord.updated_at: utcnow(),
            }, synchronize_session=False)
        self.job_id = str(uuid4())
        self.plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": self.job_id,
            "nodes": [
                node("check", "video.input.check"),
                node("analyze", "video.input.analyze", ["check"]),
            ],
        }
        self.repository.create_job(
            job_id=self.job_id,
            idempotency_key="executor-" + self.job_id,
            request_hash="b" * 64,
            execution_plan=self.plan,
            execution_backend="durable_vod_v1",
        )

    def tearDown(self):
        self.repository.close()

    @staticmethod
    def handlers(default_handler):
        return {operation: default_handler for operation in PLAN_OPERATIONS}

    def executor(self, handler, worker="worker-1"):
        return WorkflowNodeExecutor(
            self.repository,
            self.handlers(handler),
            worker_id=worker,
            lease_ttl_seconds=30,
        )

    def _retire_default_unowned_job_for_pool_activation(self):
        # The integration database is reused across cases. Drain legacy fixtures
        # from earlier tests, regardless of ownership, and clear running test
        # Attempts so each activation test exercises only the state it creates.
        now = utcnow()
        with self.repository._session.begin() as session:
            legacy_job_ids = session.execute(
                select(JobRecord.id)
                .outerjoin(WorkflowRecord, WorkflowRecord.job_id == JobRecord.id)
                .where(
                    JobRecord.state.notin_(("CANCELLED", "FAILED", "FINISHED")),
                    or_(
                        JobRecord.owner_tenant_id.is_(None),
                        func.coalesce(WorkflowRecord.execution_backend, "")
                        != "durable_vod_v1",
                    ),
                )
            ).scalars().all()
            if legacy_job_ids:
                legacy_workflow_ids = session.execute(
                    select(WorkflowRecord.id).where(
                        WorkflowRecord.job_id.in_(legacy_job_ids)
                    )
                ).scalars().all()
                if legacy_workflow_ids:
                    session.query(StageRecord).filter(
                        StageRecord.workflow_id.in_(legacy_workflow_ids)
                    ).update(
                        {StageRecord.status: StageState.FAILED.value},
                        synchronize_session=False,
                    )
                session.query(WorkflowRecord).filter(
                    WorkflowRecord.job_id.in_(legacy_job_ids)
                ).update(
                    {WorkflowRecord.state: "FAILED"},
                    synchronize_session=False,
                )
                session.query(JobRecord).filter(
                    JobRecord.id.in_(legacy_job_ids)
                ).update(
                    {JobRecord.state: JobState.FAILED.value},
                    synchronize_session=False,
                )
            session.query(AttemptRecord).filter(
                AttemptRecord.state == AttemptState.RUNNING.value
            ).update(
                {
                    AttemptRecord.state: AttemptState.FAILED.value,
                    AttemptRecord.lease_owner: None,
                    AttemptRecord.lease_token_hash: None,
                    AttemptRecord.lease_expires_at: None,
                    AttemptRecord.heartbeat_at: None,
                    AttemptRecord.finished_at: now,
                },
                synchronize_session=False,
            )

    def _create_tenant_job(
            self, tenant_id, resource_profile="control", enqueue_dispatch=False,
            operation="video.input.check"):
        job_id = str(uuid4())
        principal = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-test-" + tenant_id,
            tenant_id=tenant_id,
            scopes=frozenset(["video.jobs:create"]),
            roles=frozenset(),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [node(
                "check", operation, resource_profile=resource_profile
            )],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="capacity-" + job_id,
            request_hash="c" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            owner_principal=principal,
            enqueue_dispatch=enqueue_dispatch,
        )
        return job_id

    def _seed_capacity(self, tenants, pool_cpu=4, tenant_attempts=2, tenant_cpu=4):
        pool_id = "cpu-test-" + str(uuid4())
        with self.repository._session.begin() as session:
            session.add(CapacityPoolRecord(
                pool_id=pool_id,
                pool_kind="CPU",
                cpu_capacity_units=pool_cpu,
                enabled=True,
                policy_version=1,
            ))
            for tenant_id in tenants:
                session.add(TenantCapacityPolicyRecord(
                    tenant_id=tenant_id,
                    max_active_attempts=tenant_attempts,
                    max_cpu_units=tenant_cpu,
                    policy_version=1,
                ))
        return pool_id

    def test_executor_persists_attempt_scratch_before_handler_payload_and_cleans_it(self):
        with tempfile.TemporaryDirectory() as parent:
            scratch_root = os.path.join(parent, "attempt-scratch")

            handler_errors = []

            def handler(_node, context):
                try:
                    with patch.object(
                        settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", scratch_root
                    ):
                        with attempt_temporary_directory(
                            context, "ownership-test"
                        ) as directory:
                            with open(os.path.join(directory, "payload.bin"), "wb") as target:
                                target.write(b"attempt-owned")
                except Exception as exc:
                    handler_errors.append("{}: {}".format(type(exc).__name__, exc))
                    raise
                return {"validation_report": VALID, "artifacts": [], "metrics": {}}

            result = self.executor(handler).execute(self.job_id, "check")
            self.assertEqual(result["status"], "completed", {
                "result": result, "handler_errors": handler_errors,
            })
            with self.repository._session() as session:
                records = session.query(AttemptScratchOwnershipRecord).filter_by(
                    purpose="ownership-test"
                ).all()
                self.assertEqual(len(records), 1)
                record = records[0]
                self.assertEqual(record.state, "CLEANED")
                self.assertIsNotNone(record.child_device)
                self.assertIsNotNone(record.child_inode)
                self.assertEqual(record.root_path, os.path.realpath(scratch_root))
                self.assertFalse(os.path.exists(
                    os.path.join(record.root_path, record.child_name)
                ))

    def test_same_attempt_can_register_distinct_directories_for_same_purpose(self):
        with tempfile.TemporaryDirectory() as parent:
            scratch_root = os.path.join(parent, "attempt-scratch")
            directories = []
            attempt_ids = []

            def handler(_node, context):
                attempt_ids.append(context.attempt_id)
                with patch.object(
                    settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", scratch_root
                ):
                    for index in range(2):
                        with attempt_temporary_directory(
                            context, "input-reference"
                        ) as directory:
                            directories.append(directory)
                            Path(directory, "probe-{}.json".format(index)).write_text(
                                "{}", encoding="utf-8"
                            )
                return {"validation_report": VALID, "artifacts": [], "metrics": {}}

            result = self.executor(handler).execute(self.job_id, "check")
            self.assertEqual(result["status"], "completed")
            self.assertEqual(len(directories), 2)
            self.assertNotEqual(directories[0], directories[1])
            with self.repository._session() as session:
                records = session.query(AttemptScratchOwnershipRecord).filter_by(
                    attempt_id=attempt_ids[0],
                    purpose="input-reference",
                ).all()
                self.assertEqual(len(records), 2)
                self.assertEqual({record.state for record in records}, {"CLEANED"})

    def _create_orphaned_attempt_scratch(
            self, scratch_root, include_termination_receipt=True):
        directory_holder = {}

        def handler(_node, context):
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", scratch_root):
                with attempt_temporary_directory(context, "reaper") as directory:
                    directory_holder["path"] = directory
                    Path(directory, "payload.bin").write_bytes(b"orphaned-attempt")
                    raise ProcessTreeTerminationError(
                        "test simulates a worker exit before scratch cleanup"
                    )

        worker_id = "reaper-test-" + uuid4().hex
        try:
            self.executor(handler, worker=worker_id).execute(self.job_id, "check")
        except ProcessTreeTerminationError:
            pass

        with self.repository._session.begin() as session:
            record = (
                session.query(AttemptScratchOwnershipRecord)
                .join(
                    AttemptRecord,
                    AttemptScratchOwnershipRecord.attempt_id == AttemptRecord.id,
                )
                .join(StageRecord, AttemptRecord.stage_id == StageRecord.id)
                .join(WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id)
                .filter(
                    WorkflowRecord.job_id == self.job_id,
                    AttemptScratchOwnershipRecord.purpose == "reaper",
                )
                .one()
            )
            attempt = session.get(AttemptRecord, record.attempt_id)
            stage = session.get(StageRecord, attempt.stage_id)
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            workflow_id = stage.workflow_id
            job_id = workflow.job_id
            attempt.state = AttemptState.FAILED.value
            attempt.lease_owner = None
            attempt.lease_token_hash = None
            attempt.lease_expires_at = None
            attempt.heartbeat_at = None
            attempt.finished_at = utcnow()
            if include_termination_receipt:
                now = utcnow()
                scope_id = "attempt-" + attempt.id
                session.add(AttemptScopeOwnershipRecord(
                    id=str(uuid4()),
                    attempt_id=attempt.id,
                    stage_id=attempt.stage_id,
                    workflow_id=workflow_id,
                    job_id=job_id,
                    worker_id=record.worker_id,
                    lease_identity_sha256=record.lease_identity_sha256,
                    scope_id=scope_id,
                    scope_device=1,
                    scope_inode=2,
                    boot_id=record.boot_id,
                    state="CLEANED",
                    registered_at=now,
                    updated_at=now,
                    cleanup_completed_at=now,
                ))
                receipt_payload = {"test_fixture": True, "attempt_id": attempt.id}
                receipt_sha256 = hashlib.sha256(
                    json.dumps(
                        receipt_payload, sort_keys=True, separators=(",", ":")
                    ).encode("utf-8")
                ).hexdigest()
                session.add(AttemptTerminationReceiptRecord(
                    id=str(uuid4()),
                    attempt_id=attempt.id,
                    stage_id=attempt.stage_id,
                    workflow_id=workflow.id,
                    job_id=workflow.job_id,
                    lease_identity_sha256=record.lease_identity_sha256,
                    worker_id=record.worker_id,
                    scope_id=scope_id,
                    scope_device=1,
                    scope_inode=2,
                    boot_id=record.boot_id,
                    monotonic_ns=1,
                    observed_at=now,
                    outcome="CGROUP_KILL",
                    process_exit_codes_json=[],
                    key_id="test-key",
                    signature_sha256=hashlib.sha256(
                        ("test-signature:" + attempt.id).encode("utf-8")
                    ).hexdigest(),
                    receipt_sha256=receipt_sha256,
                    payload_json=receipt_payload,
                    created_at=now,
                ))
            return {
                "record_id": record.id,
                "attempt_id": attempt.id,
                "path": directory_holder["path"],
                "root_path": record.root_path,
                "worker_id": record.worker_id,
                "boot_id": record.boot_id,
            }

    def test_attempt_scratch_distinguishes_missing_child_from_unavailable_root(self):
        class ScratchContext:
            attempt_id = "attempt-root-race"

            def __init__(self):
                self.finished = []

            def register_scratch(self, purpose, root, child_name, root_info, boot_id):
                return "scratch-record"

            def activate_scratch(self, record_id, child_info):
                return True

            def finish_scratch(self, record_id, state, reason=None):
                self.finished.append((record_id, state, reason))
                return True

        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "scratch-root")
            renamed_root = os.path.join(parent, "scratch-root-renamed")
            context = ScratchContext()
            original_open = os.open
            trigger = {"enabled": False, "done": False}

            def race_open(path, flags, *args, **kwargs):
                if (
                    trigger["enabled"]
                    and not trigger["done"]
                    and os.fspath(path) == root
                ):
                    trigger["done"] = True
                    os.rename(root, renamed_root)
                return original_open(path, flags, *args, **kwargs)

            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with patch(
                    "video_streaming.execution.attempt_scratch.read_boot_id",
                    return_value="00000000-0000-0000-0000-000000000001",
                ):
                    with patch("video_streaming.scratch_paths.os.open", new=race_open):
                        with attempt_temporary_directory(context, "reaper") as directory:
                            Path(directory, "payload.bin").write_bytes(b"root-race")
                            # Rename only after safe-root validation, immediately
                            # before the cleanup helper opens the root path.
                            trigger["enabled"] = True
            self.assertTrue(trigger["done"])
            self.assertEqual(
                context.finished,
                [(
                    "scratch-record",
                    "QUARANTINED",
                    "scratch_root_identity_unavailable",
                )],
            )
            renamed_child = os.path.join(
                renamed_root, os.path.basename(directory)
            )
            self.assertTrue(os.path.isdir(renamed_child))
            shutil.rmtree(renamed_child)

        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "scratch-root")
            context = ScratchContext()
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with patch(
                    "video_streaming.execution.attempt_scratch.read_boot_id",
                    return_value="00000000-0000-0000-0000-000000000001",
                ):
                    with attempt_temporary_directory(context, "reaper") as directory:
                        shutil.rmtree(directory)
            self.assertEqual(
                context.finished,
                [("scratch-record", "MISSING", "scratch_child_missing")],
            )

    def test_host_local_reaper_locks_stage_attempt_scratch_in_order(self):
        if self.engine.dialect.name != "postgresql":
            self.skipTest("PostgreSQL row-lock ordering is required")

        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            reaper = AttemptScratchReaper(
                self.repository,
                root,
                orphan["worker_id"],
                orphan["boot_id"],
            )
            lock_order = []

            def capture_lock_order(
                    connection, cursor, statement, parameters, context,
                    executemany):
                sql = statement.upper()
                if "FOR UPDATE" not in sql:
                    return
                if "OF WORKFLOW_STAGES" in sql or "FROM WORKFLOW_STAGES" in sql:
                    lock_order.append("stage")
                elif "FROM WORKFLOW_ATTEMPTS" in sql:
                    lock_order.append("attempt")
                elif "FROM WORKFLOW_SCRATCH_OWNERSHIP" in sql:
                    lock_order.append("scratch")

            event.listen(self.engine, "before_cursor_execute", capture_lock_order)
            try:
                result = reaper.run_once()
            finally:
                event.remove(self.engine, "before_cursor_execute", capture_lock_order)

            self.assertEqual(result["cleaned"], 1)
            self.assertEqual(
                lock_order[:6],
                ["stage", "attempt", "scratch", "stage", "attempt", "scratch"],
            )

    def test_host_local_reaper_retries_allocating_without_child_identity(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            with self.repository._session.begin() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                initial_cleanup_attempts = record.cleanup_attempts
                record.state = "ALLOCATING"
                record.child_device = None
                record.child_inode = None

            reaper = AttemptScratchReaper(
                self.repository,
                root,
                orphan["worker_id"],
                orphan["boot_id"],
            )
            with mock.patch.object(
                reaper,
                "_inspect_allocating",
                return_value=("RETRY", "transient_stat_error"),
            ):
                result = reaper.run_once()

            self.assertEqual(result["claimed"], 1)
            self.assertEqual(result["retry"], 1)
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.state, "ALLOCATING")
                self.assertEqual(record.cleanup_attempts, initial_cleanup_attempts + 1)
                self.assertIsNotNone(record.next_retry_at)
            shutil.rmtree(orphan["path"])

    def test_host_local_reaper_requires_exact_empty_scope_receipt(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            reaper = AttemptScratchReaper(
                self.repository,
                root,
                orphan["worker_id"],
                orphan["boot_id"],
            )
            result = reaper.run_once()
            self.assertEqual(result["claimed"], 1)
            self.assertEqual(result["cleaned"], 1)
            self.assertFalse(os.path.exists(orphan["path"]))
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.state, "CLEANED")
                self.assertIsNone(record.claim_token_sha256)

    def test_host_local_reaper_quarantines_missing_termination_evidence(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(
                root, include_termination_receipt=False
            )
            reaper = AttemptScratchReaper(
                self.repository,
                root,
                orphan["worker_id"],
                orphan["boot_id"],
            )
            result = reaper.run_once()
            self.assertEqual(result["claimed"], 0)
            self.assertEqual(result["quarantined"], 1)
            self.assertTrue(os.path.isdir(orphan["path"]))
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.state, "QUARANTINED")
                self.assertEqual(record.last_error_code, "termination_scope_missing")
            shutil.rmtree(orphan["path"])

    def test_host_local_reaper_quarantines_records_after_root_rename(self):
        with tempfile.TemporaryDirectory() as parent:
            original_root = os.path.join(parent, "attempt-scratch-old")
            renamed_root = os.path.join(parent, "attempt-scratch-new")
            orphan = self._create_orphaned_attempt_scratch(original_root)
            os.rename(original_root, renamed_root)

            reaper = AttemptScratchReaper(
                self.repository,
                renamed_root,
                orphan["worker_id"],
                orphan["boot_id"],
            )
            result = reaper.run_once()
            self.assertEqual(result["claimed"], 0)
            self.assertEqual(result["quarantined"], 1)
            self.assertTrue(os.path.isdir(os.path.join(renamed_root, os.path.basename(orphan["path"]))))
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.state, "QUARANTINED")
                self.assertEqual(record.last_error_code, "root_identity_mismatch")
            shutil.rmtree(os.path.join(renamed_root, os.path.basename(orphan["path"])))

    def test_host_local_reaper_skips_rows_owned_by_another_worker(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            reaper = AttemptScratchReaper(
                self.repository,
                root,
                "different-worker",
                orphan["boot_id"],
            )
            result = reaper.run_once()
            self.assertEqual(result["claimed"], 0)
            self.assertEqual(result["quarantined"], 0)
            self.assertTrue(os.path.isdir(orphan["path"]))
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.state, "CLEANUP_PENDING")
            shutil.rmtree(orphan["path"])

    def test_host_local_reaper_quarantines_boot_mismatch(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            reaper = AttemptScratchReaper(
                self.repository,
                root,
                orphan["worker_id"],
                "00000000-0000-0000-0000-000000000000",
            )
            result = reaper.run_once()
            self.assertEqual(result["claimed"], 0)
            self.assertEqual(result["quarantined"], 1)
            self.assertTrue(os.path.isdir(orphan["path"]))
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.last_error_code, "worker_or_boot_identity_mismatch")
            shutil.rmtree(orphan["path"])

    def test_host_local_reaper_quarantines_root_inode_mismatch(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            with self.repository._session.begin() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                record.root_inode += 1
            reaper = AttemptScratchReaper(
                self.repository,
                root,
                orphan["worker_id"],
                orphan["boot_id"],
            )
            result = reaper.run_once()
            self.assertEqual(result["claimed"], 0)
            self.assertEqual(result["quarantined"], 1)
            self.assertTrue(os.path.isdir(orphan["path"]))
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.last_error_code, "root_identity_mismatch")
            shutil.rmtree(orphan["path"])

    def test_host_local_reaper_quarantines_allocating_child_without_inode(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            with self.repository._session.begin() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                record.state = "ALLOCATING"
                record.child_device = None
                record.child_inode = None
            reaper = AttemptScratchReaper(
                self.repository,
                root,
                orphan["worker_id"],
                orphan["boot_id"],
            )
            result = reaper.run_once()
            self.assertEqual(result["claimed"], 1)
            self.assertEqual(result["quarantined"], 1)
            self.assertTrue(os.path.isdir(orphan["path"]))
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.last_error_code, "allocating_child_identity_unrecorded")
            shutil.rmtree(orphan["path"])

    def test_host_local_reaper_marks_absent_allocating_child_missing(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            with self.repository._session.begin() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                record.state = "ALLOCATING"
                record.child_device = None
                record.child_inode = None
            shutil.rmtree(orphan["path"])
            reaper = AttemptScratchReaper(
                self.repository,
                root,
                orphan["worker_id"],
                orphan["boot_id"],
            )
            result = reaper.run_once()
            self.assertEqual(result["claimed"], 1)
            self.assertEqual(result["missing"], 1)
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.state, "MISSING")

    def test_host_local_reaper_does_not_clean_a_live_attempt(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            with self.repository._session.begin() as session:
                attempt = session.get(AttemptRecord, orphan["attempt_id"])
                attempt.state = AttemptState.RUNNING.value
                attempt.lease_owner = orphan["worker_id"]
                attempt.lease_token_hash = "d" * 64
                attempt.lease_expires_at = utcnow() + timedelta(minutes=5)
                attempt.heartbeat_at = utcnow()
            reaper = AttemptScratchReaper(
                self.repository,
                root,
                orphan["worker_id"],
                orphan["boot_id"],
            )
            result = reaper.run_once()
            self.assertEqual(result["claimed"], 0)
            self.assertTrue(os.path.isdir(orphan["path"]))
            with self.repository._session() as session:
                record = session.get(
                    AttemptScratchOwnershipRecord, orphan["record_id"]
                )
                self.assertEqual(record.state, "CLEANUP_PENDING")
            shutil.rmtree(orphan["path"])

    def test_two_host_local_reapers_cannot_claim_the_same_attempt_scratch(self):
        if not os.environ.get("WORKFLOW_DATABASE_URL"):
            self.skipTest("SKIP_LOCKED concurrency requires PostgreSQL")
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "attempt-scratch")
            orphan = self._create_orphaned_attempt_scratch(root)
            reapers = [
                AttemptScratchReaper(
                    self.repository,
                    root,
                    orphan["worker_id"],
                    orphan["boot_id"],
                )
                for _ in range(2)
            ]
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda reaper: reaper.run_once(), reapers))
            self.assertEqual(sum(result["claimed"] for result in results), 1)
            self.assertTrue(
                sum(result["cleaned"] for result in results)
                + sum(result["missing"] for result in results) >= 1
            )
            self.assertFalse(os.path.exists(orphan["path"]))

    def test_capacity_deferrals_are_bounded_and_terminally_audited(self):
        tenant = "capacity-deferral-bound-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        stage_version = self.repository.get_stage_snapshot(job_id, "check")["version"]
        first_deferral_at = utcnow()
        self.assertTrue(self.repository.record_capacity_admission_outcome(
            job_id, "check", ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True, max_deferrals=2,
            expected_stage_version=stage_version,
            now=first_deferral_at,
        ))
        # A new capacity refusal is a new budget unit only after the previous
        # persisted eligibility time has elapsed. Redeliveries inside that
        # window are idempotent and reuse the same durable wake-up.
        self.assertTrue(self.repository.record_capacity_admission_outcome(
            job_id, "check", ["POOL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True, max_deferrals=2,
            expected_stage_version=stage_version,
            now=first_deferral_at + timedelta(seconds=16),
        ))
        self.assertFalse(self.repository.record_capacity_admission_outcome(
            job_id, "check", ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True, max_deferrals=2,
            expected_stage_version=stage_version,
            now=first_deferral_at + timedelta(seconds=32),
        ))
        with self.repository._session() as session:
            job = session.get(JobRecord, job_id)
            events = session.query(WorkflowEventRecord).filter_by(
                job_id=job_id
            ).all()
            self.assertEqual(job.state, "FAILED")
            self.assertEqual(
                sum(event.event_type == "ATTEMPT_CAPACITY_DEFERRED" for event in events),
                2,
            )
            blocked = [
                event for event in events
                if event.event_type == "ATTEMPT_CAPACITY_BLOCKED"
            ]
            self.assertEqual(len(blocked), 1)
            self.assertEqual(
                blocked[0].payload_json["redrive"],
                "resubmit_after_capacity_policy_or_pool_change",
            )
        self.assertEqual(
            self.repository.get_stage_snapshot(job_id, "check")["status"],
            "FAILED",
        )

    def test_capacity_policy_refusal_is_terminal_not_retried(self):
        tenant = "capacity-policy-block-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        stage_version = self.repository.get_stage_snapshot(job_id, "check")["version"]
        self.assertFalse(self.repository.record_capacity_admission_outcome(
            job_id, "check", ["TENANT_CPU_BUDGET_EXHAUSTED"],
            retryable=False, max_deferrals=20,
            expected_stage_version=stage_version,
        ))
        with self.repository._session() as session:
            self.assertEqual(session.get(JobRecord, job_id).state, "FAILED")

    def test_capacity_pool_activation_rejects_unreserved_running_attempts(self):
        self._retire_default_unowned_job_for_pool_activation()
        tenant = "capacity-unreserved-activation-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        attempt_id, _number, token, _expiry = self.repository.claim_node_attempt(
            job_id, "check", lease_owner="legacy-unreserved-worker"
        )
        operator = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-admin",
            tenant_id="platform",
            scopes=frozenset(["video.capacity.admin"]),
            roles=frozenset(["operator"]),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        pool_id = "activation-guard-" + str(uuid4())
        try:
            with self.assertRaisesRegex(
                    InvalidStateTransition, "draining running Attempts"):
                self.repository.provision_capacity_pool(
                    pool_id, 2, operator,
                    "enable CPU admission after draining legacy attempts",
                    enabled=True,
                )
            with self.repository._session() as session:
                self.assertEqual(
                    session.get(AttemptRecord, attempt_id).state, "RUNNING"
                )
                self.assertIsNone(
                    session.query(CapacityReservationRecord).filter_by(
                        attempt_id=attempt_id
                    ).one_or_none()
                )
                self.assertIsNone(
                    session.get(CapacityPoolRecord, pool_id)
                )
        finally:
            self.repository.fail_attempt(
                job_id, "check", attempt_id, retryable=False,
                error_code="TEST_CLEANUP",
                error_message="capacity activation guard test cleanup",
                lease_token=token,
            )

    @unittest.skipUnless(
        os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
        "admission/pool-activation serialization requires PostgreSQL",
    )
    def test_first_pool_activation_waits_for_inflight_unreserved_claim(self):
        self._retire_default_unowned_job_for_pool_activation()
        tenant = "capacity-activation-race-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        operator = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-activation-admin",
            tenant_id="platform",
            scopes=frozenset(["video.capacity.admin"]),
            roles=frozenset(["operator"]),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        pool_id = "activation-race-" + str(uuid4())

        claim_gate_acquired = threading.Event()
        release_claim = threading.Event()
        activation_lock_waiting = threading.Event()

        def pause_claim_after_shared_gate(
                connection, cursor, statement, parameters, context, executemany):
            if "PG_ADVISORY_XACT_LOCK_SHARED" in statement.upper():
                claim_gate_acquired.set()
                if not release_claim.wait(timeout=10):
                    raise AssertionError("claim test did not release its shared gate")

        def observe_activation_lock(
                connection, cursor, statement, parameters, context, executemany):
            if "PG_ADVISORY_XACT_LOCK(" in statement.upper():
                activation_lock_waiting.set()

        event.listen(
            self.engine, "after_cursor_execute", pause_claim_after_shared_gate
        )
        event.listen(
            self.engine, "before_cursor_execute", observe_activation_lock
        )
        claim_result = None
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                try:
                    # Pause the real claim transaction immediately after its
                    # shared activation gate is acquired and before its Stage,
                    # Job, Attempt, and reservation writes can commit.
                    claim = executor.submit(
                        self.repository.claim_node_attempt,
                        job_id, "check", "legacy-worker",
                    )
                    self.assertTrue(
                        claim_gate_acquired.wait(timeout=5),
                        "claim did not acquire the shared activation gate",
                    )
                    activation = executor.submit(
                        self.repository.provision_capacity_pool,
                        pool_id, 2, operator,
                        "activate only after unreserved claims drain",
                        True,
                    )
                    self.assertTrue(
                        activation_lock_waiting.wait(timeout=5),
                        "pool activation did not enter the exclusive admission gate",
                    )
                    self.assertFalse(
                        activation.done(),
                        "exclusive pool activation must wait for the in-flight claim",
                    )
                finally:
                    # Release before ThreadPoolExecutor waits for worker shutdown,
                    # including when any assertion above fails.
                    release_claim.set()
                claim_result = claim.result(timeout=10)
                with self.assertRaisesRegex(
                        InvalidStateTransition, "draining running Attempts"):
                    activation.result(timeout=10)
        finally:
            release_claim.set()
            event.remove(
                self.engine, "after_cursor_execute", pause_claim_after_shared_gate
            )
            event.remove(
                self.engine, "before_cursor_execute", observe_activation_lock
            )

        attempt_id, _number, token, _expiry = claim_result
        try:
            with self.repository._session() as session:
                self.assertIsNone(session.get(CapacityPoolRecord, pool_id))
                self.assertEqual(
                    session.get(AttemptRecord, attempt_id).state, "RUNNING"
                )
        finally:
            self.repository.fail_attempt(
                job_id, "check", attempt_id, retryable=False,
                error_code="TEST_CLEANUP",
                error_message="activation race test cleanup",
                lease_token=token,
            )

    def _assert_capacity_audit_is_append_only(self, model, record_id):
        if not os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"):
            return
        with self.assertRaisesRegex(
                DBAPIError, "capacity audit records are append-only"):
            with self.repository._session.begin() as session:
                session.execute(
                    update(model)
                    .where(model.id == record_id)
                    .values(reason="tampered audit reason")
                )
        with self.assertRaises(DBAPIError):
            with self.repository._session.begin() as session:
                session.execute(
                    delete(model).where(model.id == record_id)
                )

    def test_capacity_reservation_is_created_renewed_and_released_on_success(self):
        tenant = "capacity-success-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        pool_id = self._seed_capacity([tenant], pool_cpu=2, tenant_attempts=2, tenant_cpu=2)

        attempt_id, _number, token, expiry = self.repository.claim_node_attempt(
            job_id, "check", lease_owner="capacity-worker", cpu_units=2
        )
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "RESERVED")
            self.assertEqual(reservation.pool_id, pool_id)
            self.assertEqual(reservation.cpu_units, 2)
            self.assertEqual(reservation.lease_owner, "capacity-worker")
            self.assertEqual(
                reservation.lease_token_hash,
                hashlib.sha256(token.encode("utf-8")).hexdigest(),
            )
            stored_expiry = reservation.lease_expires_at
            if stored_expiry.tzinfo is None:
                stored_expiry = stored_expiry.replace(tzinfo=timezone.utc)
            self.assertEqual(stored_expiry, expiry)

        renewed = self.repository.renew_attempt_lease(
            job_id, "check", attempt_id, token, lease_ttl_seconds=90
        )
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            stored_renewed = reservation.lease_expires_at
            if stored_renewed.tzinfo is None:
                stored_renewed = stored_renewed.replace(tzinfo=timezone.utc)
            self.assertEqual(stored_renewed, renewed)

        self.repository.complete_node_attempt(
            job_id, "check", attempt_id, dict(VALID), lease_token=token
        )
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "RELEASED")
            self.assertIsNotNone(reservation.released_at)
            self.assertEqual(
                reservation.decision_json["release_reason"], "node_completed"
            )

    @unittest.skipUnless(
        os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
        "Job row-lock wait requires PostgreSQL",
    )
    def test_attempt_lease_expiring_during_job_lock_wait_cannot_release_reservation(self):
        tenant = "capacity-job-lock-expiry-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        self._seed_capacity([tenant], pool_cpu=2, tenant_attempts=1, tenant_cpu=2)
        attempt_id, _number, token, lease_expiry = self.repository.claim_node_attempt(
            job_id,
            "check",
            lease_owner="worker-job-lock-expiry",
            lease_ttl_seconds=5,
        )

        lock_session = self.repository._session()
        lock_transaction = lock_session.begin()
        lock_session.query(JobRecord).filter_by(id=job_id).with_for_update().one()
        waiting_on_job = threading.Event()
        lock_wait_started_at = []

        def observe_job_lock(connection, cursor, statement, parameters, context, executemany):
            normalized = statement.upper()
            if "WORKFLOW_JOBS" in normalized and "FOR UPDATE" in normalized:
                lock_wait_started_at.append(utcnow())
                waiting_on_job.set()

        event.listen(self.engine, "before_cursor_execute", observe_job_lock)
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    self.repository.fail_attempt,
                    job_id,
                    "check",
                    attempt_id,
                    True,
                    lease_token=token,
                )
                try:
                    self.assertTrue(
                        waiting_on_job.wait(timeout=5),
                        "failure transaction did not reach the blocked Job lock",
                    )
                    normalized_expiry = lease_expiry
                    if normalized_expiry.tzinfo is None:
                        normalized_expiry = normalized_expiry.replace(
                            tzinfo=timezone.utc
                        )
                    self.assertLess(
                        lock_wait_started_at[0],
                        normalized_expiry,
                        "the Job lock wait must begin before the Attempt lease expires",
                    )
                    time.sleep(6.2)
                    lock_transaction.commit()
                    lock_session.close()
                    with self.assertRaises(AttemptLeaseLost):
                        future.result(timeout=5)
                finally:
                    if lock_transaction.is_active:
                        lock_transaction.rollback()
                    lock_session.close()
        finally:
            event.remove(self.engine, "before_cursor_execute", observe_job_lock)

        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(attempt.state, "RUNNING")
            self.assertEqual(reservation.state, "RESERVED")
            self.assertIsNone(reservation.released_at)

    def test_expired_lease_cannot_release_capacity_reservation(self):
        tenant = "capacity-expired-release-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        self._seed_capacity([tenant], pool_cpu=2, tenant_attempts=1, tenant_cpu=2)
        attempt_id, _number, token, _expiry = self.repository.claim_node_attempt(
            job_id, "check", lease_owner="worker-expired-before-release"
        )
        expired_at = utcnow() - timedelta(seconds=1)
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            attempt.lease_expires_at = expired_at
            reservation.lease_expires_at = expired_at

        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            with self.assertRaisesRegex(
                AttemptLeaseLost, "Capacity reservation lease expired before release"
            ):
                self.repository._release_capacity_reservation_in_session(
                    session,
                    attempt,
                    lease_token=token,
                    now=utcnow(),
                    expired=False,
                )

        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "RESERVED")
            self.assertIsNone(reservation.released_at)

    def test_tenant_capacity_policy_rejects_values_above_postgresql_integer(self):
        operator = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-admin",
            tenant_id="platform",
            scopes=frozenset(["video.capacity.admin"]),
            roles=frozenset(["operator"]),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        for field in ("max_active_attempts", "max_cpu_units"):
            with self.subTest(field=field):
                values = {
                    "max_active_attempts": 1,
                    "max_cpu_units": 1,
                }
                values[field] = 2147483648
                with self.assertRaisesRegex(
                    ValueError, "PostgreSQL INTEGER maximum 2147483647"
                ):
                    self.repository.provision_tenant_capacity_policy(
                        "capacity-range-" + str(uuid4()),
                        values["max_active_attempts"],
                        values["max_cpu_units"],
                        operator,
                        "reject out-of-range policy",
                    )

    def test_enabled_pool_fails_closed_until_tenant_policy_is_provisioned(self):
        self._retire_default_unowned_job_for_pool_activation()
        tenant = "capacity-missing-policy-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        operator = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-admin",
            tenant_id="platform",
            scopes=frozenset(["video.capacity.admin"]),
            roles=frozenset(["operator"]),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        self.repository.provision_capacity_pool(
            "missing-policy-pool-" + str(uuid4()), 2, operator,
            "enable CPU admission for fail-closed test", enabled=True,
        )
        executor = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        )
        blocked = executor.execute(job_id, "check")
        self.assertEqual(blocked["status"], "capacity_blocked")
        self.assertIn("TENANT_CAPACITY_POLICY_MISSING", blocked["reason_codes"])

        self.repository.provision_tenant_capacity_policy(
            tenant, 1, 2, operator, "provision tenant admission budget"
        )
        completed = executor.execute(job_id, "check")
        self.assertEqual(completed["status"], "completed")

    def test_executor_reserves_cpu_units_from_immutable_resource_profile(self):
        tenant = "capacity-profile-" + str(uuid4())
        job_id = self._create_tenant_job(tenant, resource_profile="transcode")
        self._seed_capacity([tenant], pool_cpu=4, tenant_attempts=1, tenant_cpu=4)
        result = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(job_id, "check")
        self.assertEqual(result["status"], "completed")
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=result["attempt_id"]
            ).one()
            self.assertEqual(reservation.cpu_units, 4)
            self.assertEqual(
                reservation.decision_json["resource_profile_mapping_version"], 1
            )
            self.assertEqual(reservation.state, "RELEASED")

    def test_executor_defers_resource_profile_larger_than_available_pool(self):
        tenant = "capacity-profile-defer-" + str(uuid4())
        job_id = self._create_tenant_job(tenant, resource_profile="transcode")
        self._seed_capacity([tenant], pool_cpu=2, tenant_attempts=1, tenant_cpu=4)
        result = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(job_id, "check")
        self.assertEqual(result["status"], "capacity_blocked")
        self.assertIn("CPU_DEMAND_EXCEEDS_POOL_CAPACITY", result["reason_codes"])

    def test_tenant_capacity_blocks_second_job_and_failure_releases_reservation(self):
        tenant = "capacity-tenant-" + str(uuid4())
        first_job = self._create_tenant_job(tenant)
        second_job = self._create_tenant_job(tenant)
        self._seed_capacity([tenant], pool_cpu=4, tenant_attempts=1, tenant_cpu=4)

        attempt_id, _number, token, _expiry = self.repository.claim_node_attempt(
            first_job, "check", lease_owner="tenant-worker"
        )
        blocked = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(second_job, "check")
        self.assertEqual(blocked["status"], "capacity_blocked")
        self.assertIn("TENANT_CONCURRENCY_LIMIT", blocked["reason_codes"])

        self.repository.fail_attempt(
            first_job,
            "check",
            attempt_id,
            retryable=True,
            error_code="TRANSIENT",
            lease_token=token,
            retry_after_seconds=1,
        )
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "RELEASED")
            self.assertEqual(reservation.decision_json["release_reason"], "attempt_failed")

        second_id, _number, _token, _expiry = self.repository.claim_node_attempt(
            second_job, "check", lease_owner="tenant-worker-2"
        )
        with self.repository._session() as session:
            active = session.query(CapacityReservationRecord).filter_by(
                attempt_id=second_id, state="RESERVED"
            ).one()
            self.assertEqual(active.cpu_units, 1)

    def test_expired_worker_recovery_quarantines_capacity_without_receipt(self):
        tenant = "capacity-expiry-" + str(uuid4())
        job_id = self._create_tenant_job(tenant, operation="video.hls.package")
        other_tenant = "capacity-expiry-other-" + str(uuid4())
        other_job = self._create_tenant_job(other_tenant)
        self._seed_capacity(
            [tenant, other_tenant], pool_cpu=1, tenant_attempts=1, tenant_cpu=1
        )
        with mock.patch(
            "video_streaming.settings.ATTEMPT_CGROUP_V2_ENABLED", True
        ):
            attempt_id, _number, _token, _expiry = self.repository.claim_node_attempt(
                job_id, "check", lease_owner="worker-lost"
            )
        expired_at = utcnow() - timedelta(seconds=1)
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            attempt.lease_expires_at = expired_at
            attempt.lease_token_hash = "f" * 64
            reservation.lease_expires_at = expired_at

        self.repository._recover_expired_attempt_for_stage(job_id, "check")
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "RECONCILE_REQUIRED")
            self.assertIsNone(reservation.released_at)
            self.assertFalse(
                reservation.decision_json["reservation_lease_matches_attempt"]
            )
            attempt = session.get(AttemptRecord, attempt_id)
            # The expired lease is not proof that the worker process stopped.
            # Keep the Attempt non-terminal until an authenticated receipt exists.
            self.assertEqual(attempt.state, "RUNNING")
            # Keep the lease identity hash until authenticated termination
            # evidence binds the receipt to this exact Attempt lease.
            self.assertEqual(attempt.lease_token_hash, "f" * 64)

        blocked = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(other_job, "check")
        self.assertEqual(blocked["status"], "capacity_deferred")
        self.assertIn("GLOBAL_CPU_CAPACITY_EXHAUSTED", blocked["reason_codes"])

        operator = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-recovery-operator",
            tenant_id="platform",
            scopes=frozenset(["video.capacity.admin"]),
            roles=frozenset(["operator"]),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        reconciled = self.repository.reconcile_capacity_reservation(
            attempt_id,
            operator,
            "cgroup-exit-record:{}:worker-process-confirmed-dead".format(attempt_id),
            "supervisor confirmed worker process termination",
        )
        self.assertEqual(reconciled["state"], "EXPIRED")
        resumed = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(other_job, "check")
        self.assertEqual(resumed["status"], "completed")
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "EXPIRED")
            self.assertIsNotNone(reservation.released_at)
            self.assertIn(
                "termination_evidence_sha256", reservation.decision_json
            )
            event = session.query(WorkflowEventRecord).filter_by(
                attempt_id=attempt_id,
                event_type="ATTEMPT_CAPACITY_RECONCILED",
            ).one()
            self.assertEqual(
                event.payload_json["operator_issuer"], operator.issuer
            )
            self.assertEqual(
                event.payload_json["operator_subject"], operator.subject
            )
            self.assertEqual(
                event.payload_json["reason"],
                "supervisor confirmed worker process termination",
            )

    def test_expired_worker_recovery_expires_capacity_reservation(self):
        tenant = "capacity-expiry-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        other_tenant = "capacity-expiry-other-" + str(uuid4())
        other_job = self._create_tenant_job(other_tenant)
        self._seed_capacity(
            [tenant, other_tenant], pool_cpu=1, tenant_attempts=1, tenant_cpu=1
        )
        attempt_id, _number, _token, _expiry = self.repository.claim_node_attempt(
            job_id, "check", lease_owner="worker-lost"
        )
        expired_at = utcnow() - timedelta(seconds=1)
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            attempt.lease_expires_at = expired_at
            attempt.lease_token_hash = "f" * 64
            reservation.lease_expires_at = expired_at

        self.repository._recover_expired_attempt_for_stage(job_id, "check")
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "RECONCILE_REQUIRED")
            self.assertIsNone(reservation.released_at)
            self.assertFalse(
                reservation.decision_json["reservation_lease_matches_attempt"]
            )
            attempt = session.get(AttemptRecord, attempt_id)
            # This operation did not require cgroup evidence at admission, so
            # legacy recovery makes it retryable while capacity stays quarantined.
            self.assertEqual(attempt.state, "RETRYABLE")
            self.assertIsNone(attempt.lease_token_hash)

        blocked = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(other_job, "check")
        self.assertEqual(blocked["status"], "capacity_deferred")
        self.assertIn("GLOBAL_CPU_CAPACITY_EXHAUSTED", blocked["reason_codes"])

        operator = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-recovery-operator",
            tenant_id="platform",
            scopes=frozenset(["video.capacity.admin"]),
            roles=frozenset(["operator"]),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        reconciled = self.repository.reconcile_capacity_reservation(
            attempt_id,
            operator,
            "cgroup-exit-record:{}:worker-process-confirmed-dead".format(attempt_id),
            "supervisor confirmed worker process termination",
        )
        self.assertEqual(reconciled["state"], "EXPIRED")
        with self.repository._session() as session:
            recovered_attempt = session.get(AttemptRecord, attempt_id)
            self.assertEqual(recovered_attempt.state, "RETRYABLE")
            self.assertIsNone(recovered_attempt.lease_token_hash)
        resumed = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(other_job, "check")
        self.assertEqual(resumed["status"], "completed")
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "EXPIRED")
            self.assertIsNotNone(reservation.released_at)
            self.assertIn(
                "termination_evidence_sha256", reservation.decision_json
            )
            event = session.query(WorkflowEventRecord).filter_by(
                attempt_id=attempt_id,
                event_type="ATTEMPT_CAPACITY_RECONCILED",
            ).one()
            self.assertEqual(
                event.payload_json["operator_issuer"], operator.issuer
            )
            self.assertEqual(
                event.payload_json["operator_subject"], operator.subject
            )
            self.assertEqual(
                event.payload_json["reason"],
                "supervisor confirmed worker process termination",
            )

    def test_flag_independent_capacity_sweep_quarantines_without_releasing(self):
        tenant = "capacity-sweep-" + str(uuid4())
        other_tenant = "capacity-sweep-other-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        other_job = self._create_tenant_job(other_tenant)
        self._seed_capacity(
            [tenant, other_tenant], pool_cpu=1, tenant_attempts=1, tenant_cpu=1
        )
        attempt_id, _number, _token, _expiry = self.repository.claim_node_attempt(
            job_id, "check", lease_owner="worker-expired-by-sweep"
        )
        expired_at = utcnow() - timedelta(seconds=1)
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            attempt.lease_expires_at = expired_at
            reservation.lease_expires_at = expired_at

        self.assertEqual(
            self.repository.mark_expired_capacity_reservations_for_reconciliation(
                limit=100
            ),
            1,
        )
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(attempt.state, "RUNNING")
            self.assertIsNotNone(attempt.lease_token_hash)
            self.assertEqual(reservation.state, "RECONCILE_REQUIRED")
            self.assertIsNone(reservation.released_at)
            self.assertTrue(
                reservation.decision_json["reservation_lease_matches_attempt"]
            )

        blocked = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(other_job, "check")
        self.assertEqual(blocked["status"], "capacity_deferred")
        self.assertIn("GLOBAL_CPU_CAPACITY_EXHAUSTED", blocked["reason_codes"])

        operator = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-sweep-operator",
            tenant_id="platform",
            scopes=frozenset(["video.capacity.admin"]),
            roles=frozenset(["operator"]),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        self.repository.reconcile_capacity_reservation(
            attempt_id,
            operator,
            "supervisor-exit:{}:confirmed".format(attempt_id),
            "supervisor confirmed expired worker process termination",
        )
        resumed = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(other_job, "check")
        self.assertEqual(resumed["status"], "completed")

    def test_capacity_sweep_and_expired_attempt_recovery_share_lock_order(self):
        if not os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"):
            self.skipTest("row-lock concurrency acceptance requires PostgreSQL")
        tenant = "capacity-sweep-race-" + str(uuid4())
        job_id = self._create_tenant_job(tenant, operation="video.hls.package")
        self._seed_capacity([tenant], pool_cpu=1, tenant_attempts=1, tenant_cpu=1)
        with mock.patch(
            "video_streaming.settings.ATTEMPT_CGROUP_V2_ENABLED", True
        ):
            attempt_id, _number, _token, _expiry = self.repository.claim_node_attempt(
                job_id, "check", lease_owner="worker-expired-during-sweep-race"
            )
        expired_at = utcnow() - timedelta(seconds=1)
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            attempt.lease_expires_at = expired_at
            reservation.lease_expires_at = expired_at

        barrier = threading.Barrier(2)

        def quarantine():
            barrier.wait(timeout=10)
            return self.repository.mark_expired_capacity_reservations_for_reconciliation(
                limit=100
            )

        def recover():
            barrier.wait(timeout=10)
            return self.repository.recover_expired_attempts(
                now=utcnow() + timedelta(seconds=1), limit=100
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            sweep_future = executor.submit(quarantine)
            recovery_future = executor.submit(recover)
            sweep_result = sweep_future.result(timeout=15)
            recovery_result = recovery_future.result(timeout=15)

        # Either serialized path may quarantine the reservation first:
        # the sweep counts an explicit reservation transition, while recovery
        # returns False when termination evidence is absent even though it
        # marks the reservation RECONCILE_REQUIRED. Assert the durable safety
        # invariant rather than either method's implementation-specific count.
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            attempt = session.get(AttemptRecord, attempt_id)
            self.assertEqual(reservation.state, "RECONCILE_REQUIRED")
            self.assertIsNone(reservation.released_at)
            self.assertIn(
                (
                    reservation.decision_json.get("release_reason"),
                    reservation.decision_json.get("reconciliation_reason"),
                ),
                (
                    (
                        "lease_expired_pending_process_reconciliation",
                        None,
                    ),
                    (None, "WORKER_TERMINATION_UNVERIFIED"),
                ),
            )
            self.assertEqual(attempt.state, "RUNNING")
        self.assertGreaterEqual(sweep_result, 0)
        self.assertGreaterEqual(recovery_result, 0)

    def test_job_cancellation_releases_capacity_reservation(self):
        tenant = "capacity-cancel-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        self._seed_capacity([tenant], pool_cpu=1, tenant_attempts=1, tenant_cpu=1)
        attempt_id, _number, token, _expiry = self.repository.claim_node_attempt(
            job_id, "check", lease_owner="worker-cancel"
        )
        self.assertTrue(self.repository.cancel_attempt(
            job_id, "check", attempt_id,
            reason="operator cancelled", lease_token=token,
        ))
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "RELEASED")
            self.assertEqual(
                reservation.decision_json["release_reason"], "attempt_cancelled"
            )

    def test_duplicate_node_delivery_creates_only_one_capacity_reservation(self):
        if not os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"):
            self.skipTest("duplicate-claim concurrency acceptance requires PostgreSQL")
        tenant = "capacity-duplicate-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        self._seed_capacity([tenant], pool_cpu=2, tenant_attempts=2, tenant_cpu=2)
        started = threading.Event()
        release = threading.Event()

        def handler(_node, _context):
            started.set()
            self.assertTrue(release.wait(timeout=10))
            return {"validation_report": dict(VALID)}

        executor = self.executor(handler)
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(executor.execute, job_id, "check")
            self.assertTrue(started.wait(timeout=10))
            duplicate = executor.execute(job_id, "check")
            self.assertEqual(duplicate["status"], "already_running")
            with self.repository._session() as session:
                active = session.query(CapacityReservationRecord).filter_by(
                    job_id=job_id, state="RESERVED"
                ).all()
                self.assertEqual(len(active), 1)
            release.set()
            completed = first.result(timeout=15)

        self.assertEqual(completed["status"], "completed")
        with self.repository._session() as session:
            reservations = session.query(CapacityReservationRecord).filter_by(
                job_id=job_id
            ).all()
            self.assertEqual(len(reservations), 1)
            self.assertEqual(reservations[0].state, "RELEASED")

    def test_global_capacity_serializes_claims_across_tenants(self):
        if not os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"):
            self.skipTest("row-lock concurrency acceptance requires PostgreSQL")
        tenants = ["capacity-global-a-" + str(uuid4()), "capacity-global-b-" + str(uuid4())]
        jobs = [self._create_tenant_job(tenant) for tenant in tenants]
        pool_id = self._seed_capacity(tenants, pool_cpu=1, tenant_attempts=1, tenant_cpu=1)
        barrier = threading.Barrier(2)

        def claim(job_id, index):
            barrier.wait(timeout=10)
            try:
                result = self.repository.claim_node_attempt(
                    job_id, "check", lease_owner="global-worker-" + str(index)
                )
                return ("claimed", result[0])
            except CapacityUnavailable as exc:
                return ("deferred", tuple(exc.reason_codes))

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(
                lambda pair: claim(pair[1], pair[0]), enumerate(jobs)
            ))
        self.assertEqual(sum(item[0] == "claimed" for item in outcomes), 1)
        self.assertEqual(sum(item[0] == "deferred" for item in outcomes), 1)
        deferred_outcomes = [
            item[1] for item in outcomes if item[0] == "deferred"
        ]
        self.assertIn(
            "GLOBAL_CPU_CAPACITY_EXHAUSTED", deferred_outcomes[0]
        )
        with self.repository._session() as session:
            active = session.query(CapacityReservationRecord).filter_by(
                pool_id=pool_id, state="RESERVED"
            ).all()
            self.assertEqual(len(active), 1)
            self.assertEqual(sum(item.cpu_units for item in active), 1)

    def test_capacity_pool_provisioning_is_versioned_and_audited(self):
        self._retire_default_unowned_job_for_pool_activation()
        operator = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-pool-operator",
            tenant_id="platform",
            scopes=frozenset(["video.capacity.admin"]),
            roles=frozenset(["operator"]),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        pool_id = "operator-cpu-pool-" + str(uuid4())
        first = self.repository.provision_capacity_pool(
            pool_id, 4, operator, "initial CPU pool", enabled=True
        )
        second = self.repository.provision_capacity_pool(
            pool_id, 8, operator, "expand CPU pool", enabled=True
        )
        tenant = "capacity-pool-shrink-" + str(uuid4())
        self.repository.provision_tenant_capacity_policy(
            tenant, 2, 4, operator, "grant capacity for shrink guard"
        )
        job_id = self._create_tenant_job(
            tenant, enqueue_dispatch=True
        )
        self.repository.claim_node_attempt(
            job_id, "check", lease_owner="pool-shrink-guard", cpu_units=2
        )
        with self.assertRaisesRegex(InvalidStateTransition, "below reserved capacity"):
            self.repository.provision_capacity_pool(
                pool_id, 1, operator,
                "unsafe shrink below active reservation", enabled=True,
            )
        self.assertEqual(first["policy_version"], 1)
        self.assertEqual(second["policy_version"], 2)
        pools = self.repository.list_capacity_pools(operator, limit=20)
        self.assertTrue(any(item["pool_id"] == pool_id for item in pools))
        pool_audit = self.repository.list_capacity_pool_audit_events(
            operator, pool_id=pool_id, limit=20
        )
        self.assertEqual(
            [item["policy_version"] for item in reversed(pool_audit)], [1, 2]
        )
        with self.assertRaisesRegex(ValueError, "must remain disabled"):
            self.repository.provision_capacity_pool(
                "gpu-disabled", 8, operator, "GPU not approved",
                enabled=True, pool_kind="GPU",
            )
        with self.repository._session() as session:
            audits = session.query(CapacityPoolAuditRecord).filter_by(
                pool_id=pool_id
            ).order_by(CapacityPoolAuditRecord.policy_version).all()
            self.assertEqual([item.policy_version for item in audits], [1, 2])
            self.assertIsNone(audits[0].previous_cpu_capacity_units)
            self.assertEqual(audits[1].previous_cpu_capacity_units, 4)
            self.assertTrue(audits[1].previous_enabled)
        self._assert_capacity_audit_is_append_only(
            CapacityPoolAuditRecord, audits[0].id
        )

    def test_tenant_capacity_policy_changes_are_audited(self):
        self._retire_default_unowned_job_for_pool_activation()
        tenant = "capacity-policy-" + str(uuid4())
        operator = RequestPrincipal(
            issuer="https://issuer.example",
            subject="capacity-operator",
            tenant_id="platform",
            scopes=frozenset(["video.capacity.admin"]),
            roles=frozenset(["operator"]),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        first = self.repository.provision_tenant_capacity_policy(
            tenant, 3, 5, operator, "initial capacity grant"
        )
        second = self.repository.provision_tenant_capacity_policy(
            tenant, 2, 4, operator, "reduce tenant concurrency"
        )
        self.repository.provision_capacity_pool(
            "policy-audit-pool-" + str(uuid4()), 4, operator,
            "CPU pool for policy shrink guard", enabled=True,
        )
        job_id = self._create_tenant_job(
            tenant, enqueue_dispatch=True
        )
        attempt_id, _number, token, _expiry = self.repository.claim_node_attempt(
            job_id, "check", lease_owner="policy-shrink-guard", cpu_units=2
        )
        with self.assertRaisesRegex(InvalidStateTransition, "below reserved usage"):
            self.repository.provision_tenant_capacity_policy(
                tenant, 1, 1, operator, "unsafe policy shrink below active usage"
            )
        self.assertEqual(first["policy_version"], 1)
        self.assertEqual(second["policy_version"], 2)
        policies = self.repository.list_tenant_capacity_policies(
            operator, limit=20
        )
        self.assertTrue(any(item["tenant_id"] == tenant for item in policies))
        policy_audit = self.repository.list_tenant_capacity_policy_audit_events(
            operator, tenant_id=tenant, limit=20
        )
        self.assertEqual(
            [item["policy_version"] for item in reversed(policy_audit)], [1, 2]
        )
        with self.repository._session() as session:
            audits = session.query(TenantCapacityPolicyAuditRecord).filter_by(
                tenant_id=tenant
            ).order_by(TenantCapacityPolicyAuditRecord.policy_version).all()
            self.assertEqual([item.policy_version for item in audits], [1, 2])
            self.assertEqual(audits[1].previous_max_active_attempts, 3)
            self.assertEqual(audits[1].previous_max_cpu_units, 5)
        self._assert_capacity_audit_is_append_only(
            TenantCapacityPolicyAuditRecord, audits[0].id
        )

    def test_enabled_cpu_pool_rejects_unreserved_legacy_claims_and_unowned_jobs(self):
        self._retire_default_unowned_job_for_pool_activation()
        tenant = "capacity-legacy-block-" + str(uuid4())

        principal = RequestPrincipal(
            issuer="https://issuer.example",
            subject="legacy-capacity-test-" + tenant,
            tenant_id=tenant,
            scopes=frozenset(["video.jobs:create"]),
            roles=frozenset(),
            authentication_method="test",
            expires_at=utcnow() + timedelta(hours=1),
        )
        job_id = str(uuid4())
        legacy_plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [node("check", "video.input.check")],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="legacy-capacity-" + job_id,
            request_hash="d" * 64,
            execution_plan=legacy_plan,
            execution_backend="durable_vod_v1",
            owner_principal=principal,
        )
        self._seed_capacity([tenant])

        with self.assertRaisesRegex(
                InvalidStateTransition, "legacy Attempt claims are disabled"):
            self.repository.claim_attempt(
                job_id, "check", lease_owner="legacy-worker",
                execution_backend="celery",
            )
        with self.assertRaisesRegex(
                InvalidStateTransition, "publication Attempt claims are disabled"):
            self.repository.claim_publication_attempt(
                job_id, "check", lease_owner="legacy-publisher",
            )
        with self.assertRaisesRegex(
                InvalidStateTransition, "legacy start_attempt is disabled"):
            self.repository.start_attempt(job_id, "check")
        with self.repository._session() as session:
            self.assertIsNone(
                session.get(WorkflowTenantDispatchCursorRecord, tenant)
            )

        unowned_id = str(uuid4())
        unowned_plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": unowned_id,
            "nodes": [node("check", "video.input.check")],
        }
        with self.assertRaisesRegex(
                InvalidStateTransition, "new Jobs require tenant ownership"):
            self.repository.create_job(
                job_id=unowned_id,
                idempotency_key="unowned-capacity-" + unowned_id,
                request_hash="e" * 64,
                execution_plan=unowned_plan,
                execution_backend="celery",
            )

    def test_legacy_tasks_cannot_claim_durable_owned_processing_or_publication(self):
        with self.assertRaises(InvalidStateTransition):
            self.repository.claim_attempt(
                self.job_id, "check", lease_owner="legacy-celery-worker"
            )
        with self.assertRaises(InvalidStateTransition):
            self.repository.claim_publication_attempt(
                self.job_id, "check", lease_owner="legacy-celery-worker"
            )
        result = self.executor(
            lambda _node, _context: {"validation_report": dict(VALID)}
        ).execute(self.job_id, "check")
        self.assertEqual(result["status"], "completed")

    def test_node_claim_enforces_dependencies_and_completes_workflow(self):
        executor = self.executor(lambda _node, _context: {
            "validation_report": dict(VALID),
            "metrics": {"cpu_seconds": 0.01},
        })
        self.assertEqual(
            self.repository.get_ready_node_ids(self.job_id), ["check"]
        )
        blocked = executor.execute(self.job_id, "analyze")
        self.assertEqual(blocked["status"], "dependencies_pending")

        first = executor.execute(self.job_id, "check")
        self.assertEqual(first["status"], "completed")
        self.assertEqual(
            self.repository.get_ready_node_ids(self.job_id), ["analyze"]
        )
        duplicate = executor.execute(self.job_id, "check")
        self.assertEqual(duplicate["status"], "already_completed")

        second = executor.execute(self.job_id, "analyze")
        self.assertEqual(second["status"], "completed")
        self.assertEqual(self.repository.get_ready_node_ids(self.job_id), [])
        snapshot = self.repository.get_job_snapshot(self.job_id)
        self.assertEqual(snapshot["status"], "FINISHED")
        self.assertTrue(all(stage["status"] == "FINISHED" for stage in snapshot["stages"]))

    def test_handler_artifacts_are_persisted_and_passed_to_dependent_node(self):
        observed = {}
        checksum = "a" * 64

        def handler(current_node, context):
            if current_node["node_id"] == "check":
                return {
                    "validation_report": dict(VALID),
                    "artifacts": [{
                        "logical_name": "source-video",
                        "artifact_type": "media_file",
                        "uri": (
                            "s3://media-output/.attempts/"
                            + context.attempt_id + "/source.mp4"
                        ),
                        "media_type": "video/mp4",
                        "size_bytes": 1234,
                        "checksum_sha256": checksum,
                    }],
                }
            observed.update(context.input_artifacts)
            return {"validation_report": dict(VALID)}

        executor = self.executor(handler)
        self.assertEqual(executor.execute(self.job_id, "check")["status"], "completed")
        self.assertEqual(executor.execute(self.job_id, "analyze")["status"], "completed")
        self.assertIn("check", observed)
        self.assertEqual(observed["check"][0]["logical_name"], "source-video")
        self.assertEqual(observed["check"][0]["checksum_sha256"], checksum)
        self.assertTrue(observed["check"][0]["uri"].startswith("s3://"))
        snapshot = self.repository.get_job_snapshot(self.job_id)
        artifact = snapshot["stages"][0]["artifacts"][0]
        attempt = snapshot["stages"][0]["attempts"][0]
        self.assertEqual(artifact["attempt_id"], attempt["id"])

    def test_retry_wait_can_transition_to_terminal_failure(self):
        self.assertIn(
            StageState.FAILED,
            ALLOWED_STAGE_TRANSITIONS[StageState.RETRY_WAIT],
        )

    def test_node_cannot_publish_local_paths_as_artifacts(self):
        def handler(_node, _context):
            return {
                "validation_report": dict(VALID),
                "artifacts": [{
                    "logical_name": "local-video",
                    "artifact_type": "media_file",
                    "uri": "/tmp/worker-a/video.mp4",
                    "media_type": "video/mp4",
                    "size_bytes": 10,
                    "checksum_sha256": "b" * 64,
                }],
            }
        result = self.executor(handler).execute(self.job_id, "check")
        self.assertEqual(result["status"], "retryable_failure")
        stage = self.repository.get_stage_snapshot(self.job_id, "check")
        self.assertEqual(stage["status"], "RETRY_WAIT")
        self.assertEqual(stage["artifacts"], [])

    def test_ready_node_scheduler_recovers_only_expired_processing_lease(self):
        _attempt_id, _number, _token, expires_at = (
            self.repository.claim_node_attempt(
                self.job_id, "check", lease_owner="worker-crashed",
                lease_ttl_seconds=30,
            )
        )
        self.assertEqual(self.repository.get_ready_node_ids(self.job_id), [])
        recovered = self.repository.get_ready_node_ids(
            self.job_id, now=expires_at + timedelta(seconds=1)
        )
        self.assertEqual(recovered, ["check"])

    def _make_retry_due(self, job_id):
        from video_streaming.workflows.repository import (
            AttemptRecord, StageRecord, WorkflowRecord, utcnow,
        )

        with self.repository._session.begin() as session:
            attempt = (
                session.query(AttemptRecord)
                .join(StageRecord, StageRecord.id == AttemptRecord.stage_id)
                .join(WorkflowRecord, WorkflowRecord.id == StageRecord.workflow_id)
                .filter(WorkflowRecord.job_id == job_id)
                .order_by(AttemptRecord.attempt_number.desc())
                .first()
            )
            self.assertIsNotNone(attempt)
            attempt.finished_at = utcnow() - timedelta(seconds=10)

    def test_crash_after_side_effect_reuses_stable_idempotency_key(self):
        seen_keys = set()
        logical_effects = []
        attempts = []

        def handler(_node, context):
            attempts.append(context.idempotency_key)
            if context.idempotency_key not in seen_keys:
                seen_keys.add(context.idempotency_key)
                logical_effects.append(context.idempotency_key)
                raise RuntimeError("worker crashed after external acceptance")
            return {"validation_report": dict(VALID)}

        executor = self.executor(handler)
        first = executor.execute(self.job_id, "check")
        self.assertEqual(first["status"], "retryable_failure")
        self._make_retry_due(self.job_id)
        second = executor.execute(self.job_id, "check")
        self.assertEqual(second["status"], "completed")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(set(attempts)), 1)
        self.assertEqual(len(logical_effects), 1)

    def test_operation_retry_contract_and_typed_permanent_failure_are_enforced(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [node("funnel", "video.inputs.funnel")],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="never-retry-" + job_id,
            request_hash="e" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        never_retry = self.executor(
            lambda _node, _context: (_ for _ in ()).throw(
                RuntimeError("deterministic funnel validation failure")
            )
        ).execute(job_id, "funnel")
        self.assertEqual(never_retry["status"], "failed")

        permanent = self.executor(
            lambda _node, _context: (_ for _ in ()).throw(
                PermanentOperationError("invalid media input")
            )
        ).execute(self.job_id, "check")
        self.assertEqual(permanent["status"], "failed")

    def test_worker_records_contract_version_mismatch_before_handler(self):
        from unittest.mock import patch

        calls = []
        original_get_stage_snapshot = self.repository.get_stage_snapshot

        def mismatched_stage_snapshot(job_id, stage_key):
            stage = original_get_stage_snapshot(job_id, stage_key)
            stage["operation_contract_version"] += 1
            return stage

        with patch.object(
                self.repository,
                "get_stage_snapshot",
                side_effect=mismatched_stage_snapshot):
            result = self.executor(
                lambda *_args: calls.append("called")
            ).execute(self.job_id, "check")
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["error_code"], "OperationContractVersionMismatch")
        self.assertEqual(calls, [])
        stage = self.repository.get_stage_snapshot(self.job_id, "check")
        self.assertEqual(stage["status"], "FAILED")
        self.assertEqual(stage["attempts"][-1]["status"], "FAILED")

    def test_terminal_job_failure_does_not_schedule_another_retry(self):
        def handler(_node, _context):
            with self.repository._session.begin() as session:
                from video_streaming.workflows.repository import JobRecord
                job = session.get(JobRecord, self.job_id)
                job.state = "FAILED"
            raise RuntimeError("worker failed after sibling job failure")

        result = self.executor(handler).execute(self.job_id, "check")
        self.assertEqual(result["status"], "terminal")
        self.assertEqual(result["job_status"], "FAILED")
        stage = self.repository.get_stage_snapshot(self.job_id, "check")
        self.assertEqual(stage["status"], "CANCELLED")

    def test_retryable_failure_returns_bounded_exponential_delay(self):
        executor = self.executor(
            lambda _node, _context: (_ for _ in ()).throw(RuntimeError("retry"))
        )
        first = executor.execute(self.job_id, "check")
        self.assertEqual(first["status"], "retryable_failure")
        self.assertEqual(first["retry_after_seconds"], 1.0)
        self._make_retry_due(self.job_id)
        second = executor.execute(self.job_id, "check")
        self.assertEqual(second["status"], "retryable_failure")
        self.assertEqual(second["retry_after_seconds"], 2.0)

    def test_fixed_retry_policy_does_not_exponentially_grow(self):
        plan = self.repository.get_execution_plan(self.job_id)["plan"]
        plan["nodes"][0]["retry_policy"].update({
            "backoff": "fixed", "initial_delay_seconds": 7, "max_delay_seconds": 10,
        })
        job_id = str(uuid4())
        plan["job_id"] = job_id
        self.repository.create_job(
            job_id=job_id, idempotency_key="fixed-retry-" + job_id,
            request_hash="d" * 64, execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        executor = self.executor(
            lambda _node, _context: (_ for _ in ()).throw(RuntimeError("retry"))
        )
        result = executor.execute(job_id, "check")
        self.assertEqual(result["retry_after_seconds"], 7.0)

    def test_duplicate_delivery_during_live_attempt_does_not_run_handler_twice(self):
        nested_results = []
        calls = []
        executor = None

        def handler(_node, _context):
            calls.append(1)
            nested_results.append(executor.execute(self.job_id, "check"))
            return {"validation_report": dict(VALID)}

        executor = self.executor(handler)
        outer = executor.execute(self.job_id, "check")
        self.assertEqual(outer["status"], "completed")
        self.assertEqual(nested_results[0]["status"], "already_running")
        self.assertEqual(len(calls), 1)

    def test_cancellation_fences_completion_after_handler_returns(self):
        def handler(_node, context):
            context.cancel(reason="operator requested cancellation")
            return {"validation_report": dict(VALID)}

        result = self.executor(handler).execute(self.job_id, "check")
        self.assertEqual(result["status"], "cancelled")
        snapshot = self.repository.get_job_snapshot(self.job_id)
        self.assertEqual(snapshot["status"], "CANCELLED")
        self.assertEqual(snapshot["stages"][0]["status"], "CANCELLED")

    def test_handler_exception_after_cancellation_is_reported_as_cancelled(self):
        def handler(_node, context):
            context.cancel(reason="operator requested cancellation")
            raise RuntimeError("handler observed cancellation")
        result = self.executor(handler).execute(self.job_id, "check")
        self.assertEqual(result["status"], "cancelled")
        snapshot = self.repository.get_job_snapshot(self.job_id)
        self.assertEqual(snapshot["status"], "CANCELLED")
        self.assertEqual(snapshot["stages"][0]["status"], "CANCELLED")

    def test_cancellation_by_sibling_node_fences_live_worker_completion(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1, "workflow_name": "video.vod",
            "workflow_version": "1", "job_id": job_id,
            "nodes": [
                node("active", "video.input.check"),
                node("canceller", "video.output.bucket.check"),
            ],
        }
        self.repository.create_job(
            job_id=job_id, idempotency_key="sibling-cancel-" + job_id,
            request_hash="c" * 64, execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        other_id, _, other_token, _ = self.repository.claim_node_attempt(
            job_id, "canceller", lease_owner="worker-2", lease_ttl_seconds=30,
        )
        def handler(_node, context):
            self.repository.cancel_attempt(
                job_id, "canceller", other_id,
                reason="sibling requested cancellation", lease_token=other_token,
            )
            self.assertTrue(context.is_cancelled())
            self.assertTrue(context.is_terminal())
            return {"validation_report": dict(VALID)}
        result = self.executor(handler).execute(job_id, "active")
        self.assertEqual(result["status"], "cancelled")
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], "CANCELLED")
        stages = {stage["key"]: stage for stage in snapshot["stages"]}
        self.assertEqual(stages["active"]["status"], "CANCELLED")
        self.assertEqual(stages["active"]["attempts"][-1]["status"], "CANCELLED")
        self.assertEqual(stages["canceller"]["status"], "CANCELLED")
        self.assertFalse(stages["active"]["artifacts"])

    def test_terminal_sibling_failure_stops_active_node_without_overwriting_failure(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1, "workflow_name": "video.vod",
            "workflow_version": "1", "job_id": job_id,
            "nodes": [
                node("active", "video.input.check"),
                node("failing", "video.output.bucket.check"),
            ],
        }
        self.repository.create_job(
            job_id=job_id, idempotency_key="sibling-failure-" + job_id,
            request_hash="f" * 64, execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        failed_id, _, failed_token, _ = self.repository.claim_node_attempt(
            job_id, "failing", lease_owner="worker-failing", lease_ttl_seconds=30,
        )

        cancellation_checks = []

        def handler(_node, context):
            self.assertTrue(self.repository.fail_attempt(
                job_id, "failing", failed_id,
                retryable=False,
                error_code="SIBLING_FAILED",
                error_message="terminal sibling failure",
                lease_token=failed_token,
            ))
            self.assertTrue(context.is_terminal())
            cancellation_checks.append(context.is_cancelled())
            context.cancel(reason="sibling failed the workflow")
            raise AttemptLeaseLost("workflow is terminal")

        result = self.executor(handler).execute(job_id, "active")
        self.assertEqual(cancellation_checks, [False])
        self.assertEqual(result["status"], "terminal")
        self.assertEqual(result["job_status"], "FAILED")
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], "FAILED")
        self.assertEqual(snapshot["workflow"]["status"], "FAILED")
        stages = {stage["key"]: stage for stage in snapshot["stages"]}
        self.assertEqual(stages["active"]["status"], "CANCELLED")
        self.assertEqual(stages["failing"]["status"], "FAILED")

    def test_media_attempt_uses_cgroup_and_persists_kernel_usage_metrics(self):
        from video_streaming.workflows import executor as executor_module

        observed = {"active": False}

        class FakeCgroup:
            def usage(self):
                observed["usage_inside_scope"] = observed["active"]
                return {
                    "cpu": {"usage_usec": 2500000},
                    "memory_peak_bytes": 4096,
                }

        @contextmanager
        def fake_scope(attempt_id, receipt_context=None, receipt_sink=None, **_kwargs):
            observed["scope_attempt_id"] = attempt_id
            observed["receipt_context"] = receipt_context
            observed["receipt_sink"] = receipt_sink
            observed["active"] = True
            try:
                yield FakeCgroup()
            finally:
                observed["active"] = False

        def handler(_node, _context):
            observed["handler_inside_scope"] = observed["active"]
            return {
                "validation_report": dict(VALID),
                "metrics": {"cpu_seconds": 1.0, "peak_memory_bytes": 1024},
            }

        contracts = dict(executor_module.OPERATION_CONTRACTS)
        contracts["video.input.check"] = replace(
            contracts["video.input.check"],
            cancellation="process_group_termination",
        )
        with mock.patch.object(
                executor_module, "OPERATION_CONTRACTS", contracts):
            with mock.patch.object(
                    executor_module, "attempt_cgroup_scope", fake_scope):
                result = self.executor(handler).execute(self.job_id, "check")

        self.assertEqual(result["status"], "completed")
        self.assertTrue(observed["handler_inside_scope"])
        self.assertTrue(observed["usage_inside_scope"])
        self.assertFalse(observed["active"])
        attempt = self.repository.get_job_snapshot(self.job_id)[
            "stages"
        ][0]["attempts"][-1]
        self.assertEqual(observed["scope_attempt_id"], attempt["id"])
        self.assertEqual(observed["receipt_context"]["job_id"], self.job_id)
        self.assertEqual(observed["receipt_context"]["worker_id"], "worker-1")
        self.assertEqual(
            len(observed["receipt_context"]["lease_identity_sha256"]), 64
        )
        self.assertTrue(callable(observed["receipt_sink"]))
        self.assertEqual(attempt["cpu_seconds"], 2.5)
        self.assertEqual(attempt["peak_memory_bytes"], 4096)

    def test_unverified_cgroup_cleanup_quarantines_attempt_without_retry(self):
        from video_streaming.execution import cgroup_v2
        from video_streaming.workflows import executor as executor_module

        class FakeCgroup:
            def usage(self):
                return {
                    "cpu": {"usage_usec": 250000},
                    "memory_peak_bytes": 4096,
                }

        @contextmanager
        def failing_scope(
                attempt_id, receipt_context=None, receipt_sink=None,
                scope_register=None, scope_mark_cleanup_pending=None,
                **_kwargs):
            registered = scope_register({
                "scope_id": "attempt-" + attempt_id,
                "scope_device": 1,
                "scope_inode": 2,
                "boot_id": "boot-test",
            })
            if registered is not True:
                raise AssertionError("scope was not registered before execution")
            try:
                yield FakeCgroup()
            finally:
                scope_mark_cleanup_pending("CgroupV2CleanupError")
            raise cgroup_v2.CgroupV2CleanupError(
                "synthetic termination evidence failure"
            )

        contracts = dict(executor_module.OPERATION_CONTRACTS)
        contracts["video.input.check"] = replace(
            contracts["video.input.check"],
            cancellation="process_group_termination",
        )
        with mock.patch(
                "video_streaming.workflows.repository._operation_requires_termination_evidence",
                return_value=True):
            with mock.patch.object(
                    executor_module, "OPERATION_CONTRACTS", contracts):
                with mock.patch.object(
                        executor_module, "attempt_cgroup_scope", failing_scope):
                    with mock.patch.object(
                            self.repository, "fail_attempt",
                            wraps=self.repository.fail_attempt) as fail_attempt:
                        result = self.executor(
                            lambda _node, _context: {"validation_report": dict(VALID)}
                        ).execute(self.job_id, "check")

        self.assertEqual(result["status"], "termination_unverified")
        fail_attempt.assert_not_called()
        snapshot = self.repository.get_job_snapshot(self.job_id)
        attempt = snapshot["stages"][0]["attempts"][-1]
        self.assertEqual(attempt["status"], AttemptState.RUNNING.value)
        with self.repository._session() as session:
            stored_attempt = session.get(AttemptRecord, attempt["id"])
            self.assertIsNotNone(stored_attempt.lease_token_hash)
        self.assertEqual(
            attempt["error_code"], "WORKER_TERMINATION_UNVERIFIED"
        )
        with self.repository._session() as session:
            events = session.execute(
                select(WorkflowEventRecord).where(
                    WorkflowEventRecord.job_id == self.job_id,
                    WorkflowEventRecord.event_type
                    == "ATTEMPT_TERMINATION_UNVERIFIED",
                )
            ).scalars().all()
        self.assertEqual(len(events), 1)

    def test_durable_scope_ownership_survives_attempt_lease_recovery(self):
        snapshot = self.repository.get_job_snapshot(self.job_id)
        stage_id = self.repository.get_stage_snapshot(
            self.job_id, "check"
        )["id"]
        workflow_id = snapshot["workflow"]["id"]
        attempt_id, _number, token, _expiry = self.repository.claim_node_attempt(
            self.job_id, "check", lease_owner="worker-1"
        )
        lease_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        receipt_context = {
            "job_id": self.job_id,
            "workflow_id": workflow_id,
            "stage_id": stage_id,
            "lease_identity_sha256": lease_hash,
            "worker_id": "worker-1",
        }
        with mock.patch(
                "video_streaming.workflows.repository._operation_requires_termination_evidence",
                return_value=True):
            self.assertTrue(self.repository.register_attempt_scope(
                attempt_id,
                receipt_context,
                {
                    "scope_id": "attempt-" + attempt_id,
                    "scope_device": 1,
                    "scope_inode": 2,
                    "boot_id": "boot-test",
                },
            ))

        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.state = AttemptState.RETRYABLE.value
            attempt.lease_owner = None
            attempt.lease_token_hash = None
            attempt.lease_expires_at = None
            attempt.heartbeat_at = None

        sealed = []
        with mock.patch(
                "video_streaming.workflows.repository._operation_requires_termination_evidence",
                return_value=True):
            fenced_hash = self.repository.fence_supervisor_scope_for_termination(
                attempt_id,
                "worker-1",
                lease_hash,
                lambda: sealed.append(True),
            )
        self.assertEqual(fenced_hash, lease_hash)
        self.assertEqual(sealed, [True])
        with self.repository._session() as session:
            scope = session.execute(
                select(AttemptScopeOwnershipRecord).where(
                    AttemptScopeOwnershipRecord.attempt_id == attempt_id
                )
            ).scalar_one()
        self.assertEqual(scope.worker_id, "worker-1")
        self.assertEqual(scope.lease_identity_sha256, lease_hash)
        self.assertEqual(scope.state, "TERMINATION_PENDING")

    def test_fenced_unreserved_scope_cannot_be_renewed_after_clock_step(self):
        snapshot = self.repository.get_job_snapshot(self.job_id)
        stage_id = self.repository.get_stage_snapshot(
            self.job_id, "check"
        )["id"]
        workflow_id = snapshot["workflow"]["id"]
        attempt_id, _number, token, _expiry = self.repository.claim_node_attempt(
            self.job_id, "check", lease_owner="worker-1"
        )
        lease_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        receipt_context = {
            "job_id": self.job_id,
            "workflow_id": workflow_id,
            "stage_id": stage_id,
            "lease_identity_sha256": lease_hash,
            "worker_id": "worker-1",
        }
        with mock.patch(
                "video_streaming.workflows.repository._operation_requires_termination_evidence",
                return_value=True):
            self.repository.register_attempt_scope(
                attempt_id,
                receipt_context,
                {
                    "scope_id": "attempt-" + attempt_id,
                    "scope_device": 1,
                    "scope_inode": 3,
                    "boot_id": "boot-clock-test",
                },
            )
        expired_at = utcnow() - timedelta(seconds=1)
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = expired_at
        with mock.patch(
                "video_streaming.workflows.repository._operation_requires_termination_evidence",
                return_value=True):
            self.assertEqual(
                self.repository.fence_supervisor_scope_for_termination(
                    attempt_id,
                    "worker-1",
                    lease_hash,
                    lambda: None,
                ),
                lease_hash,
            )

        # The renewing host's clock moves backwards, so the legacy expiry
        # comparison alone would accept this heartbeat.
        with mock.patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=expired_at - timedelta(minutes=1)):
            with self.assertRaises(AttemptLeaseLost):
                self.repository.renew_attempt_lease(
                    self.job_id, "check", attempt_id, token
                )
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            stored_expiry = attempt.lease_expires_at
            if stored_expiry.tzinfo is None:
                stored_expiry = stored_expiry.replace(tzinfo=timezone.utc)
            self.assertEqual(stored_expiry, expired_at)

    def test_legacy_unreserved_scan_failure_persists_fairness_cooldown(self):
        attempt_id, _number, _token, _expiry = self.repository.claim_node_attempt(
            self.job_id, "check", lease_owner="worker-legacy"
        )
        now = utcnow()
        self.assertTrue(self.repository.mark_supervisor_scan_failed(
            attempt_id, "scope_lookup_failed", now=now
        ))
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            stored_scan_time = attempt.supervisor_scan_attempted_at
            if stored_scan_time.tzinfo is None:
                stored_scan_time = stored_scan_time.replace(tzinfo=timezone.utc)
            self.assertEqual(stored_scan_time, now)

    def test_cgroup_counter_read_failure_does_not_change_handler_outcome(self):
        from video_streaming.workflows import executor as executor_module

        class BrokenCgroup:
            def usage(self):
                raise OSError("synthetic counter read failure")

        @contextmanager
        def fake_scope(_attempt_id, receipt_context=None, receipt_sink=None, **_kwargs):
            yield BrokenCgroup()

        contracts = dict(executor_module.OPERATION_CONTRACTS)
        contracts["video.input.check"] = replace(
            contracts["video.input.check"],
            cancellation="process_group_termination",
        )
        with mock.patch.object(
                executor_module, "OPERATION_CONTRACTS", contracts):
            with mock.patch.object(
                    executor_module, "attempt_cgroup_scope", fake_scope):
                result = self.executor(
                    lambda _node, _context: (_ for _ in ()).throw(
                        PermanentOperationError("deterministic media rejection")
                    )
                ).execute(self.job_id, "check")

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_code"], "PermanentOperationError")
        attempt = self.repository.get_job_snapshot(self.job_id)[
            "stages"
        ][0]["attempts"][-1]
        self.assertEqual(attempt["error_code"], "PermanentOperationError")
        self.assertEqual(
            attempt["metrics"]["cgroup_metrics_status"], "unavailable"
        )
        self.assertEqual(
            attempt["metrics"]["cgroup_metrics_error_code"], "OSError"
        )

    def test_media_attempt_persists_cgroup_usage_when_handler_fails(self):
        from video_streaming.workflows import executor as executor_module

        class FakeCgroup:
            def usage(self):
                return {
                    "cpu": {"usage_usec": 750000},
                    "memory_peak_bytes": 8192,
                }

        @contextmanager
        def fake_scope(_attempt_id, receipt_context=None, receipt_sink=None, **_kwargs):
            yield FakeCgroup()

        contracts = dict(executor_module.OPERATION_CONTRACTS)
        contracts["video.input.check"] = replace(
            contracts["video.input.check"],
            cancellation="process_group_termination",
        )
        with mock.patch.object(
                executor_module, "OPERATION_CONTRACTS", contracts):
            with mock.patch.object(
                    executor_module, "attempt_cgroup_scope", fake_scope):
                result = self.executor(
                    lambda _node, _context: (_ for _ in ()).throw(
                        RuntimeError("synthetic media failure")
                    )
                ).execute(self.job_id, "check")

        self.assertEqual(result["status"], "retryable_failure")
        attempt = self.repository.get_job_snapshot(self.job_id)[
            "stages"
        ][0]["attempts"][-1]
        self.assertEqual(attempt["cpu_seconds"], 0.75)
        self.assertEqual(attempt["peak_memory_bytes"], 8192)

    def test_handler_registry_must_cover_every_plan_operation(self):
        with self.assertRaisesRegex(ValueError, "exactly cover"):
            WorkflowNodeExecutor(
                self.repository,
                {"video.input.check": lambda *_: {"validation_report": VALID}},
                worker_id="worker-1",
            )


    def test_late_supervisor_receipt_releases_quarantined_reservation_and_replays(self):
        tenant = "capacity-late-receipt-" + str(uuid4())
        job_id = self._create_tenant_job(tenant)
        self._seed_capacity([tenant], pool_cpu=2, tenant_attempts=2, tenant_cpu=2)
        attempt_id, _number, _token, _expiry = self.repository.claim_node_attempt(
            job_id, "check", lease_owner="receipt-worker", cpu_units=1
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            stage = session.query(StageRecord).filter_by(
                id=attempt.stage_id
            ).one()
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            lease_hash = reservation.lease_token_hash
            worker_id = reservation.lease_owner
            # The worker lease is expired, but no receipt has proved that the
            # process stopped. Keep the Attempt lease identity and quarantine
            # the reservation until the supervisor evidence is authenticated.
            expired_at = utcnow() - timedelta(seconds=1)
            attempt.lease_expires_at = expired_at
            attempt.heartbeat_at = expired_at
            reservation.lease_expires_at = expired_at
            # This receipt lifecycle test models a cgroup-backed reservation;
            # operation-contract classification is covered independently.
            reservation.termination_evidence_required = True
            reservation.state = "RECONCILE_REQUIRED"
            reservation.released_at = None

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding, PrivateFormat, PublicFormat, NoEncryption,
        )
        from video_streaming.execution.termination_receipts import sign_termination_receipt

        private_key = Ed25519PrivateKey.generate()
        private_seed = private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        payload = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "job_id": job_id,
            "workflow_id": workflow.id,
            "stage_id": stage.id,
            "lease_identity_sha256": lease_hash,
            "worker_id": worker_id,
            "scope_id": "attempt-" + attempt_id,
            "scope_device": 1,
            "scope_inode": 2,
            "boot_id": str(uuid4()),
            "monotonic_ns": 123456789,
            "observed_at": utcnow().isoformat(),
            "outcome": "CGROUP_KILL",
            "process_exit_codes": [-9],
        }
        envelope = sign_termination_receipt(
            payload, "worker-key", private_seed
        )
        scope_fenced = []
        fenced_hash = self.repository.fence_supervisor_scope_for_termination(
            attempt_id,
            "receipt-worker",
            lease_hash,
            lambda: scope_fenced.append(True),
        )
        self.assertEqual(fenced_hash, lease_hash)
        self.assertEqual(scope_fenced, [True])
        public_key = private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        first = self.repository.record_supervisor_termination_receipt(
            envelope, {"worker-key": public_key}
        )
        self.assertEqual(first["reservation_state"], "EXPIRED")
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertTrue(
                reservation.decision_json["supervisor_scope_cleanup_pending"]
            )
        with self.repository._session.begin() as session:
            stage_row = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage.id
                ).with_for_update()
            ).scalar_one()
            attempt_row = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id
                ).with_for_update()
            ).scalar_one()
            self.assertTrue(
                self.repository._recover_expired_attempt_in_session(
                    session, stage_row, attempt_row, utcnow()
                )
            )
        # Replay after recovery has cleared the Attempt lease identity.
        replay = self.repository.record_supervisor_termination_receipt(
            envelope, {"worker-key": public_key}
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["reservation_state"], "EXPIRED")
        self.assertTrue(
            self.repository.mark_supervisor_scope_cleanup_complete(attempt_id)
        )
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(attempt.state, AttemptState.RETRYABLE.value)
            self.assertIsNone(attempt.lease_token_hash)
            self.assertEqual(reservation.state, "EXPIRED")

    def test_identical_receipt_replays_after_recovery_without_capacity_reservation(self):
        tenant = "capacity-free-receipt-" + str(uuid4())
        job_id = self._create_tenant_job(
            tenant, operation="video.hls.package"
        )
        with mock.patch(
            "video_streaming.settings.ATTEMPT_CGROUP_V2_ENABLED", True
        ):
            attempt_id, _number, _token, _expiry = self.repository.claim_node_attempt(
                job_id, "check", lease_owner="receipt-worker", cpu_units=1
            )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            stage = session.query(StageRecord).filter_by(
                id=attempt.stage_id
            ).one()
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            self.assertIsNone(
                session.query(CapacityReservationRecord).filter_by(
                    attempt_id=attempt_id
                ).one_or_none()
            )
            lease_hash = attempt.lease_token_hash

        receipt_context = {
            "job_id": job_id,
            "workflow_id": workflow.id,
            "stage_id": stage.id,
            "lease_identity_sha256": lease_hash,
            "worker_id": "receipt-worker",
        }
        scope_identity = {
            "scope_id": "attempt-" + attempt_id,
            "scope_device": 1,
            "scope_inode": 2,
            "boot_id": "boot-test-registered-scope",
        }
        with mock.patch(
                "video_streaming.settings.ATTEMPT_CGROUP_V2_ENABLED", True
        ):
            self.assertTrue(self.repository.register_attempt_scope(
                attempt_id, receipt_context, scope_identity
            ))
        expired_at = utcnow() - timedelta(seconds=1)
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = expired_at
            attempt.heartbeat_at = expired_at
        # A registered scope must not recover until receipt persistence and
        # exact-directory cleanup are complete. MISSING is a separate,
        # locally-confirmed path covered by the repository recovery tests.
        with self.repository._session() as session:
            scope = session.query(AttemptScopeOwnershipRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(scope.state, "REGISTERED")

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding, PrivateFormat, PublicFormat, NoEncryption,
        )
        from video_streaming.execution.termination_receipts import sign_termination_receipt

        private_key = Ed25519PrivateKey.generate()
        private_seed = private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        payload = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "job_id": job_id,
            "workflow_id": workflow.id,
            "stage_id": stage.id,
            "lease_identity_sha256": lease_hash,
            "worker_id": "receipt-worker",
            "scope_id": "attempt-" + attempt_id,
            "scope_device": scope_identity["scope_device"],
            "scope_inode": scope_identity["scope_inode"],
            "boot_id": scope_identity["boot_id"],
            "monotonic_ns": 123456789,
            "observed_at": utcnow().isoformat(),
            "outcome": "CGROUP_KILL",
            "process_exit_codes": [-9],
        }
        envelope = sign_termination_receipt(
            payload, "worker-key", private_seed
        )
        public_key = private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        with self.repository._session.begin() as session:
            stage_row = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage.id
                ).with_for_update()
            ).scalar_one()
            attempt_row = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id
                ).with_for_update()
            ).scalar_one()
            self.assertFalse(
                self.repository._recover_expired_attempt_in_session(
                    session, stage_row, attempt_row, utcnow()
                )
            )
        first = self.repository.record_supervisor_termination_receipt(
            envelope, {"worker-key": public_key}
        )
        self.assertIsNone(first["reservation_state"])
        self.assertFalse(first["replayed"])
        self.assertTrue(
            self.repository.mark_supervisor_scope_cleanup_complete(
                attempt_id, now=utcnow()
            )
        )
        with self.repository._session.begin() as session:
            stage_row = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage.id
                ).with_for_update()
            ).scalar_one()
            attempt_row = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id
                ).with_for_update()
            ).scalar_one()
            self.assertTrue(
                self.repository._recover_expired_attempt_in_session(
                    session, stage_row, attempt_row, utcnow()
                )
            )
        replay = self.repository.record_supervisor_termination_receipt(
            envelope, {"worker-key": public_key}
        )
        self.assertTrue(replay["replayed"])
        self.assertIsNone(replay["reservation_state"])
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            self.assertEqual(attempt.state, AttemptState.RETRYABLE.value)
            self.assertIsNone(attempt.lease_token_hash)
            self.assertIsNone(
                session.query(CapacityReservationRecord).filter_by(
                    attempt_id=attempt_id
                ).one_or_none()
            )


    def test_cancellation_racing_with_handler_completion_fences_success(self):
        # The default in-memory SQLite fixture is connection-local. Use a
        # temporary file-backed database so the executor and the cancelling
        # thread observe the same durable state through independent sessions.
        self.repository.close()
        database_directory = tempfile.TemporaryDirectory()
        self.addCleanup(database_directory.cleanup)
        self.engine = create_engine(
            "sqlite:///" + os.path.join(database_directory.name, "race.sqlite3"),
            connect_args={"check_same_thread": False},
            future=True,
        )

        @event.listens_for(self.engine, "connect")
        def enable_race_foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        self.repository = WorkflowRepository(
            None, engine=self.engine, create_schema=True
        )
        self.job_id = str(uuid4())
        self.plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": self.job_id,
            "nodes": [
                node("check", "video.input.check"),
                node("analyze", "video.input.analyze", ["check"]),
            ],
        }
        self.repository.create_job(
            job_id=self.job_id,
            idempotency_key="executor-race-" + self.job_id,
            request_hash="e" * 64,
            execution_plan=self.plan,
            execution_backend="durable_vod_v1",
        )

        entered = threading.Event()
        release = threading.Event()
        handler_completed = threading.Event()
        context_holder = {}

        def handler(_node, context):
            context_holder["context"] = context
            entered.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release the in-flight handler")
            handler_completed.set()
            return {"validation_report": dict(VALID)}

        executor = self.executor(handler)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(executor.execute, self.job_id, "check")
            try:
                self.assertTrue(
                    entered.wait(timeout=5),
                    "handler did not reach the in-flight cancellation boundary",
                )
                context_holder["context"].cancel(
                    reason="operator cancellation raced with handler completion"
                )
            finally:
                release.set()
            result = future.result(timeout=10)

        self.assertTrue(
            handler_completed.is_set(),
            "handler did not return successfully after cancellation",
        )
        self.assertEqual(result["status"], "cancelled")
        snapshot = self.repository.get_job_snapshot(self.job_id)
        self.assertEqual(snapshot["status"], "CANCELLED")
        self.assertEqual(snapshot["stages"][0]["status"], "CANCELLED")
        self.assertEqual(
            snapshot["stages"][0]["attempts"][-1]["status"], "CANCELLED"
        )

if __name__ == "__main__":
    unittest.main()
