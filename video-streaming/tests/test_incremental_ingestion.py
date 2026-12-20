import hashlib
import io
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker

from video_streaming.workflows.artifact_store import (
    ArtifactStoreError,
    S3ArtifactStore,
    ingestion_scoped_object_key,
    parse_artifact_uri,
)
from video_streaming.workflows.incremental_ingestion import (
    Base,
    IncompleteIngestion,
    IngestionBackpressure,
    IngestionCancelled,
    IngestionFinalizationBusy,
    IngestionConflict,
    IncrementalIngestionService,
    InputContract,
    IngestionSessionRecord,
    UploadAdmissionRequestRecord,
    UploadAdmissionTenantCursorRecord,
)
from video_streaming.workflows.repository import (
    ArtifactRecord, AttemptRecord, JobRecord, OutboxRecord, StageRecord,
    WorkflowRecord, WorkflowRepository, WorkflowScratchOwnershipRecord,
)
from video_streaming.workflows.domain import InvalidStateTransition
from video_streaming import settings
from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    read_process_identity,
)


class _Body(io.BytesIO):
    pass


class _S3:
    def __init__(self):
        self.objects = {}
        self.upload_paths = []

    def put_object(self, Bucket, Key, Body, **kwargs):
        identity = (Bucket, Key)
        if kwargs.get("IfNoneMatch") == "*" and identity in self.objects:
            error = RuntimeError("precondition failed")
            error.response = {
                "ResponseMetadata": {"HTTPStatusCode": 412},
                "Error": {"Code": "PreconditionFailed"},
            }
            raise error
        self.upload_paths.append(getattr(Body, "name", None))
        self.objects[identity] = {
            "body": Body.read(),
            "Metadata": kwargs.get("Metadata", {}),
            "ContentType": kwargs.get("ContentType"),
        }

    def get_object(self, Bucket, Key):
        item = self.objects[(Bucket, Key)]
        return {"Body": _Body(item["body"]), "Metadata": item["Metadata"]}

    def head_object(self, Bucket, Key):
        identity = (Bucket, Key)
        if identity not in self.objects:
            error = RuntimeError("object not found")
            error.response = {
                "ResponseMetadata": {"HTTPStatusCode": 404},
                "Error": {"Code": "NoSuchKey"},
            }
            raise error
        item = self.objects[identity]
        return {
            "ContentLength": len(item["body"]),
            "Metadata": item["Metadata"],
            "ContentType": item["ContentType"],
        }

    def delete_object(self, Bucket, Key):
        self.objects.pop((Bucket, Key), None)


class IncrementalIngestionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, future=True)
        self.job_id = str(uuid4())
        with self.sessions.begin() as session:
            session.add(JobRecord(
                id=self.job_id, idempotency_key="ingest-" + self.job_id,
                request_hash="a" * 64, reference_id="ingest-test",
            ))
        self.s3 = _S3()
        self.store = S3ArtifactStore(self.s3, "media-output")
        self.service = IncrementalIngestionService(
            artifact_store=self.store, engine=self.engine,
            max_chunk_size_bytes=8, max_concurrent_uploads=2,
        )

    def tearDown(self):
        self.service.close()
        self.engine.dispose()

    def create(self, data, chunk_size=4, max_pending=4):
        return self.service.create(
            self.job_id, "source.mp4", chunk_size,
            expected_size_bytes=len(data),
            expected_sha256=hashlib.sha256(data).hexdigest(),
            max_pending_chunks=max_pending,
        )["id"]

    def add(self, ingestion_id, index, payload, start=None, end=None, chunk_id=None):
        return self.service.accept_chunk(
            ingestion_id, chunk_id or str(uuid4()), index, index * 4,
            payload, hashlib.sha256(payload).hexdigest(), start, end,
        )




    def test_upload_admission_schema_has_independent_cursor_and_fenced_request(self):
        request = Base.metadata.tables["workflow_upload_admission_requests"]
        cursor = Base.metadata.tables["workflow_upload_admission_tenant_cursors"]
        self.assertIn("generation", request.c)
        self.assertIn("lease_token_sha256", request.c)
        self.assertIn("process_start_ticks", request.c)
        self.assertIn("pid_namespace_inode", request.c)
        self.assertIn("tenant_id", request.c)
        self.assertIn("tenant_key", request.c)
        self.assertIn("last_admitted_at", cursor.c)
        self.assertIn("tenant_key", cursor.c)
        self.assertIn(
            "uq_workflow_upload_admission_attempt",
            {constraint.name for constraint in request.constraints},
        )
        self.assertIn(
            "uq_workflow_upload_admission_idempotency",
            {constraint.name for constraint in request.constraints},
        )
        self.assertNotEqual(
            cursor.name,
            "workflow_tenant_dispatch_cursors",
        )
        index_names = {index.name for index in request.indexes}
        self.assertTrue({
            "ix_workflow_upload_admission_ready",
            "ix_workflow_upload_admission_tenant_head",
            "ix_workflow_upload_admission_expired_lease",
        }.issubset(index_names))

    def test_admission_connection_capacity_and_timeout_errors_are_backpressure(self):
        class FailedAdmissionEngine:
            def __init__(self, error):
                self.error = error

            def connect(self):
                raise self.error

            def dispose(self):
                pass

        cases = (
            OperationalError(
                "connect", {}, RuntimeError("remaining connection slots are reserved")
            ),
            OperationalError(
                "connect", {}, RuntimeError("connection timed out")
            ),
        )
        for error in cases:
            with self.subTest(error=str(error.orig)):
                with patch.object(self.engine.dialect, "name", "postgresql"):
                    self.service._admission_engine = FailedAdmissionEngine(error)
                    with self.assertRaises(IngestionBackpressure):
                        self.service._acquire_distributed_upload_slot("tenant-a")

    def test_admission_authentication_errors_are_not_hidden_as_backpressure(self):
        class FailedAdmissionEngine:
            def __init__(self, error):
                self.error = error

            def connect(self):
                raise self.error

            def dispose(self):
                pass

        error = OperationalError(
            "connect", {}, RuntimeError("password authentication failed")
        )
        with patch.object(self.engine.dialect, "name", "postgresql"):
            self.service._admission_engine = FailedAdmissionEngine(error)
            with self.assertRaises(OperationalError):
                self.service._acquire_distributed_upload_slot("tenant-a")

    def test_transient_object_store_outage_leaves_chunk_retryable(self):
        ingestion_id = self.create(b"abcdefgh")
        chunk_id = str(uuid4())
        original_put = self.s3.put_object

        def unavailable(*args, **kwargs):
            raise RuntimeError("simulated temporary object-store outage")

        self.s3.put_object = unavailable
        try:
            with self.assertRaisesRegex(RuntimeError, "temporary object-store outage"):
                self.service.accept_chunk(
                    ingestion_id,
                    chunk_id,
                    0,
                    0,
                    b"abcd",
                    hashlib.sha256(b"abcd").hexdigest(),
                )
        finally:
            self.s3.put_object = original_put

        snapshot = self.service.get(ingestion_id)
        self.assertEqual(snapshot["state"], "OPEN")
        self.assertEqual(snapshot["chunks"], [])
        self.assertEqual(self.s3.objects, {})

        accepted = self.service.accept_chunk(
            ingestion_id,
            chunk_id,
            0,
            0,
            b"abcd",
            hashlib.sha256(b"abcd").hexdigest(),
        )
        self.assertTrue(accepted["accepted"])
        self.assertFalse(accepted["replayed"])
        snapshot = self.service.get(ingestion_id)
        self.assertEqual([chunk["index"] for chunk in snapshot["chunks"]], [0])
        self.assertEqual(len(self.s3.objects), 1)


    def test_database_commit_failure_removes_uploaded_chunk_object(self):
        ingestion_id = self.create(b"abcdefgh")
        chunk_id = str(uuid4())
        original_enqueue = self.service._enqueue_eligible_stage_dispatches

        def fail_before_commit(session, row):
            raise RuntimeError("simulated database-side commit preparation failure")

        self.service._enqueue_eligible_stage_dispatches = fail_before_commit
        try:
            with self.assertRaisesRegex(RuntimeError, "database-side commit preparation failure"):
                self.service.accept_chunk(
                    ingestion_id,
                    chunk_id,
                    0,
                    0,
                    b"abcd",
                    hashlib.sha256(b"abcd").hexdigest(),
                )
        finally:
            self.service._enqueue_eligible_stage_dispatches = original_enqueue

        snapshot = self.service.get(ingestion_id)
        self.assertEqual(snapshot["state"], "OPEN")
        self.assertEqual(snapshot["chunks"], [])
        self.assertEqual(self.s3.objects, {})

        accepted = self.service.accept_chunk(
            ingestion_id,
            chunk_id,
            0,
            0,
            b"abcd",
            hashlib.sha256(b"abcd").hexdigest(),
        )
        self.assertTrue(accepted["accepted"])
        self.assertEqual([chunk["index"] for chunk in self.service.get(ingestion_id)["chunks"]], [0])
        self.assertEqual(len(self.s3.objects), 1)

    def test_interrupted_ingestion_resumes_and_publishes_only_verified_source(self):
        source = b"abcdefghij"
        ingestion_id = self.create(source)
        self.add(ingestion_id, 0, source[:4])
        self.add(ingestion_id, 1, source[4:8])

        # Simulate a process restart: the new service reads the same durable ledger.
        restarted = IncrementalIngestionService(
            artifact_store=self.store, engine=self.engine,
            max_chunk_size_bytes=8, max_concurrent_uploads=2,
        )
        restarted.accept_chunk(
            ingestion_id, str(uuid4()), 2, 8, source[8:],
            hashlib.sha256(source[8:]).hexdigest(),
        )
        result = restarted.finalize(ingestion_id)
        self.assertEqual(result["state"], "COMPLETE")
        self.assertEqual(result["final_size_bytes"], len(source))
        self.assertEqual(result["final_sha256"], hashlib.sha256(source).hexdigest())
        with self.sessions() as session:
            artifact = session.get(ArtifactRecord, result["final_artifact_id"])
            self.assertEqual(artifact.job_id, self.job_id)
            self.assertEqual(artifact.status, "AVAILABLE")
            self.assertEqual(artifact.checksum_sha256, result["final_sha256"])
        self.assertTrue(result["final_artifact_uri"].startswith("s3://media-output/"))
        with tempfile.TemporaryDirectory() as directory:
            destination = os.path.join(directory, "restored.mp4")
            self.store.download_file(result["final_artifact_uri"], destination)
            with open(destination, "rb") as stream:
                self.assertEqual(stream.read(), source)
        self.assertEqual(restarted.finalize(ingestion_id)["final_artifact_uri"], result["final_artifact_uri"])
        restarted.close()

    def test_finalize_persists_and_releases_host_identity(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker_id = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        original_put_file = self.store.put_file_for_ingestion
        observed = []
        current_identity = read_process_identity(os.getpid())

        def inspect_finalizer_identity(path, *args, **kwargs):
            with self.sessions() as session:
                row = session.get(IngestionSessionRecord, ingestion_id)
                observed.append((
                    row.finalization_worker_id,
                    row.finalization_boot_id,
                    row.finalization_process_pid,
                    row.finalization_process_start_ticks,
                    row.finalization_pid_namespace_inode,
                ))
            return original_put_file(path, *args, **kwargs)

        settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
        self.store.put_file_for_ingestion = inspect_finalizer_identity
        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ):
                result = self.service.finalize(ingestion_id)
        finally:
            self.store.put_file_for_ingestion = original_put_file
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker_id

        self.assertEqual(result["state"], "COMPLETE")
        self.assertEqual(
            observed,
            [(
                "test-host-worker",
                "test-boot-id",
                os.getpid(),
                current_identity["start_ticks"],
                current_identity["pid_namespace_inode"],
            )],
        )
        with self.sessions() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            self.assertIsNone(row.finalization_worker_id)
            self.assertIsNone(row.finalization_boot_id)
            self.assertIsNone(row.finalization_process_pid)
            self.assertIsNone(row.finalization_process_start_ticks)
            self.assertIsNone(row.finalization_pid_namespace_inode)

    def test_finalize_registers_ingestion_scratch_before_use_and_cleans_it(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        original_put = self.store.put_file_for_ingestion
        observed_record_ids = []

        with tempfile.TemporaryDirectory() as scratch_root:
            settings.WORKFLOW_INGESTION_SCRATCH_ROOT = scratch_root
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"

            def inspect_registered_scratch(path, *args, **kwargs):
                with self.sessions() as session:
                    owner = session.get(IngestionSessionRecord, ingestion_id)
                    records = session.query(WorkflowScratchOwnershipRecord).filter_by(
                        owner_kind="INGESTION",
                        owner_id=ingestion_id,
                        purpose="finalize",
                    ).all()
                    self.assertEqual(len(records), 1)
                    record = records[0]
                    child = os.path.dirname(path)
                    child_info = os.stat(child, follow_symlinks=False)
                    root_info = os.stat(scratch_root, follow_symlinks=False)
                    self.assertEqual(record.state, "ACTIVE")
                    self.assertEqual(record.root_path, os.path.normpath(scratch_root))
                    self.assertEqual(record.root_device, root_info.st_dev)
                    self.assertEqual(record.root_inode, root_info.st_ino)
                    self.assertEqual(record.child_device, child_info.st_dev)
                    self.assertEqual(record.child_inode, child_info.st_ino)
                    self.assertEqual(record.worker_id, "test-host-worker")
                    self.assertEqual(record.boot_id, "test-boot-id")
                    self.assertEqual(
                        record.lease_identity_sha256,
                        owner.finalization_token_sha256,
                    )
                    self.assertEqual(record.process_pid, owner.finalization_process_pid)
                    self.assertEqual(
                        record.process_start_ticks,
                        owner.finalization_process_start_ticks,
                    )
                    self.assertEqual(
                        record.pid_namespace_inode,
                        owner.finalization_pid_namespace_inode,
                    )
                    observed_record_ids.append(record.id)
                return original_put(path, *args, **kwargs)

            self.store.put_file_for_ingestion = inspect_registered_scratch
            try:
                with patch(
                    "video_streaming.workflows.incremental_ingestion.read_boot_id",
                    return_value="test-boot-id",
                ):
                    result = self.service.finalize(ingestion_id)
            finally:
                self.store.put_file_for_ingestion = original_put
                settings.WORKFLOW_INGESTION_SCRATCH_ROOT = original_root
                settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker

            self.assertEqual(result["state"], "COMPLETE")
            self.assertEqual(len(observed_record_ids), 1)
            with self.sessions() as session:
                record = session.get(
                    WorkflowScratchOwnershipRecord,
                    observed_record_ids[0],
                )
                self.assertEqual(record.state, "CLEANED")
                self.assertIsNotNone(record.cleanup_completed_at)
                self.assertIsNone(record.last_error_code)
            self.assertEqual(os.listdir(scratch_root), [])

    def test_ingestion_scratch_registration_is_idempotent_for_one_lease(self):
        ingestion_id = self.create(b"abcdefgh")
        token_hash = "c" * 64
        process_identity = read_process_identity(os.getpid())
        with tempfile.TemporaryDirectory() as scratch_root:
            root_info = os.stat(scratch_root, follow_symlinks=False)
            with self.sessions.begin() as session:
                owner = session.get(IngestionSessionRecord, ingestion_id)
                owner.state = "FINALIZING"
                owner.finalization_token_sha256 = token_hash
                owner.finalization_lease_expires_at = (
                    datetime.now(timezone.utc) + timedelta(minutes=5)
                )
                owner.finalization_worker_id = "test-host-worker"
                owner.finalization_boot_id = "test-boot-id"
                owner.finalization_process_pid = process_identity["pid"]
                owner.finalization_process_start_ticks = process_identity["start_ticks"]
                owner.finalization_pid_namespace_inode = process_identity["pid_namespace_inode"]

            args = {
                "ingestion_id": ingestion_id,
                "token_hash": token_hash,
                "purpose": "finalize",
                "root_path": os.path.normpath(scratch_root),
                "root_info": root_info,
                "child_name": "ingestion-{}-finalize-{}".format(
                    ingestion_id, "a" * 32
                ),
                "worker_id": "test-host-worker",
                "boot_id": "test-boot-id",
                "process_pid": process_identity["pid"],
                "process_start_ticks": process_identity["start_ticks"],
                "pid_namespace_inode": process_identity["pid_namespace_inode"],
            }
            first = self.service.register_scratch(**args)
            second = self.service.register_scratch(**args)
            self.assertEqual(first, second)
            with self.sessions() as session:
                records = session.query(WorkflowScratchOwnershipRecord).filter_by(
                    owner_kind="INGESTION",
                    owner_id=ingestion_id,
                    lease_identity_sha256=token_hash,
                ).all()
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0].state, "ALLOCATING")

    def test_finalize_removes_child_when_scratch_activation_fails(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID

        with tempfile.TemporaryDirectory() as scratch_root:
            settings.WORKFLOW_INGESTION_SCRATCH_ROOT = scratch_root
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
            try:
                with patch(
                    "video_streaming.workflows.incremental_ingestion.read_boot_id",
                    return_value="test-boot-id",
                ), patch.object(
                    self.service,
                    "activate_scratch",
                    side_effect=RuntimeError("activation lease lost"),
                ):
                    with self.assertRaisesRegex(RuntimeError, "activation lease lost"):
                        self.service.finalize(ingestion_id)
            finally:
                settings.WORKFLOW_INGESTION_SCRATCH_ROOT = original_root
                settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker

            with self.sessions() as session:
                record = session.query(WorkflowScratchOwnershipRecord).filter_by(
                    owner_kind="INGESTION",
                    owner_id=ingestion_id,
                    purpose="finalize",
                ).one()
                self.assertEqual(record.state, "MISSING")
                self.assertEqual(
                    record.last_error_code,
                    "activation_failed_child_removed",
                )
                self.assertIsNone(record.child_device)
                self.assertIsNone(record.child_inode)
            self.assertEqual(os.listdir(scratch_root), [])

    def test_finalize_records_cleanup_pending_when_child_removal_fails(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID

        with tempfile.TemporaryDirectory() as scratch_root:
            settings.WORKFLOW_INGESTION_SCRATCH_ROOT = scratch_root
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
            try:
                with patch(
                    "video_streaming.workflows.incremental_ingestion.read_boot_id",
                    return_value="test-boot-id",
                ), patch(
                    "video_streaming.execution.ingestion_scratch.remove_private_scratch_directory",
                    side_effect=PermissionError("scratch cleanup denied"),
                ):
                    with self.assertRaisesRegex(PermissionError, "scratch cleanup denied"):
                        self.service.finalize(ingestion_id)
            finally:
                settings.WORKFLOW_INGESTION_SCRATCH_ROOT = original_root
                settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker

            with self.sessions() as session:
                record = session.query(WorkflowScratchOwnershipRecord).filter_by(
                    owner_kind="INGESTION",
                    owner_id=ingestion_id,
                    purpose="finalize",
                ).one()
                self.assertEqual(record.state, "CLEANUP_PENDING")
                self.assertEqual(record.last_error_code, "directory_cleanup_failed")
                self.assertIsNotNone(record.child_device)
                self.assertIsNotNone(record.child_inode)
                self.assertIsNotNone(record.next_retry_at)

    def test_finalize_reclaims_expired_lease_after_worker_restart(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
        current_identity = read_process_identity(os.getpid())
        prior_pid = 424242

        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "a" * 64
            row.finalization_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            row.finalization_worker_id = "test-host-worker"
            row.finalization_boot_id = "test-boot-id"
            row.finalization_process_pid = prior_pid
            row.finalization_process_start_ticks = 123456
            row.finalization_pid_namespace_inode = current_identity["pid_namespace_inode"]
            row.finalization_attempts = 1

        def process_identity_for(pid):
            if pid == os.getpid():
                return current_identity
            if pid == prior_pid:
                return None
            return None

        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ), patch(
                "video_streaming.workflows.incremental_ingestion.read_process_identity",
                side_effect=process_identity_for,
            ):
                result = self.service.finalize(ingestion_id)
        finally:
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker

        self.assertEqual(result["state"], "COMPLETE")
        with self.sessions() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            self.assertEqual(row.finalization_attempts, 2)
            self.assertIsNone(row.finalization_token_sha256)
            self.assertIsNone(row.finalization_lease_expires_at)
            self.assertIsNone(row.finalization_process_pid)

    def test_finalize_reconciles_source_published_before_worker_loss(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        original_put = self.store.put_file_for_ingestion
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
        current_identity = read_process_identity(os.getpid())
        prior_pid = 424246
        source_key = ingestion_scoped_object_key("source/source.mp4", ingestion_id)

        def publish_then_crash(path, *args, **kwargs):
            original_put(path, *args, **kwargs)
            raise RuntimeError("simulated worker loss after source publication")

        self.store.put_file_for_ingestion = publish_then_crash
        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ):
                with self.assertRaisesRegex(RuntimeError, "worker loss"):
                    self.service.finalize(ingestion_id)
        finally:
            self.store.put_file_for_ingestion = original_put

        self.assertIn(("media-output", source_key), self.s3.objects)
        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            self.assertEqual(row.state, "FINALIZING")
            self.assertEqual(
                session.query(ArtifactRecord).filter_by(job_id=self.job_id).count(),
                0,
            )
            row.finalization_lease_expires_at = (
                datetime.now(timezone.utc) - timedelta(seconds=1)
            )
            row.finalization_process_pid = prior_pid
            row.finalization_process_start_ticks = 123456
            row.finalization_pid_namespace_inode = current_identity["pid_namespace_inode"]

        def process_identity_for(pid):
            if pid == os.getpid():
                return current_identity
            if pid == prior_pid:
                return None
            return None

        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ), patch(
                "video_streaming.workflows.incremental_ingestion.read_process_identity",
                side_effect=process_identity_for,
            ):
                result = self.service.finalize(ingestion_id)
        finally:
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker

        self.assertEqual(result["state"], "COMPLETE")
        self.assertEqual(self.s3.objects[("media-output", source_key)]["body"], b"abcdefgh")
        with self.sessions() as session:
            self.assertEqual(
                session.query(ArtifactRecord).filter_by(job_id=self.job_id).count(),
                1,
            )

    def test_finalize_reconciles_source_after_readback_before_artifact_commit(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.WORKFLOW_HOST_WORKER_ID
        original_cgroup_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        original_download = self.store.download_file
        settings.WORKFLOW_HOST_WORKER_ID = "test-host-worker"
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = ""
        current_identity = read_process_identity(os.getpid())
        prior_pid = 424248
        source_key = ingestion_scoped_object_key("source/source.mp4", ingestion_id)

        def readback_then_crash(uri, destination_path, expected_sha256=None, on_chunk=None):
            result = original_download(
                uri,
                destination_path,
                expected_sha256=expected_sha256,
                on_chunk=on_chunk,
            )
            if parse_artifact_uri(uri)[1] == source_key:
                raise RuntimeError("simulated worker loss after source readback")
            return result

        try:
            self.store.download_file = readback_then_crash
            try:
                with patch(
                    "video_streaming.workflows.incremental_ingestion.read_boot_id",
                    return_value="test-boot-id",
                ):
                    with self.assertRaisesRegex(RuntimeError, "after source readback"):
                        self.service.finalize(ingestion_id)
            finally:
                self.store.download_file = original_download

            self.assertIn(("media-output", source_key), self.s3.objects)
            with self.sessions.begin() as session:
                row = session.get(IngestionSessionRecord, ingestion_id)
                self.assertEqual(row.state, "FINALIZING")
                self.assertEqual(
                    session.query(ArtifactRecord).filter_by(job_id=self.job_id).count(),
                    0,
                )
                row.finalization_lease_expires_at = (
                    datetime.now(timezone.utc) - timedelta(seconds=1)
                )
                row.finalization_process_pid = prior_pid
                row.finalization_process_start_ticks = 123458
                row.finalization_pid_namespace_inode = current_identity["pid_namespace_inode"]

            def process_identity_for(pid):
                if pid == os.getpid():
                    return current_identity
                if pid == prior_pid:
                    return None
                return None

            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ), patch(
                "video_streaming.workflows.incremental_ingestion.read_process_identity",
                side_effect=process_identity_for,
            ):
                result = self.service.finalize(ingestion_id)

            self.assertEqual(result["state"], "COMPLETE")
            self.assertEqual(
                self.s3.objects[("media-output", source_key)]["body"],
                b"abcdefgh",
            )
            with self.sessions() as session:
                self.assertEqual(
                    session.query(ArtifactRecord).filter_by(job_id=self.job_id).count(),
                    1,
                )
        finally:
            self.store.download_file = original_download
            settings.WORKFLOW_HOST_WORKER_ID = original_worker
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_cgroup_worker

    def test_finalize_rejects_conflicting_existing_immutable_source_object(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        source_key = ingestion_scoped_object_key("source/source.mp4", ingestion_id)
        conflicting = b"conflicting"
        self.s3.objects[("media-output", source_key)] = {
            "body": conflicting,
            "Metadata": {
                "sha256": hashlib.sha256(conflicting).hexdigest(),
                "ingestion_id": ingestion_id,
            },
            "ContentType": "application/octet-stream",
        }

        with self.assertRaisesRegex(
            ArtifactStoreError,
            "immutable ingestion artifact key already contains different content",
        ):
            self.service.finalize(ingestion_id)

        snapshot = self.service.get(ingestion_id)
        self.assertEqual(snapshot["state"], "FINALIZING")
        self.assertIsNone(snapshot["final_artifact_id"])
        self.assertIsNone(snapshot["final_artifact_uri"])
        with self.sessions() as session:
            self.assertEqual(
                session.query(ArtifactRecord).filter_by(job_id=self.job_id).count(),
                0,
            )

    def test_finalize_refuses_expired_lease_while_prior_process_is_live(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
        current_identity = read_process_identity(os.getpid())
        prior_pid = 424243
        prior_identity = {
            "pid": prior_pid,
            "state": "S",
            "start_ticks": 654321,
            "pid_namespace_inode": current_identity["pid_namespace_inode"],
            "current_pid_namespace_inode": current_identity["pid_namespace_inode"],
        }
        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "b" * 64
            row.finalization_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            row.finalization_worker_id = "test-host-worker"
            row.finalization_boot_id = "test-boot-id"
            row.finalization_process_pid = prior_pid
            row.finalization_process_start_ticks = prior_identity["start_ticks"]
            row.finalization_pid_namespace_inode = prior_identity["pid_namespace_inode"]
            row.finalization_attempts = 1

        def process_identity_for(pid):
            if pid == os.getpid():
                return current_identity
            if pid == prior_pid:
                return prior_identity
            return None

        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ), patch(
                "video_streaming.workflows.incremental_ingestion.read_process_identity",
                side_effect=process_identity_for,
            ):
                with self.assertRaises(IngestionFinalizationBusy):
                    self.service.finalize(ingestion_id)
        finally:
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker
        self.assertEqual(self.service.get(ingestion_id)["state"], "FINALIZING")

    def test_finalize_rejects_a_live_lease_owned_by_another_worker(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "b" * 64
            row.finalization_lease_expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
            row.finalization_attempts = 1

        with self.assertRaises(IngestionFinalizationBusy):
            self.service.finalize(ingestion_id)
        self.assertEqual(self.service.get(ingestion_id)["state"], "FINALIZING")

    def test_finalize_reclaims_expired_lease_after_pid_reuse(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
        current_identity = read_process_identity(os.getpid())
        prior_pid = 424244
        prior_identity = {
            "pid": prior_pid,
            "state": "S",
            "start_ticks": 123457,
            "pid_namespace_inode": current_identity["pid_namespace_inode"],
            "current_pid_namespace_inode": current_identity["pid_namespace_inode"],
        }
        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "d" * 64
            row.finalization_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            row.finalization_worker_id = "test-host-worker"
            row.finalization_boot_id = "test-boot-id"
            row.finalization_process_pid = prior_pid
            row.finalization_process_start_ticks = 123456
            row.finalization_pid_namespace_inode = current_identity["pid_namespace_inode"]
            row.finalization_attempts = 1

        def process_identity_for(pid):
            if pid == os.getpid():
                return current_identity
            if pid == prior_pid:
                return prior_identity
            return None

        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ), patch(
                "video_streaming.workflows.incremental_ingestion.read_process_identity",
                side_effect=process_identity_for,
            ):
                result = self.service.finalize(ingestion_id)
        finally:
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker
        self.assertEqual(result["state"], "COMPLETE")

    def test_finalize_fails_closed_for_expired_lease_owned_by_foreign_worker(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = "current-host-worker"
        current_identity = read_process_identity(os.getpid())
        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "9" * 64
            row.finalization_lease_expires_at = (
                datetime.now(timezone.utc) - timedelta(seconds=1)
            )
            row.finalization_worker_id = "foreign-host-worker"
            row.finalization_boot_id = "test-boot-id"
            row.finalization_process_pid = 424249
            row.finalization_process_start_ticks = 123459
            row.finalization_pid_namespace_inode = current_identity["pid_namespace_inode"]
            row.finalization_attempts = 1

        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ):
                with self.assertRaises(IngestionFinalizationBusy):
                    self.service.finalize(ingestion_id)
        finally:
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker
        self.assertEqual(self.service.get(ingestion_id)["state"], "FINALIZING")

    def test_finalize_fails_closed_when_prior_process_identity_is_unreadable(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
        current_identity = read_process_identity(os.getpid())
        prior_pid = 424250
        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "8" * 64
            row.finalization_lease_expires_at = (
                datetime.now(timezone.utc) - timedelta(seconds=1)
            )
            row.finalization_worker_id = "test-host-worker"
            row.finalization_boot_id = "test-boot-id"
            row.finalization_process_pid = prior_pid
            row.finalization_process_start_ticks = 123460
            row.finalization_pid_namespace_inode = current_identity["pid_namespace_inode"]
            row.finalization_attempts = 1

        def process_identity_for(pid):
            if pid == os.getpid():
                return current_identity
            if pid == prior_pid:
                raise ScratchPathIdentityError(
                    "process_identity_unavailable",
                    "the host cannot inspect the recorded process",
                )
            return None

        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ), patch(
                "video_streaming.workflows.incremental_ingestion.read_process_identity",
                side_effect=process_identity_for,
            ):
                with self.assertRaises(IngestionFinalizationBusy):
                    self.service.finalize(ingestion_id)
        finally:
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker
        self.assertEqual(self.service.get(ingestion_id)["state"], "FINALIZING")

    def test_finalize_fails_closed_when_expired_lease_has_no_process_identity(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "e" * 64
            row.finalization_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            row.finalization_worker_id = "test-host-worker"
            row.finalization_boot_id = "test-boot-id"
            row.finalization_attempts = 1
        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ):
                with self.assertRaises(IngestionFinalizationBusy):
                    self.service.finalize(ingestion_id)
        finally:
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker

    def test_finalize_reclaims_expired_lease_after_host_reboot(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = "test-host-worker"
        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "f" * 64
            row.finalization_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            row.finalization_worker_id = "test-host-worker"
            row.finalization_boot_id = "previous-boot-id"
            row.finalization_attempts = 1
        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="current-boot-id",
            ):
                result = self.service.finalize(ingestion_id)
        finally:
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_worker
        self.assertEqual(result["state"], "COMPLETE")

    def test_chunk_upload_staging_uses_ingestion_scratch_not_attempt_scratch(self):
        ingestion_id = self.create(b"abcdefgh")
        original_ingestion_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT
        original_attempt_root = settings.WORKFLOW_ATTEMPT_SCRATCH_ROOT
        with tempfile.TemporaryDirectory() as scratch_root, tempfile.TemporaryDirectory() as attempt_root:
            settings.WORKFLOW_INGESTION_SCRATCH_ROOT = scratch_root
            settings.WORKFLOW_ATTEMPT_SCRATCH_ROOT = attempt_root
            try:
                self.add(ingestion_id, 0, b"abcd")
            finally:
                settings.WORKFLOW_INGESTION_SCRATCH_ROOT = original_ingestion_root
                settings.WORKFLOW_ATTEMPT_SCRATCH_ROOT = original_attempt_root

            self.assertEqual(len(self.s3.upload_paths), 1)
            upload_path = self.s3.upload_paths[0]
            self.assertEqual(
                os.path.commonpath((scratch_root, os.path.realpath(upload_path))),
                os.path.realpath(scratch_root),
            )
            self.assertFalse(os.path.exists(upload_path))
            self.assertEqual(os.listdir(scratch_root), [])
            self.assertEqual(os.listdir(attempt_root), [])
            chunk_uri = self.service.progressive_view(ingestion_id)["chunks"][0]["artifact_uri"]
            self.assertEqual(
                parse_artifact_uri(chunk_uri)[1],
                "ingestions/{}/chunks/00000000".format(ingestion_id),
            )

    def test_finalize_uses_configured_session_scratch_root_and_cleans_it(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT
        with tempfile.TemporaryDirectory() as scratch_root:
            observed_paths = []
            original_put_file = self.store.put_file_for_ingestion

            def inspect_put_file(path, *args, **kwargs):
                observed_paths.append(os.path.realpath(path))
                self.assertEqual(
                    os.path.commonpath((scratch_root, observed_paths[-1])),
                    os.path.realpath(scratch_root),
                )
                return original_put_file(path, *args, **kwargs)

            settings.WORKFLOW_INGESTION_SCRATCH_ROOT = scratch_root
            self.store.put_file_for_ingestion = inspect_put_file
            try:
                result = self.service.finalize(ingestion_id)
            finally:
                self.store.put_file_for_ingestion = original_put_file
                settings.WORKFLOW_INGESTION_SCRATCH_ROOT = original_root

            self.assertEqual(result["state"], "COMPLETE")
            self.assertEqual(
                parse_artifact_uri(result["final_artifact_uri"])[1],
                "ingestions/{}/source/source.mp4".format(ingestion_id),
            )
            self.assertEqual(len(observed_paths), 1)
            self.assertFalse(os.listdir(scratch_root))

    def test_finalize_rejects_untrusted_session_scratch_root_before_state_change(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT
        with tempfile.TemporaryDirectory() as parent:
            scratch_root = os.path.join(parent, "world-writable")
            os.mkdir(scratch_root)
            os.chmod(scratch_root, 0o777)
            settings.WORKFLOW_INGESTION_SCRATCH_ROOT = scratch_root
            try:
                with self.assertRaises(ValueError):
                    self.service.finalize(ingestion_id)
            finally:
                settings.WORKFLOW_INGESTION_SCRATCH_ROOT = original_root
        self.assertEqual(self.service.get(ingestion_id)["state"], "OPEN")

    def test_finalize_rejects_symlink_session_scratch_root_before_state_change(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT
        with tempfile.TemporaryDirectory() as parent:
            actual = os.path.join(parent, "actual")
            alias = os.path.join(parent, "alias")
            os.mkdir(actual, 0o700)
            os.symlink(actual, alias)
            settings.WORKFLOW_INGESTION_SCRATCH_ROOT = alias
            try:
                with self.assertRaisesRegex(ValueError, "symlink component"):
                    self.service.finalize(ingestion_id)
            finally:
                settings.WORKFLOW_INGESTION_SCRATCH_ROOT = original_root
        self.assertEqual(self.service.get(ingestion_id)["state"], "OPEN")

    def test_finalize_requires_configured_session_scratch_root_to_exist(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT
        with tempfile.TemporaryDirectory() as parent:
            settings.WORKFLOW_INGESTION_SCRATCH_ROOT = os.path.join(parent, "missing")
            try:
                with self.assertRaises(ValueError):
                    self.service.finalize(ingestion_id)
            finally:
                settings.WORKFLOW_INGESTION_SCRATCH_ROOT = original_root
        self.assertEqual(self.service.get(ingestion_id)["state"], "OPEN")

    def test_finalize_cleans_session_scratch_when_artifact_publication_fails(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT
        original_put_file = self.store.put_file_for_ingestion
        with tempfile.TemporaryDirectory() as scratch_root:
            settings.WORKFLOW_INGESTION_SCRATCH_ROOT = scratch_root

            def fail_put_file(path, *args, **kwargs):
                raise RuntimeError("simulated publication failure")

            self.store.put_file_for_ingestion = fail_put_file
            try:
                with self.assertRaisesRegex(RuntimeError, "simulated publication failure"):
                    self.service.finalize(ingestion_id)
            finally:
                self.store.put_file_for_ingestion = original_put_file
                settings.WORKFLOW_INGESTION_SCRATCH_ROOT = original_root
            self.assertFalse(os.listdir(scratch_root))

    def test_duplicate_chunk_replay_is_idempotent_but_conflict_is_rejected(self):
        ingestion_id = self.create(b"abcdefgh")
        chunk_id = str(uuid4())
        payload = b"abcd"
        first = self.service.accept_chunk(
            ingestion_id, chunk_id, 0, 0, payload, hashlib.sha256(payload).hexdigest()
        )
        replay = self.service.accept_chunk(
            ingestion_id, chunk_id, 0, 0, payload, hashlib.sha256(payload).hexdigest()
        )
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(self.service.get(ingestion_id)["revision"], 1)
        with self.assertRaises(IngestionConflict):
            self.service.accept_chunk(
                ingestion_id, chunk_id, 0, 0, b"wxyz",
                hashlib.sha256(b"wxyz").hexdigest(),
            )

    def test_replay_with_different_media_range_is_a_conflict(self):
        ingestion_id = self.create(b"abcdefgh")
        chunk_id = str(uuid4())
        payload = b"abcd"
        checksum = hashlib.sha256(payload).hexdigest()
        self.service.accept_chunk(
            ingestion_id, chunk_id, 0, 0, payload, checksum, 0, 1
        )
        with self.assertRaises(IngestionConflict):
            self.service.accept_chunk(
                ingestion_id, chunk_id, 0, 0, payload, checksum, 0, 2
            )

    def test_chunk_identity_cannot_be_reused_at_another_index(self):
        ingestion_id = self.create(b"abcdefgh")
        chunk_id = str(uuid4())
        payload = b"abcd"
        self.service.accept_chunk(
            ingestion_id, chunk_id, 0, 0, payload,
            hashlib.sha256(payload).hexdigest(),
        )
        with self.assertRaises(IngestionConflict):
            self.service.accept_chunk(
                ingestion_id, chunk_id, 1, 4, payload,
                hashlib.sha256(payload).hexdigest(),
            )

    def test_checksum_failure_never_commits_a_chunk(self):
        ingestion_id = self.create(b"abcdefgh")
        with self.assertRaises(IngestionConflict):
            self.service.accept_chunk(ingestion_id, str(uuid4()), 0, 0, b"abcd", "0" * 64)
        self.assertEqual(self.service.get(ingestion_id)["chunks"], [])

    def test_out_of_order_chunks_are_provisional_until_contiguous_prefix_exists(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 1, b"efgh", 1, 2)
        self.assertEqual(self.service.progressive_view(ingestion_id)["status"], "UNAVAILABLE")
        self.add(ingestion_id, 0, b"abcd", 0, 1)
        view = self.service.progressive_view(ingestion_id)
        self.assertEqual(view["status"], "PROVISIONAL")
        self.assertEqual(view["contiguous_bytes"], 8)
        self.assertEqual(view["duration_seconds"], 2)
        self.assertEqual(view["revision"], 2)
        self.assertIsNone(view["final_artifact_uri"])

    def test_duration_contract_counts_contiguous_coverage_from_media_time_zero(self):
        offset_ingestion = self.create(b"abcdefgh")
        self.add(offset_ingestion, 0, b"abcd", 10, 12)
        offset_view = self.service.progressive_view(offset_ingestion)
        self.assertIsNone(offset_view["duration_seconds"])
        self.assertFalse(self.service.input_contract_satisfied(
            offset_ingestion,
            InputContract(min_bytes=4, min_duration_seconds=2),
        ))

        gap_ingestion = self.create(b"abcdefgh")
        self.add(gap_ingestion, 0, b"abcd", 0, 1)
        self.add(gap_ingestion, 1, b"efgh", 2, 3)
        gap_view = self.service.progressive_view(gap_ingestion)
        self.assertEqual(gap_view["duration_seconds"], 1)
        self.assertFalse(self.service.input_contract_satisfied(
            gap_ingestion,
            InputContract(min_bytes=8, min_duration_seconds=2),
        ))

    def test_byte_prefix_is_independent_of_discontinuous_media_time(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd", 0, 1)
        self.add(ingestion_id, 1, b"efgh", 2, 3)

        view = self.service.progressive_view(ingestion_id)
        self.assertEqual(view["contiguous_bytes"], 8)
        self.assertEqual(view["duration_seconds"], 1)
        self.assertTrue(self.service.input_contract_satisfied(
            ingestion_id,
            InputContract(min_bytes=8, min_duration_seconds=0),
        ))
        self.assertFalse(self.service.input_contract_satisfied(
            ingestion_id,
            InputContract(min_bytes=8, min_duration_seconds=2),
        ))

    def test_downstream_contract_requires_declared_verified_prefix_or_final_source(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd", 0, 1)
        self.assertTrue(self.service.input_contract_satisfied(
            ingestion_id, InputContract(min_bytes=4, min_duration_seconds=1)
        ))
        self.assertFalse(self.service.input_contract_satisfied(
            ingestion_id, InputContract(min_bytes=4, require_complete_source=True)
        ))
        self.assertFalse(self.service.input_contract_satisfied(
            ingestion_id, InputContract(min_bytes=5)
        ))

    def test_provisional_contract_gates_plan_dispatch_and_attempt_claim(self):
        ingestion_id = str(uuid4())
        job_id = str(uuid4())
        repository = WorkflowRepository(None, engine=self.engine)
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "check",
                "operation": "video.input.check",
                "stage_key": "check",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 30,
                },
                "resource_profile": "control",
                "input_contract": {
                    "version": 1,
                    "ingestion_id": ingestion_id,
                    "mode": "PROVISIONAL_PREFIX",
                    "min_bytes": 4,
                    "min_duration_seconds": 1,
                },
            }],
        }
        repository.create_job(
            job_id=job_id,
            idempotency_key="provisional-contract-" + job_id,
            request_hash="c" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        self.service.create(
            job_id, "source.mp4", 4,
            expected_size_bytes=8,
            ingestion_id=ingestion_id,
        )
        with self.sessions() as session:
            self.assertEqual(session.query(OutboxRecord).count(), 0)
        with self.assertRaisesRegex(
                InvalidStateTransition, "provisional input byte threshold"):
            repository.claim_node_attempt(job_id, "check", "ingest-worker")

        self.add(ingestion_id, 0, b"abcd", 0, 1)
        with self.sessions() as session:
            outbox = session.query(OutboxRecord).one()
            self.assertEqual(outbox.payload_json["source_ingestion_id"], ingestion_id)
            self.assertEqual(outbox.payload_json["source_revision"], 1)
            self.assertEqual(outbox.payload_json["eligible_stage_key"], "check")
        attempt_id, _number, _token, _expiry = repository.claim_node_attempt(
            job_id, "check", "ingest-worker"
        )
        self.assertIsNotNone(attempt_id)

        # Once the Stage owns an Attempt, later qualifying revisions must not
        # create another outbox delivery for a Stage that is already running.
        self.add(ingestion_id, 1, b"efgh", 1, 2)
        with self.sessions() as session:
            self.assertEqual(
                session.query(OutboxRecord).filter_by(job_id=job_id).count(),
                1,
            )

    def test_attempt_claim_rejects_duration_that_starts_after_media_time_zero(self):
        ingestion_id = str(uuid4())
        job_id = str(uuid4())
        repository = WorkflowRepository(None, engine=self.engine)
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "check",
                "operation": "video.input.check",
                "stage_key": "check",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 30,
                },
                "resource_profile": "control",
                "input_contract": {
                    "version": 1,
                    "ingestion_id": ingestion_id,
                    "mode": "PROVISIONAL_PREFIX",
                    "min_bytes": 4,
                    "min_duration_seconds": 2,
                },
            }],
        }
        repository.create_job(
            job_id=job_id,
            idempotency_key="nonzero-media-origin-" + job_id,
            request_hash="b" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        self.service.create(
            job_id, "offset-source.mp4", 4,
            expected_size_bytes=4,
            ingestion_id=ingestion_id,
        )
        self.add(ingestion_id, 0, b"abcd", 10, 11)

        # The generic ingestion view rejects this prefix, and the repository
        # must independently enforce the same rule at scheduler/Attempt claim.
        self.assertIsNone(
            self.service.progressive_view(ingestion_id)["duration_seconds"]
        )
        with self.sessions() as session:
            self.assertEqual(session.query(OutboxRecord).count(), 0)
        with self.assertRaisesRegex(
                InvalidStateTransition,
                "provisional input duration threshold",
        ):
            repository.claim_node_attempt(job_id, "check", "ingest-worker")

    def test_mixed_root_plan_dispatches_only_ungated_root_initially(self):
        ingestion_id = str(uuid4())
        job_id = str(uuid4())
        repository = WorkflowRepository(None, engine=self.engine)
        retry = {
            "max_attempts": 3,
            "backoff": "exponential",
            "initial_delay_seconds": 1,
            "max_delay_seconds": 30,
        }
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [
                {
                    "node_id": "gated",
                    "operation": "video.input.check",
                    "stage_key": "gated",
                    "depends_on": [],
                    "parameters": {},
                    "retry_policy": retry,
                    "resource_profile": "control",
                    "input_contract": {
                        "version": 1,
                        "ingestion_id": ingestion_id,
                        "mode": "PROVISIONAL_PREFIX",
                        "min_bytes": 4,
                        "min_duration_seconds": 0,
                    },
                },
                {
                    "node_id": "ungated",
                    "operation": "video.input.check",
                    "stage_key": "ungated",
                    "depends_on": [],
                    "parameters": {},
                    "retry_policy": retry,
                    "resource_profile": "control",
                },
            ],
        }
        repository.create_job(
            job_id=job_id,
            idempotency_key="mixed-roots-" + job_id,
            request_hash="e" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        with self.sessions() as session:
            workflow = session.query(WorkflowRecord).filter_by(job_id=job_id).one()
            self.assertTrue(workflow.dispatch_enabled)
            self.assertEqual(
                session.query(OutboxRecord).filter_by(job_id=job_id).count(), 1
            )
        self.assertEqual(
            repository.get_ready_node_ids(job_id),
            ["ungated"],
        )

    def test_disabled_auto_dispatch_stays_disabled_after_prefix_threshold(self):
        ingestion_id = str(uuid4())
        job_id = str(uuid4())
        repository = WorkflowRepository(None, engine=self.engine)
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "gated",
                "operation": "video.input.check",
                "stage_key": "gated",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 30,
                },
                "resource_profile": "control",
                "input_contract": {
                    "version": 1,
                    "ingestion_id": ingestion_id,
                    "mode": "PROVISIONAL_PREFIX",
                    "min_bytes": 4,
                    "min_duration_seconds": 0,
                },
            }],
        }
        repository.create_job(
            job_id=job_id,
            idempotency_key="manual-dispatch-" + job_id,
            request_hash="f" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=False,
        )
        self.service.create(
            job_id, "manual.mp4", 4,
            expected_size_bytes=8,
            ingestion_id=ingestion_id,
        )
        self.add(ingestion_id, 0, b"abcd", 0, 1)
        with self.sessions() as session:
            workflow = session.query(WorkflowRecord).filter_by(job_id=job_id).one()
            self.assertFalse(workflow.dispatch_enabled)
            self.assertEqual(
                session.query(OutboxRecord).filter_by(job_id=job_id).count(), 0
            )

    def test_cancelled_ingestion_invalidates_already_enqueued_provisional_dispatch(self):
        ingestion_id = str(uuid4())
        job_id = str(uuid4())
        repository = WorkflowRepository(None, engine=self.engine)
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "check",
                "operation": "video.input.check",
                "stage_key": "check",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 30,
                },
                "resource_profile": "control",
                "input_contract": {
                    "version": 1,
                    "ingestion_id": ingestion_id,
                    "mode": "PROVISIONAL_PREFIX",
                    "min_bytes": 4,
                    "min_duration_seconds": 1,
                },
            }],
        }
        repository.create_job(
            job_id=job_id,
            idempotency_key="cancelled-provisional-" + job_id,
            request_hash="d" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        self.service.create(
            job_id, "source.mp4", 4,
            expected_size_bytes=8,
            ingestion_id=ingestion_id,
        )
        self.add(ingestion_id, 0, b"abcd", 0, 1)
        with self.sessions() as session:
            outbox = session.query(OutboxRecord).filter_by(job_id=job_id).one()
            self.assertEqual(outbox.state, "PENDING")
            self.assertEqual(outbox.payload_json["source_ingestion_id"], ingestion_id)
            self.assertEqual(outbox.payload_json["source_revision"], 1)

        # The dispatch intent is already durable. Cancellation must still win
        # at the claim boundary and prevent a stale message from issuing a lease.
        self.service.cancel(ingestion_id)
        with self.assertRaisesRegex(
                InvalidStateTransition, "cancelled or failed"):
            repository.claim_node_attempt(job_id, "check", "ingest-worker")
        with self.sessions() as session:
            self.assertEqual(
                session.query(AttemptRecord).join(
                    StageRecord, AttemptRecord.stage_id == StageRecord.id
                ).join(
                    WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id
                ).filter(WorkflowRecord.job_id == job_id).count(), 0
            )
            self.assertEqual(
                session.query(OutboxRecord).filter_by(job_id=job_id).one().state,
                "CANCELLED",
            )
            ingestion = session.get(IngestionSessionRecord, ingestion_id)
            self.assertEqual(ingestion.state, "CANCELLED")
            self.assertEqual(ingestion.revision, 2)
        repository.close()


    def test_cancel_during_chunk_upload_discards_uncommitted_object(self):
        ingestion_id = self.create(b"abcdefgh")
        upload_started = threading.Event()
        release_upload = threading.Event()
        original_put = self.service._store.put_bytes_for_ingestion
        errors = []

        def pause_upload(*args, **kwargs):
            upload_started.set()
            if not release_upload.wait(timeout=10):
                raise RuntimeError("test upload gate timed out")
            return original_put(*args, **kwargs)

        def upload():
            try:
                self.add(ingestion_id, 0, b"abcd")
            except Exception as exc:
                errors.append(exc)

        self.service._store.put_bytes_for_ingestion = pause_upload
        worker = threading.Thread(target=upload)
        try:
            worker.start()
            self.assertTrue(upload_started.wait(timeout=15), "upload did not reach the storage boundary: {!r}".format(errors))
            cancelled = self.service.cancel(ingestion_id)
            self.assertEqual(cancelled["state"], "CANCELLED")
            release_upload.set()
            worker.join(timeout=10)
        finally:
            release_upload.set()
            worker.join(timeout=10)
            self.service._store.put_bytes_for_ingestion = original_put

        self.assertFalse(worker.is_alive(), "upload worker must finish after cancellation")
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], IngestionCancelled)
        snapshot = self.service.get(ingestion_id)
        self.assertEqual(snapshot["state"], "CANCELLED")
        self.assertEqual(snapshot["chunks"], [])
        self.assertEqual(self.s3.objects, {})

    def test_missing_chunk_prevents_finalization_then_retry_succeeds(self):
        source = b"abcdefghij"
        ingestion_id = self.create(source)
        self.add(ingestion_id, 0, source[:4])
        self.add(ingestion_id, 2, source[8:])
        with self.assertRaises(IncompleteIngestion):
            self.service.finalize(ingestion_id)
        self.add(ingestion_id, 1, source[4:8])
        self.assertEqual(self.service.finalize(ingestion_id)["state"], "COMPLETE")

    def test_offset_order_and_reorder_window_are_enforced(self):
        ingestion_id = self.create(b"abcdefghijklmnop", max_pending=2)
        with self.assertRaises(IngestionConflict):
            self.service.accept_chunk(
                ingestion_id, str(uuid4()), 1, 3, b"efgh",
                hashlib.sha256(b"efgh").hexdigest(),
            )
        with self.assertRaises(IngestionBackpressure):
            self.service.accept_chunk(
                ingestion_id, str(uuid4()), 2, 8, b"ijkl",
                hashlib.sha256(b"ijkl").hexdigest(),
            )

    def test_chunk_time_ranges_must_be_valid_and_contiguous_for_progress(self):
        ingestion_id = self.create(b"abcdefgh")
        with self.assertRaises(ValueError):
            self.add(ingestion_id, 0, b"abcd", 1, 1)
        self.add(ingestion_id, 0, b"abcd", 0, 1)
        self.add(ingestion_id, 1, b"efgh", 2, 3)
        view = self.service.progressive_view(ingestion_id)
        self.assertEqual(view["contiguous_bytes"], 8)
        self.assertEqual(view["duration_seconds"], 1)

    def test_finalizing_fence_blocks_cancel_and_new_chunks(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_put_file = self.store.put_file_for_ingestion

        def inspect_publication(*args, **kwargs):
            with self.sessions() as session:
                row = session.get(IngestionSessionRecord, ingestion_id)
                self.assertEqual(row.state, "FINALIZING")
                self.assertEqual(row.revision, 3)
            with self.assertRaises(IngestionFinalizationBusy):
                self.service.cancel(ingestion_id)
            payload = b"xxxx"
            with self.assertRaises(IngestionCancelled):
                self.service.accept_chunk(
                    ingestion_id, str(uuid4()), 2, 8, payload,
                    hashlib.sha256(payload).hexdigest(),
                )
            return original_put_file(*args, **kwargs)

        self.store.put_file_for_ingestion = inspect_publication
        result = self.service.finalize(ingestion_id)
        self.assertEqual(result["state"], "COMPLETE")
        self.assertEqual(result["revision"], 4)

    def test_cancel_after_expired_finalizer_exit_removes_uncommitted_source(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        original_worker = settings.WORKFLOW_HOST_WORKER_ID
        original_cgroup_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        settings.WORKFLOW_HOST_WORKER_ID = "test-host-worker"
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = ""
        current_identity = read_process_identity(os.getpid())
        prior_pid = 424245
        source_key = ingestion_scoped_object_key(
            "source/source.mp4",
            ingestion_id,
        )
        with tempfile.TemporaryDirectory() as root:
            child = tempfile.mkdtemp(dir=root)
            source_path = os.path.join(child, "source.mp4")
            with open(source_path, "wb") as stream:
                stream.write(b"abcdefgh")
            self.store.put_file_for_ingestion(
                source_path,
                "source/source.mp4",
                ingestion_id,
                child,
                root,
                "video/mp4",
            )

        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "9" * 64
            row.finalization_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            row.finalization_worker_id = "test-host-worker"
            row.finalization_boot_id = "test-boot-id"
            row.finalization_process_pid = prior_pid
            row.finalization_process_start_ticks = 123456
            row.finalization_pid_namespace_inode = current_identity["pid_namespace_inode"]

        def process_identity_for(pid):
            if pid == os.getpid():
                return current_identity
            if pid == prior_pid:
                return None
            return None

        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ), patch(
                "video_streaming.workflows.incremental_ingestion.read_process_identity",
                side_effect=process_identity_for,
            ):
                result = self.service.cancel(ingestion_id)
        finally:
            settings.WORKFLOW_HOST_WORKER_ID = original_worker
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_cgroup_worker

        self.assertEqual(result["state"], "CANCELLED")
        self.assertNotIn(("media-output", source_key), self.s3.objects)
        with self.sessions() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            self.assertFalse(row.cleanup_pending)
            self.assertIsNone(row.finalization_process_pid)
            self.assertIsNone(row.finalization_process_start_ticks)
            self.assertIsNone(row.finalization_pid_namespace_inode)

    def test_cancel_refuses_expired_lease_while_prior_process_is_live(self):
        ingestion_id = self.create(b"abcdefgh")
        self.add(ingestion_id, 0, b"abcd")
        original_worker = settings.WORKFLOW_HOST_WORKER_ID
        original_cgroup_worker = settings.ATTEMPT_CGROUP_V2_WORKER_ID
        settings.WORKFLOW_HOST_WORKER_ID = "test-host-worker"
        settings.ATTEMPT_CGROUP_V2_WORKER_ID = ""
        current_identity = read_process_identity(os.getpid())
        prior_pid = 424247
        prior_identity = {
            "pid": prior_pid,
            "state": "S",
            "start_ticks": 222222,
            "pid_namespace_inode": current_identity["pid_namespace_inode"],
            "current_pid_namespace_inode": current_identity["pid_namespace_inode"],
        }
        with self.sessions.begin() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            row.state = "FINALIZING"
            row.finalization_token_sha256 = "8" * 64
            row.finalization_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            row.finalization_worker_id = "test-host-worker"
            row.finalization_boot_id = "test-boot-id"
            row.finalization_process_pid = prior_pid
            row.finalization_process_start_ticks = prior_identity["start_ticks"]
            row.finalization_pid_namespace_inode = prior_identity["pid_namespace_inode"]

        def process_identity_for(pid):
            if pid == os.getpid():
                return current_identity
            if pid == prior_pid:
                return prior_identity
            return None

        try:
            with patch(
                "video_streaming.workflows.incremental_ingestion.read_boot_id",
                return_value="test-boot-id",
            ), patch(
                "video_streaming.workflows.incremental_ingestion.read_process_identity",
                side_effect=process_identity_for,
            ):
                with self.assertRaises(IngestionFinalizationBusy):
                    self.service.cancel(ingestion_id)
        finally:
            settings.WORKFLOW_HOST_WORKER_ID = original_worker
            settings.ATTEMPT_CGROUP_V2_WORKER_ID = original_cgroup_worker
        self.assertEqual(self.service.get(ingestion_id)["state"], "FINALIZING")

    def test_cancel_retains_source_object_with_foreign_ingestion_metadata(self):
        ingestion_id = self.create(b"abcdefgh")
        source_key = ingestion_scoped_object_key("source/source.mp4", ingestion_id)
        self.s3.objects[("media-output", source_key)] = {
            "body": b"foreign",
            "Metadata": {"ingestion_id": "another-ingestion"},
            "ContentType": "video/mp4",
        }
        result = self.service.cancel(ingestion_id)
        self.assertEqual(result["state"], "CANCELLED")
        self.assertIn(("media-output", source_key), self.s3.objects)
        with self.sessions() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            self.assertTrue(row.cleanup_pending)

    def test_cancel_cleans_only_its_own_provisional_chunks(self):
        first = self.create(b"abcdefgh")
        self.add(first, 0, b"abcd")
        second = self.create(b"abcdefgh")
        self.add(second, 0, b"abcd")
        second_uri = self.service.progressive_view(second)["chunks"][0]["artifact_uri"]
        self.service.cancel(first)
        second_identity = parse_artifact_uri(second_uri)
        self.assertIn(second_identity, self.s3.objects)
        cancelled = self.service.get(first)
        self.assertEqual(cancelled["state"], "CANCELLED")
        self.assertEqual(cancelled["revision"], 2)
        self.service.cancel(first)
        self.assertEqual(self.service.get(first)["revision"], 2)
        cancelled_view = self.service.progressive_view(first)
        self.assertEqual(cancelled_view["status"], "UNAVAILABLE")
        self.assertEqual(cancelled_view["chunks"], [])
        with self.assertRaises(IngestionCancelled):
            self.add(first, 1, b"efgh")

    def test_cancel_does_not_remove_another_sessions_objects(self):
        first = self.create(b"abcdefgh")
        second = self.create(b"abcdefgh")
        self.add(first, 0, b"abcd")
        self.add(second, 0, b"abcd")
        second_uri = self.service.progressive_view(second)["chunks"][0]["artifact_uri"]
        second_identity = parse_artifact_uri(second_uri)
        second_objects = {second_identity: self.s3.objects[second_identity]}
        self.service.cancel(first)
        self.assertIn(second_identity, self.s3.objects)
        self.assertEqual(self.s3.objects[second_identity], second_objects[second_identity])

    def test_final_source_checksum_mismatch_never_marks_complete(self):
        ingestion_id = self.service.create(
            self.job_id, "source.mp4", 4, expected_size_bytes=8,
            expected_sha256="0" * 64,
        )["id"]
        self.add(ingestion_id, 0, b"abcd")
        self.add(ingestion_id, 1, b"efgh")
        with self.assertRaises(IngestionConflict):
            self.service.finalize(ingestion_id)
        snapshot = self.service.get(ingestion_id)
        self.assertEqual(snapshot["state"], "OPEN")
        self.assertIsNone(snapshot["final_artifact_uri"])
        with self.sessions() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            self.assertIsNone(row.finalization_token_sha256)
            self.assertIsNone(row.finalization_lease_expires_at)


if __name__ == "__main__":
    unittest.main()
