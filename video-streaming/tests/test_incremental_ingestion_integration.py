"""Real PostgreSQL + S3-compatible acceptance for incremental ingestion.

This suite is intentionally opt-in: CI supplies a migrated PostgreSQL database
and a S3-compatible endpoint. The SQLite/unit fake remains a fast logic test only.
"""
import faulthandler
import hashlib
import multiprocessing
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from queue import Empty
from uuid import uuid4

import boto3
from botocore.config import Config
from sqlalchemy import create_engine, delete, event, inspect, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from video_streaming.scratch_paths import read_process_identity
from video_streaming.workflows.artifact_store import ArtifactNotFound, S3ArtifactStore
from video_streaming.workflows.incremental_ingestion import (
    IncrementalIngestionService,
    InputContract,
    IngestionChunkRecord,
    UploadAdmissionRequestRecord,
    UploadAdmissionTenantCursorRecord,
)
from video_streaming.workflows.upload_admission import (
    UploadAdmissionBackpressure,
    UploadAdmissionConflict,
    UploadAdmissionCoordinator,
    fence_worker,
)
from video_streaming.workflows.domain import InvalidStateTransition
from video_streaming.workflows.execution_plan import execution_plan_sha256
from video_streaming.workflows.repository import (
    ArtifactRecord, JobRecord, OutboxRecord, StageRecord,
    WorkflowRecord, WorkflowRepository, WorkflowTenantDispatchCursorRecord,
)


def _accept_ingestion_chunk_in_process(
        database_url, endpoint, bucket, ingestion_id, chunk_index,
        payload, barrier, result_queue):
    """Run one independent service/engine process against shared PostgreSQL/S3."""
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    try:
        s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
            region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
            config=Config(s3={"addressing_style": "path"}),
        )
        service = IncrementalIngestionService(
            artifact_store=S3ArtifactStore(s3, bucket),
            engine=engine,
            max_chunk_size_bytes=1024,
            max_concurrent_uploads=2,
            upload_wait_seconds=5,
        )
        try:
            barrier.wait(timeout=20)
            service.accept_chunk(
                ingestion_id,
                str(uuid4()),
                chunk_index,
                chunk_index * 4,
                payload,
                hashlib.sha256(payload).hexdigest(),
            )
            result_queue.put(("accepted", chunk_index))
        except Exception as exc:
            result_queue.put((type(exc).__name__, chunk_index))
        finally:
            service.close()
    finally:
        engine.dispose()


def _accept_chunk_then_exit_process(
        database_url, endpoint, bucket, ingestion_id, chunk_id,
        chunk_index, chunk_size, payload, result_queue):
    """Commit one chunk from a disposable worker process, then exit."""
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    service = None
    try:
        s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
            region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
            config=Config(s3={"addressing_style": "path"}),
        )
        service = IncrementalIngestionService(
            artifact_store=S3ArtifactStore(s3, bucket),
            engine=engine,
            max_chunk_size_bytes=1024,
            max_concurrent_uploads=2,
        )
        service.accept_chunk(
            ingestion_id,
            chunk_id,
            chunk_index,
            chunk_index * chunk_size,
            payload,
            hashlib.sha256(payload).hexdigest(),
        )
        result_queue.put(("accepted", chunk_index))
    except Exception as exc:
        result_queue.put((type(exc).__name__, str(exc)))
    finally:
        if service is not None:
            service.close()
        engine.dispose()


@unittest.skipUnless(
    os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql")
    and os.environ.get("WORKFLOW_TEST_S3_ENDPOINT"),
    "PostgreSQL + S3-compatible integration services are not configured",
)
def _reserve_upload_admission_in_process(
        database_url, request_id, worker_id, boot_id, result_queue):
    """Reserve and finish one admission request in an independent process."""
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    sessions = sessionmaker(bind=engine, future=True)

    def acquire_slot(tenant_key, wait=False):
        return {"tenant_key": tenant_key}

    def release_slot(_slot):
        return None

    coordinator = UploadAdmissionCoordinator(
        sessions,
        acquire_slot,
        release_slot,
        worker_id=worker_id,
        boot_id=boot_id,
        max_concurrent_uploads=1,
        max_concurrent_uploads_per_tenant=1,
        max_queued_uploads=10,
        max_queued_uploads_per_tenant=5,
        lease_ttl_seconds=30,
    )
    try:
        reservation = coordinator.wait_for_reservation(
            request_id, timeout_seconds=30
        )
        if reservation is None:
            result_queue.put((
                "error", request_id, "reservation timed out", os.getpid()
            ))
            return
        result_queue.put((
            "acquired", request_id, reservation["tenant_id"], os.getpid()
        ))
        time.sleep(0.05)
        coordinator.release_connection(reservation)
        if not coordinator.complete_with_retry(reservation):
            result_queue.put((
                "error", request_id, "completion was not persisted", os.getpid()
            ))
            return
        result_queue.put((
            "done", request_id, reservation["tenant_id"], os.getpid()
        ))
    except Exception as exc:  # noqa: BLE001 - report any worker failure to the parent
        result_queue.put(("error", request_id, repr(exc), os.getpid()))
    finally:
        engine.dispose()


def _reserve_upload_admission_stream_process(
        database_url, worker_id, boot_id, request_queue, result_queue,
        initial_release_event):
    """Process a tenant's request stream against the shared durable scheduler."""
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    sessions = sessionmaker(bind=engine, future=True)

    def acquire_slot(tenant_key, wait=False):
        return {"tenant_key": tenant_key}

    def release_slot(_slot):
        return None

    coordinator = UploadAdmissionCoordinator(
        sessions,
        acquire_slot,
        release_slot,
        worker_id=worker_id,
        boot_id=boot_id,
        max_concurrent_uploads=1,
        max_concurrent_uploads_per_tenant=1,
        max_queued_uploads=20,
        max_queued_uploads_per_tenant=10,
        lease_ttl_seconds=30,
        process_identity_reader=read_process_identity,
    )
    first_reservation = True
    try:
        while True:
            try:
                request_id = request_queue.get(timeout=30)
            except Empty:
                result_queue.put((
                    "error", None, "request stream timed out", os.getpid()
                ))
                return
            if request_id is None:
                return
            try:
                reservation = coordinator.wait_for_reservation(
                    request_id, timeout_seconds=30
                )
                if reservation is None:
                    result_queue.put((
                        "error", request_id, "reservation timed out", os.getpid()
                    ))
                    continue
                result_queue.put((
                    "acquired", request_id, reservation["tenant_id"], os.getpid()
                ))
                if first_reservation:
                    initial_release_event.wait(timeout=30)
                    first_reservation = False
                else:
                    time.sleep(0.05)
                coordinator.release_connection(reservation)
                if not coordinator.complete_with_retry(reservation):
                    result_queue.put((
                        "error", request_id,
                        "completion was not persisted", os.getpid()
                    ))
                    continue
                result_queue.put((
                    "done", request_id, reservation["tenant_id"], os.getpid()
                ))
            except Exception as exc:  # noqa: BLE001 - report worker failures
                result_queue.put((
                    "error", request_id, repr(exc), os.getpid()
                ))
    finally:
        engine.dispose()


def _reserve_upload_admission_and_hold_process(
        database_url, request_id, worker_id, boot_id, result_queue):
    """Hold a durable reservation until the parent simulates worker death."""
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    sessions = sessionmaker(bind=engine, future=True)

    def acquire_slot(tenant_key, wait=False):
        return {"tenant_key": tenant_key}

    def release_slot(_slot):
        return None

    coordinator = UploadAdmissionCoordinator(
        sessions,
        acquire_slot,
        release_slot,
        worker_id=worker_id,
        boot_id=boot_id,
        max_concurrent_uploads=1,
        max_concurrent_uploads_per_tenant=1,
        max_queued_uploads=10,
        max_queued_uploads_per_tenant=5,
        lease_ttl_seconds=30,
        process_identity_reader=read_process_identity,
    )
    try:
        reservation = coordinator.wait_for_reservation(
            request_id, timeout_seconds=30
        )
        if reservation is None:
            result_queue.put((
                "error", request_id, "reservation timed out", os.getpid()
            ))
            return
        result_queue.put(("reserved", request_id, os.getpid(), reservation))
        # The parent deliberately terminates this worker while it owns the
        # reservation. Use sleep rather than multiprocessing.Event.wait:
        # killing a process while it holds the Event condition lock can make
        # the parent's later Event.set() deadlock indefinitely.
        time.sleep(60)
    except Exception as exc:  # noqa: BLE001 - report worker failures
        result_queue.put(("error", request_id, repr(exc), os.getpid()))
    finally:
        engine.dispose()


def _try_upload_admission_once_process(
        database_url, request_id, worker_id, boot_id, result_queue):
    """Observe a queued request from an independent worker, then wait to be killed."""
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    sessions = sessionmaker(bind=engine, future=True)

    def acquire_slot(tenant_key, wait=False):
        return {"tenant_key": tenant_key}

    def release_slot(_slot):
        return None

    coordinator = UploadAdmissionCoordinator(
        sessions,
        acquire_slot,
        release_slot,
        worker_id=worker_id,
        boot_id=boot_id,
        max_concurrent_uploads=1,
        max_concurrent_uploads_per_tenant=1,
        max_queued_uploads=10,
        max_queued_uploads_per_tenant=5,
        lease_ttl_seconds=30,
        process_identity_reader=read_process_identity,
    )
    try:
        try:
            reservation = coordinator.try_reserve(request_id)
        except UploadAdmissionBackpressure:
            reservation = None
        if reservation is None:
            result_queue.put(("queued", request_id, os.getpid()))
            # The parent terminates this queued worker. Avoid a shared Event
            # lock that could be left locked when the process is killed.
            time.sleep(60)
            return
        result_queue.put(("unexpectedly_reserved", request_id, os.getpid()))
    except Exception as exc:  # noqa: BLE001 - report worker failures
        result_queue.put(("error", request_id, repr(exc)))
    finally:
        engine.dispose()



def _accept_chunk_blocked_upload_process(
    database_url,
    endpoint_url,
    bucket,
    ingestion_id,
    chunk_id,
    worker_id,
    boot_id,
    result_queue,
    block_at="store_method",
):
    engine = create_engine(
        database_url,
        future=True,
        pool_pre_ping=True,
        pool_size=1,
        max_overflow=0,
    )
    client = None
    service = None
    try:
        client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
            aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
            config=Config(
                connect_timeout=5,
                read_timeout=10,
                retries={"mode": "standard", "max_attempts": 2},
                tcp_keepalive=True,
                s3={"addressing_style": "path"},
            ),
        )
        store = S3ArtifactStore(client, bucket)
        service = IncrementalIngestionService(
            artifact_store=store,
            engine=engine,
            max_chunk_size_bytes=1024,
            max_concurrent_uploads=1,
            upload_wait_seconds=5,
        )
        coordinator = UploadAdmissionCoordinator(
            service._sessions,
            service._acquire_distributed_upload_slot,
            service._release_distributed_upload_slot,
            worker_id=worker_id,
            boot_id=boot_id,
            max_concurrent_uploads=1,
            max_concurrent_uploads_per_tenant=1,
            max_queued_uploads=10,
            max_queued_uploads_per_tenant=5,
            lease_ttl_seconds=60,
            discovery_tenants=16,
            process_identity_reader=read_process_identity,
            reconcile_object=service._reconcile_upload_admission_object,
        )
        service._upload_admission = coordinator
        if block_at == "client_put":
            original_put = client.put_object

            def block_object_store_put(*args, **kwargs):
                result_queue.put(("put_object_started", os.getpid()))
                # Stay inside the S3 client API call until the parent kills
                # this worker. Sleeping holds the boundary without a
                # multiprocessing.Event lock that survives process death.
                time.sleep(60)
                return original_put(*args, **kwargs)

            client.put_object = block_object_store_put
        elif block_at == "store_method":
            original_put = store.put_bytes_for_ingestion

            def block_object_store_put(payload, *args, **kwargs):
                result_queue.put(("upload_started", os.getpid()))
                # Stay inside the object-store API boundary until the parent
                # kills this worker; do not block on a shared Event lock.
                time.sleep(60)
                return original_put(payload, *args, **kwargs)

            store.put_bytes_for_ingestion = block_object_store_put
        else:
            raise ValueError("unsupported object-store block point")
        payload = b"abcdefgh"
        result = service.accept_chunk(
            ingestion_id,
            chunk_id,
            0,
            0,
            payload,
            hashlib.sha256(payload).hexdigest(),
        )
        result_queue.put(("completed", result))
    except Exception as exc:
        result_queue.put(("error", repr(exc)))
        raise
    finally:
        if service is not None:
            admission_engine = getattr(service, "_admission_engine", None)
            if admission_engine is not None:
                admission_engine.dispose()
        if client is not None:
            client.close()
        engine.dispose()


class IncrementalIngestionPostgresS3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database_url = os.environ.get("WORKFLOW_DATABASE_URL")
        endpoint = os.environ.get("WORKFLOW_TEST_S3_ENDPOINT")
        if not database_url or not database_url.startswith("postgresql"):
            raise unittest.SkipTest(
                "PostgreSQL/S3 acceptance requires WORKFLOW_DATABASE_URL"
            )
        if not endpoint:
            raise unittest.SkipTest(
                "PostgreSQL/S3 acceptance requires WORKFLOW_TEST_S3_ENDPOINT"
            )
        cls.database_url = database_url
        cls.endpoint = endpoint
        # Emit one all-thread stack dump if the PostgreSQL/S3 suite stalls.
        faulthandler.dump_traceback_later(600, repeat=False)

    @classmethod
    def tearDownClass(cls):
        faulthandler.cancel_dump_traceback_later()

    def setUp(self):
        self.engine = create_engine(self.database_url, future=True, pool_pre_ping=True)
        self.sessions = sessionmaker(bind=self.engine, future=True)
        self.bucket = "video-ingestion-" + uuid4().hex[:16]
        self.s3 = boto3.client(
            "s3",
            endpoint_url=self.endpoint,
            aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
            region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
            # Bound local Silo requests so a stalled endpoint fails fast instead
            # of consuming the full 30-minute CI job timeout.
            config=Config(
                connect_timeout=5,
                read_timeout=10,
                retries={"mode": "standard", "max_attempts": 2},
                tcp_keepalive=True,
                s3={"addressing_style": "path"},
            ),
        )
        self.s3.create_bucket(Bucket=self.bucket)
        self.store = S3ArtifactStore(self.s3, self.bucket)
        self.job_id = str(uuid4())
        with self.sessions.begin() as session:
            session.add(JobRecord(
                id=self.job_id,
                idempotency_key="incremental-ingestion-" + self.job_id,
                request_hash="a" * 64,
                reference_id="incremental-ingestion-integration",
            ))
        self.service = IncrementalIngestionService(
            artifact_store=self.store,
            engine=self.engine,
            max_chunk_size_bytes=1024,
            max_concurrent_uploads=2,
        )

    def tearDown(self):
        try:
            response = self.s3.list_objects_v2(Bucket=self.bucket)
            objects = [{"Key": item["Key"]} for item in response.get("Contents", [])]
            if objects:
                self.s3.delete_objects(
                    Bucket=self.bucket,
                    Delete={"Objects": objects, "Quiet": True},
                )
            self.s3.delete_bucket(Bucket=self.bucket)
        finally:
            self.service.close()
            self.engine.dispose()


    def test_upload_admission_queue_schema_is_tenant_scoped_and_fenced(self):
        inspector = inspect(self.engine)
        request_columns = {
            column["name"]
            for column in inspector.get_columns("workflow_upload_admission_requests")
        }
        self.assertTrue({
            "tenant_id",
            "tenant_key",
            "generation",
            "lease_token_sha256",
            "process_start_ticks",
            "pid_namespace_inode",
            "upload_started_at",
            "upload_finished_at",
        }.issubset(request_columns))
        index_names = {
            index["name"]
            for index in inspector.get_indexes("workflow_upload_admission_requests")
        }
        self.assertTrue({
            "ix_workflow_upload_admission_ready",
            "ix_workflow_upload_admission_tenant_head",
            "ix_workflow_upload_admission_expired_lease",
        }.issubset(index_names))

        ingestion = self.service.create(
            self.job_id,
            "admission-schema.mp4",
            4,
            expected_size_bytes=4,
        )
        now = datetime.now(timezone.utc)
        with self.sessions.begin() as session:
            session.add(UploadAdmissionTenantCursorRecord(
                tenant_key="system",
                tenant_id=None,
                updated_at=now,
            ))
            session.add(UploadAdmissionRequestRecord(
                id=str(uuid4()),
                ingestion_id=ingestion["id"],
                job_id=self.job_id,
                tenant_id=None,
                tenant_key="system",
                chunk_id=str(uuid4()),
                attempt_number=0,
                idempotency_key_sha256="a" * 64,
                state="QUEUED",
                attempts=0,
                available_at=now,
                generation=0,
                created_at=now,
                updated_at=now,
            ))
        tenant_job_id = str(uuid4())
        with self.sessions.begin() as session:
            session.add(JobRecord(
                id=tenant_job_id,
                idempotency_key="admission-tenant-" + tenant_job_id,
                request_hash="b" * 64,
                reference_id="upload-admission-tenant-scope",
                owner_tenant_id="real-tenant",
                owner_issuer="https://issuer.example",
                owner_subject="subject-1",
            ))
        tenant_ingestion = self.service.create(
            tenant_job_id,
            "tenant-admission-schema.mp4",
            4,
            expected_size_bytes=4,
        )
        with self.assertRaises(DBAPIError):
            with self.sessions.begin() as session:
                session.add(UploadAdmissionRequestRecord(
                    id=str(uuid4()),
                    ingestion_id=tenant_ingestion["id"],
                    job_id=tenant_job_id,
                    tenant_id=None,
                    tenant_key="system",
                    chunk_id=str(uuid4()),
                    attempt_number=0,
                    idempotency_key_sha256="b" * 64,
                    state="QUEUED",
                    attempts=0,
                    available_at=now,
                    generation=0,
                    created_at=now,
                    updated_at=now,
                ))
                session.flush()


    def _create_tenant_ingestion(self, tenant_id, suffix):
        job_id = str(uuid4())
        with self.sessions.begin() as session:
            session.add(JobRecord(
                id=job_id,
                idempotency_key="upload-admission-" + suffix + "-" + job_id,
                request_hash=("c" if suffix == "a" else "d") * 64,
                reference_id="upload-admission-" + suffix + "-" + job_id,
                owner_tenant_id=tenant_id,
                owner_issuer="https://issuer.example",
                owner_subject="subject-" + suffix,
            ))
        ingestion = self.service.create(
            job_id,
            "upload-admission-" + suffix + ".mp4",
            8,
            expected_size_bytes=8,
        )
        return job_id, ingestion["id"]

    def _upload_admission_coordinator(
        self,
        max_concurrent=1,
        max_per_tenant=1,
        max_queued=10,
        max_queued_per_tenant=5,
        reconcile_object=None,
        discovery_tenants=16,
        reaper_batch_size=16,
        clear_existing=True,
        process_identity_reader=None,
        worker_id="integration-host",
        boot_id="integration-boot",
    ):
        # The integration class shares one PostgreSQL database across methods;
        # queue rows/cursors are global by design, so isolate each test explicitly.
        if clear_existing:
            with self.sessions.begin() as session:
                session.query(UploadAdmissionRequestRecord).delete(
                    synchronize_session=False
                )
                session.query(UploadAdmissionTenantCursorRecord).delete(
                    synchronize_session=False
                )
        acquired = []
        released = []

        def acquire_slot(tenant_key, wait=False):
            acquired.append(tenant_key)
            return {
                "connection": object(),
                "global_slot": 0,
                "tenant_slot": 0,
                "tenant_id": tenant_key,
            }

        def release_slot(slot):
            released.append(slot["tenant_id"])

        namespace_inode = os.stat("/proc/self/ns/pid").st_ino
        if process_identity_reader is None:
            def process_identity_reader(pid):
                return {
                    "pid": pid,
                    "start_ticks": 12345,
                    "pid_namespace_inode": namespace_inode,
                    "current_pid_namespace_inode": namespace_inode,
                    "state": "S",
                }
        coordinator = UploadAdmissionCoordinator(
            self.sessions,
            acquire_slot,
            release_slot,
            worker_id=worker_id,
            boot_id=boot_id,
            max_concurrent_uploads=max_concurrent,
            max_concurrent_uploads_per_tenant=max_per_tenant,
            max_queued_uploads=max_queued,
            max_queued_uploads_per_tenant=max_queued_per_tenant,
            lease_ttl_seconds=60,
            discovery_tenants=discovery_tenants,
            reaper_batch_size=reaper_batch_size,
            process_identity_reader=process_identity_reader,
            reconcile_object=reconcile_object,
        )
        return coordinator, acquired, released

    def test_upload_admission_rejections_are_durable_and_queryable_by_tenant(self):
        job_a, ingestion_a = self._create_tenant_ingestion("tenant-metrics-a", "a")
        job_b, ingestion_b = self._create_tenant_ingestion("tenant-metrics-b", "b")
        coordinator, _acquired, _released = self._upload_admission_coordinator(
            max_queued=1,
            max_queued_per_tenant=1,
        )
        request_a = coordinator.enqueue(
            ingestion_a, job_a, "tenant-metrics-a", str(uuid4()),
            "s3://video-test/" + ingestion_a + "/metrics-a", 5,
        )
        with self.assertRaises(UploadAdmissionBackpressure):
            coordinator.enqueue(
                ingestion_b, job_b, "tenant-metrics-b", str(uuid4()),
                "s3://video-test/" + ingestion_b + "/metrics-b", 5,
            )

        repository = WorkflowRepository(None, engine=self.engine)
        snapshot = repository.get_upload_admission_telemetry()
        self.assertEqual(snapshot["queue_depth"], 1)
        self.assertEqual(snapshot["active_reservations"], 0)
        self.assertEqual(snapshot["rejections"]["global_queue_full"], 1)
        self.assertEqual(snapshot["outcomes"]["enqueued"], 2)
        self.assertEqual(snapshot["outcomes"]["cancelled"], 1)

        tenant_stats = repository.get_upload_admission_tenant_stats()
        self.assertEqual(len(tenant_stats), 2)
        rejected = next(
            item for item in tenant_stats
            if item["tenant_key"] == coordinator._tenant_key("tenant-metrics-b")
        )
        self.assertEqual(rejected["states"]["cancelled"], 1)
        self.assertEqual(rejected["rejections"]["global_queue_full"], 1)
        queued = next(
            item for item in tenant_stats
            if item["tenant_key"] == coordinator._tenant_key("tenant-metrics-a")
        )
        self.assertEqual(queued["states"]["queued"], 1)
        self.assertEqual(coordinator.get_state(request_a), "QUEUED")

    def test_upload_admission_bounds_starvation_during_sustained_mixed_arrivals(self):
        tenants = {}
        coordinator, _acquired, _released = self._upload_admission_coordinator(
            max_concurrent=1,
            max_per_tenant=1,
            max_queued=20,
            max_queued_per_tenant=10,
        )
        context = multiprocessing.get_context("spawn")
        result_queue = context.Queue()
        initial_release_event = context.Event()
        request_queues = {}
        processes = []
        all_request_ids = set()

        def enqueue_for_tenant(tenant, values, round_index):
            for attempt in range(50):
                try:
                    request_id = coordinator.enqueue(
                        values["ingestion_id"],
                        values["job_id"],
                        tenant,
                        str(uuid4()),
                        "s3://video-test/{}/sustained-{}".format(
                            values["ingestion_id"], round_index
                        ),
                        30,
                    )
                    values["request_ids"].append(request_id)
                    all_request_ids.add(request_id)
                    request_queues[tenant].put(request_id)
                    return
                except UploadAdmissionBackpressure as exc:
                    if "scheduler is busy" not in str(exc) or attempt == 49:
                        raise
                    time.sleep(0.01)

        errors = []
        completed = set()
        try:
            for suffix in ("a", "b", "c"):
                tenant = "tenant-sustained-" + suffix
                job_id, ingestion_id = self._create_tenant_ingestion(tenant, suffix)
                tenants[tenant] = {
                    "job_id": job_id,
                    "ingestion_id": ingestion_id,
                    "request_ids": [],
                }
                request_queues[tenant] = context.Queue()
                process = context.Process(
                    target=_reserve_upload_admission_stream_process,
                    args=(
                        self.engine.url.render_as_string(hide_password=False),
                        "integration-worker-" + suffix,
                        "integration-boot",
                        request_queues[tenant],
                        result_queue,
                        initial_release_event,
                    ),
                )
                process.start()
                processes.append(process)

            # Queue one head per tenant, then hold the first acquired global
            # reservation behind an event while later arrivals are enqueued.
            # Subsequent reservations use short holds within the queue deadline.
            for tenant, values in tenants.items():
                enqueue_for_tenant(tenant, values, 0)
            acquired_message = None
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    message = result_queue.get(timeout=1)
                except Empty:
                    continue
                if message[0] == "acquired":
                    acquired_message = message
                    break
                if message[0] == "error":
                    raise AssertionError(
                        "worker failed before sustained arrivals: {}".format(message)
                    )
            self.assertIsNotNone(
                acquired_message,
                "a worker must hold a reservation before later arrivals",
            )

            for round_index in range(1, 5):
                for tenant, values in tenants.items():
                    enqueue_for_tenant(tenant, values, round_index)

            initial_release_event.set()
            while len(completed) < len(all_request_ids):
                try:
                    kind, request_id, tenant_or_error, _pid = result_queue.get(
                        timeout=60
                    )
                except Empty:
                    errors.append(
                        "timed out waiting for sustained admission workers"
                    )
                    break
                if kind == "error":
                    errors.append("{}: {}".format(request_id, tenant_or_error))
                    if request_id is not None:
                        completed.add(request_id)
                elif kind == "done":
                    completed.add(request_id)
        finally:
            initial_release_event.set()
            # Always wake every started worker, including when fixture creation,
            # process startup, enqueueing, or the readiness assertion fails.
            for request_queue in request_queues.values():
                request_queue.put(None)
            for process in processes:
                process.join(timeout=10)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=5)
                if process.is_alive():
                    errors.append("sustained admission worker did not exit")
                elif process.exitcode not in (0, None):
                    errors.append(
                        "sustained admission worker exited {}".format(
                            process.exitcode
                        )
                    )
            # These queues are created in the parent and receive request
            # messages there. Close their feeder threads after all workers stop
            # so pytest cannot hang during interpreter shutdown.
            for request_queue in request_queues.values():
                request_queue.close()
                request_queue.join_thread()
            result_queue.close()
            result_queue.join_thread()

        self.assertEqual(errors, [])
        self.assertEqual(completed, all_request_ids)
        with self.sessions() as session:
            rows = (
                session.query(UploadAdmissionRequestRecord)
                .filter(UploadAdmissionRequestRecord.id.in_(all_request_ids))
                .order_by(
                    UploadAdmissionRequestRecord.reserved_at.asc(),
                    UploadAdmissionRequestRecord.id.asc(),
                )
                .all()
            )
        self.assertEqual(len(rows), len(all_request_ids))
        self.assertTrue(all(row.state == "RELEASED" for row in rows))
        self.assertTrue(all(row.reserved_at is not None for row in rows))
        self.assertTrue(all(row.released_at is not None for row in rows))
        tenant_order = [row.tenant_id for row in rows]
        expected_tenants = set(tenants)
        for start in range(len(tenant_order) - 2):
            self.assertEqual(
                set(tenant_order[start:start + 3]),
                expected_tenants,
                "a continuously backlogged tenant exceeded the two-admission gap",
            )
        for index in range(len(rows) - 1):
            self.assertLessEqual(rows[index].released_at, rows[index + 1].reserved_at)

    def test_upload_admission_keeps_queued_request_after_worker_process_death(self):
        job_a, ingestion_a = self._create_tenant_ingestion(
            "tenant-queued-holder", "holder"
        )
        job_b, ingestion_b = self._create_tenant_ingestion(
            "tenant-queued-worker", "queued"
        )
        coordinator, _acquired, _released = self._upload_admission_coordinator(
            max_concurrent=1,
            max_per_tenant=1,
        )
        holder_request = coordinator.enqueue(
            ingestion_a,
            job_a,
            "tenant-queued-holder",
            str(uuid4()),
            "s3://video-test/{}/holder".format(ingestion_a),
            30,
        )
        queued_request = coordinator.enqueue(
            ingestion_b,
            job_b,
            "tenant-queued-worker",
            str(uuid4()),
            "s3://video-test/{}/queued".format(ingestion_b),
            30,
        )
        holder_reservation = coordinator.try_reserve(holder_request)
        self.assertIsNotNone(holder_reservation)

        context = multiprocessing.get_context("spawn")
        result_queue = context.Queue()
        worker = context.Process(
            target=_try_upload_admission_once_process,
            args=(
                self.engine.url.render_as_string(hide_password=False),
                queued_request,
                "integration-queued-worker",
                "integration-boot",
                result_queue,
            ),
        )
        replacement = None
        replacement_results = None
        worker_started = False
        replacement_started = False
        try:
            worker.start()
            worker_started = True
            kind, request_id, _pid = result_queue.get(timeout=30)
            self.assertEqual(kind, "queued")
            self.assertEqual(request_id, queued_request)
            with self.sessions() as session:
                row = session.get(UploadAdmissionRequestRecord, queued_request)
                self.assertEqual(row.state, "QUEUED")
                self.assertEqual(row.attempts, 0)

            worker.terminate()
            worker.join(timeout=10)
            self.assertFalse(worker.is_alive())
            self.assertEqual(coordinator.get_state(queued_request), "QUEUED")

            coordinator.release_connection(holder_reservation)
            coordinator.complete(holder_reservation)

            replacement_results = context.Queue()
            replacement = context.Process(
                target=_reserve_upload_admission_in_process,
                args=(
                    self.engine.url.render_as_string(hide_password=False),
                    queued_request,
                    "integration-replacement-worker",
                    "integration-boot",
                    replacement_results,
                ),
            )
            replacement.start()
            replacement_started = True
            messages = [
                replacement_results.get(timeout=30),
                replacement_results.get(timeout=30),
            ]
            replacement.join(timeout=10)
            if replacement.is_alive():
                replacement.terminate()
                replacement.join(timeout=5)
            self.assertEqual(replacement.exitcode, 0)
            self.assertEqual(
                [message[0] for message in messages],
                ["acquired", "done"],
            )
            self.assertTrue(all(message[1] == queued_request for message in messages))
            self.assertEqual(coordinator.get_state(queued_request), "RELEASED")
        finally:
            # A failed parent assertion must not leave the replacement worker
            # alive and keep the integration test process from exiting.
            if replacement_started:
                if replacement.is_alive():
                    replacement.terminate()
                replacement.join(timeout=5)
            if worker_started:
                if worker.is_alive():
                    worker.terminate()
                worker.join(timeout=5)
            for result_channel in (result_queue, replacement_results):
                if result_channel is not None:
                    result_channel.close()
                    result_channel.join_thread()

    def test_upload_admission_renewal_racing_with_fence_is_serialized(self):
        job_id, ingestion_id = self._create_tenant_ingestion(
            "tenant-renew-fence-race", "race"
        )
        worker_id = "integration-host-renew-fence-race-" + uuid4().hex
        boot_id = "integration-boot-renew-fence-race"
        coordinator, _acquired, _released = self._upload_admission_coordinator(
            process_identity_reader=read_process_identity,
            worker_id=worker_id,
            boot_id=boot_id,
        )
        request_id = coordinator.enqueue(
            ingestion_id,
            job_id,
            "tenant-renew-fence-race",
            str(uuid4()),
            "s3://video-test/{}/renew-fence-race".format(ingestion_id),
            30,
        )
        reservation = coordinator.try_reserve(request_id)
        self.assertIsNotNone(reservation)
        barrier = threading.Barrier(2)

        def renew_during_fence():
            barrier.wait(timeout=5)
            for _attempt in range(50):
                try:
                    coordinator.renew(reservation)
                    return "renewed_during_race"
                except UploadAdmissionBackpressure:
                    time.sleep(0.01)
                except UploadAdmissionConflict:
                    return "rejected_after_fence"
            raise AssertionError("renewal did not settle during fence race")

        def fence_during_renewal():
            barrier.wait(timeout=5)
            for _attempt in range(50):
                try:
                    return fence_worker(
                        self.sessions,
                        worker_id=worker_id,
                        boot_id=boot_id,
                        operator_id="owner@example.test",
                        reason=(
                            "Controlled concurrent renew-versus-fence integration test."
                        ),
                        evidence_ref="TEST-580-renew-fence-race",
                        expected_fence_epoch=0,
                    )
                except UploadAdmissionBackpressure:
                    time.sleep(0.01)
            raise AssertionError("fence did not settle during renewal race")

        with ThreadPoolExecutor(max_workers=2) as executor:
            renew_future = executor.submit(renew_during_fence)
            fence_future = executor.submit(fence_during_renewal)
            renew_outcome = renew_future.result(timeout=15)
            fence_result = fence_future.result(timeout=15)

        self.assertIn(
            renew_outcome,
            ("renewed_during_race", "rejected_after_fence"),
        )
        self.assertEqual(fence_result["fence_epoch"], 1)
        self.assertTrue(fence_result["created"])

        # Irrespective of which transaction won the initial race, no stale
        # owner operation may renew or complete after the fence is committed.
        with self.assertRaises(UploadAdmissionConflict):
            coordinator.renew(reservation)
        with self.assertRaises(UploadAdmissionConflict):
            coordinator.complete(reservation, outcome="RELEASED")
        self.assertEqual(coordinator.get_state(request_id), "RESERVED")
        coordinator.release_connection(reservation)


    def test_upload_admission_renewal_racing_with_expiry_preserves_live_owner(self):
        job_id, ingestion_id = self._create_tenant_ingestion(
            "tenant-renew-expiry-race", "renew"
        )
        reconciled = []

        def reconcile(snapshot):
            reconciled.append(snapshot["request_id"])
            return "CLEANED"

        coordinator, _acquired, _released = self._upload_admission_coordinator(
            worker_id="integration-renew-expiry-worker",
            boot_id="integration-renew-expiry-boot",
            process_identity_reader=read_process_identity,
            reconcile_object=reconcile,
        )
        request_id = coordinator.enqueue(
            ingestion_id,
            job_id,
            "tenant-renew-expiry-race",
            str(uuid4()),
            "s3://video-test/{}/renew-expiry-race".format(ingestion_id),
            5,
        )
        reservation = coordinator.try_reserve(request_id)
        self.assertIsNotNone(reservation)
        with self.sessions.begin() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).with_for_update().one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

        expired_candidate_observed = threading.Event()
        observed_request_ids = []
        original_owner_process_is_terminal = coordinator._owner_process_is_terminal

        def observe_expired_candidate(row):
            observed_request_ids.append(row.id)
            expired_candidate_observed.set()
            return original_owner_process_is_terminal(row)

        # Instrument the actual reaper decision point. The event is set only
        # after the expired row has been selected, without pausing the reaper
        # while it owns the scheduler lock needed by renewal.
        coordinator._owner_process_is_terminal = observe_expired_candidate

        def renew_after_scheduler_contention():
            deadline = time.monotonic() + 5
            while True:
                try:
                    return coordinator.renew(reservation)
                except UploadAdmissionBackpressure:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)

        def reap_expired_owner():
            deadline = time.monotonic() + 5
            while True:
                try:
                    return coordinator.reap_terminal()
                except UploadAdmissionBackpressure:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)

        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                reaper = executor.submit(reap_expired_owner)
                self.assertTrue(
                    expired_candidate_observed.wait(timeout=5),
                    "reaper must observe the expired reservation before renewal starts",
                )
                renewal = executor.submit(renew_after_scheduler_contention)
                reaped = reaper.result(timeout=10)
                renewed_until = renewal.result(timeout=10)

            self.assertIn(request_id, observed_request_ids)
            self.assertEqual(reaped, 0)
            self.assertGreater(renewed_until, datetime.now(timezone.utc))
            self.assertEqual(coordinator.get_state(request_id), "RESERVED")
            self.assertEqual(reconciled, [])
        finally:
            coordinator._owner_process_is_terminal = original_owner_process_is_terminal
            coordinator.release_connection(reservation)
            if coordinator.get_state(request_id) == "RESERVED":
                coordinator.complete(reservation)

    def test_upload_admission_retains_capacity_after_session_loss_during_upload(self):
        _job_id, ingestion_id = self._create_tenant_ingestion(
            "tenant-session-loss", "upload"
        )
        next_job_id, next_ingestion_id = self._create_tenant_ingestion(
            "tenant-session-loss-next", "next"
        )
        # This test uses a one-slot coordinator against a database shared by
        # the full integration class. Remove only stale scheduler request/cursor
        # rows so a previous test cannot consume the slot; keep fence audit
        # records and the real distributed slot callbacks intact.
        with self.sessions.begin() as session:
            session.execute(delete(UploadAdmissionRequestRecord))
            session.execute(delete(UploadAdmissionTenantCursorRecord))

        namespace_inode = os.stat("/proc/self/ns/pid").st_ino
        def process_identity_reader(pid):
            return {
                "pid": pid,
                "start_ticks": 12345,
                "pid_namespace_inode": namespace_inode,
                "current_pid_namespace_inode": namespace_inode,
                "state": "S",
            }

        coordinator = UploadAdmissionCoordinator(
            self.sessions,
            self.service._acquire_distributed_upload_slot,
            self.service._release_distributed_upload_slot,
            worker_id="integration-host",
            boot_id="integration-boot",
            max_concurrent_uploads=1,
            max_concurrent_uploads_per_tenant=1,
            max_queued_uploads=10,
            max_queued_uploads_per_tenant=5,
            lease_ttl_seconds=60,
            discovery_tenants=16,
            process_identity_reader=process_identity_reader,
            reconcile_object=self.service._reconcile_upload_admission_object,
        )
        self.service._upload_admission = coordinator
        upload_started = threading.Event()
        release_upload = threading.Event()
        captured = {}
        original_put = self.store.put_bytes_for_ingestion
        original_wait = coordinator.wait_for_reservation

        def block_object_store_put(payload, *args, **kwargs):
            upload_started.set()
            if not release_upload.wait(timeout=10):
                raise RuntimeError("object-store test gate timed out")
            return original_put(payload, *args, **kwargs)

        def capture_reservation(request_id, timeout_seconds):
            reservation = original_wait(request_id, timeout_seconds)
            captured["reservation"] = reservation
            return reservation

        self.store.put_bytes_for_ingestion = block_object_store_put
        coordinator.wait_for_reservation = capture_reservation
        payload = b"12345678"
        chunk_id = str(uuid4())
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                upload = executor.submit(
                    self.service.accept_chunk,
                    ingestion_id,
                    chunk_id,
                    0,
                    0,
                    payload,
                    hashlib.sha256(payload).hexdigest(),
                )
                self.assertTrue(upload_started.wait(timeout=10))
                reservation = captured["reservation"]
                self.assertIsNotNone(reservation)
                self.assertIsNotNone(reservation["slot"])
                request_id = reservation["request_id"]

                # Simulate the advisory-lock database session disappearing while
                # object-store I/O is still in flight.
                reservation["slot"]["connection"].invalidate()
                self.assertEqual(coordinator.get_state(request_id), "RESERVED")

                queued_request = coordinator.enqueue(
                    next_ingestion_id,
                    next_job_id,
                    "tenant-session-loss-next",
                    str(uuid4()),
                    "s3://video-test/{}/queued-during-session-loss".format(
                        next_ingestion_id
                    ),
                    30,
                )
                self.assertIsNone(coordinator.try_reserve(queued_request))
                self.assertEqual(coordinator.get_state(queued_request), "QUEUED")

                release_upload.set()
                result = upload.result(timeout=30)
                self.assertTrue(result["accepted"])
                self.assertEqual(coordinator.get_state(request_id), "RELEASED")

                next_reservation = coordinator.try_reserve(queued_request)
                self.assertIsNotNone(next_reservation)
                coordinator.release_connection(next_reservation)
                coordinator.complete(next_reservation)
                self.assertEqual(
                    coordinator.get_state(queued_request), "RELEASED"
                )
        finally:
            release_upload.set()
            self.store.put_bytes_for_ingestion = original_put


    def test_upload_admission_reaps_worker_killed_before_object_store_put(self):
        _job_id, ingestion_id = self._create_tenant_ingestion(
            "tenant-worker-dies-during-upload", "upload"
        )
        worker_id = "integration-worker-dies-during-upload"
        boot_id = "integration-boot-dies-during-upload"
        reconciled = []

        def reconcile(snapshot):
            reconciled.append(snapshot["request_id"])
            return self.service._reconcile_upload_admission_object(snapshot)

        coordinator = UploadAdmissionCoordinator(
            self.sessions,
            self.service._acquire_distributed_upload_slot,
            self.service._release_distributed_upload_slot,
            worker_id=worker_id,
            boot_id=boot_id,
            max_concurrent_uploads=1,
            max_concurrent_uploads_per_tenant=1,
            max_queued_uploads=10,
            max_queued_uploads_per_tenant=5,
            lease_ttl_seconds=60,
            discovery_tenants=16,
            process_identity_reader=read_process_identity,
            reconcile_object=reconcile,
        )
        self.service._upload_admission = coordinator

        # Match the request/cursor isolation used by the coordinator helper;
        # retain fence audit records and the real distributed slot callbacks.
        with self.sessions.begin() as session:
            session.execute(delete(UploadAdmissionRequestRecord))
            session.execute(delete(UploadAdmissionTenantCursorRecord))

        context = multiprocessing.get_context("spawn")
        result_queue = context.Queue()
        chunk_id = str(uuid4())
        worker = context.Process(
            target=_accept_chunk_blocked_upload_process,
            args=(
                self.engine.url.render_as_string(hide_password=False),
                self.s3.meta.endpoint_url,
                self.bucket,
                ingestion_id,
                chunk_id,
                worker_id,
                boot_id,
                result_queue,
            ),
        )
        worker_started = False
        try:
            worker.start()
            worker_started = True
            kind, worker_pid = result_queue.get(timeout=30)
            self.assertEqual(kind, "upload_started")
            self.assertEqual(worker_pid, worker.pid)

            with self.sessions.begin() as session:
                row = session.query(UploadAdmissionRequestRecord).filter_by(
                    ingestion_id=ingestion_id
                ).with_for_update().one()
                request_id = row.id
                self.assertEqual(row.state, "RESERVED")
                self.assertEqual(row.process_pid, worker_pid)
                row.lease_expires_at = datetime.now(timezone.utc) - timedelta(
                    seconds=1
                )

            # Lease expiry alone must not reclaim a live process held at the pre-put boundary.
            self.assertEqual(coordinator.reap_terminal(), 0)
            self.assertEqual(coordinator.get_state(request_id), "RESERVED")

            worker.terminate()
            worker.join(timeout=10)
            self.assertFalse(worker.is_alive())
            self.assertEqual(coordinator.reap_terminal(), 1)
            self.assertEqual(coordinator.get_state(request_id), "EXPIRED")
            self.assertIn(request_id, reconciled)

            with self.sessions() as session:
                self.assertEqual(
                    session.query(IngestionChunkRecord)
                    .filter_by(ingestion_id=ingestion_id)
                    .count(),
                    0,
                )
        finally:
            if worker_started and worker.is_alive():
                worker.terminate()
                worker.join(timeout=5)
                if worker.is_alive():
                    worker.kill()
                    worker.join(timeout=5)
            if worker_started:
                worker.join(timeout=5)
            result_queue.close()
            result_queue.join_thread()

    def test_upload_admission_reaps_worker_killed_inside_s3_put_object_call(self):
        _job_id, ingestion_id = self._create_tenant_ingestion(
            "tenant-worker-dies-inside-s3-put", "s3-put"
        )
        worker_id = "integration-worker-dies-inside-s3-put"
        boot_id = "integration-boot-dies-inside-s3-put"
        reconciled = []

        def reconcile(snapshot):
            reconciled.append(snapshot["request_id"])
            return self.service._reconcile_upload_admission_object(snapshot)

        coordinator = UploadAdmissionCoordinator(
            self.sessions,
            self.service._acquire_distributed_upload_slot,
            self.service._release_distributed_upload_slot,
            worker_id=worker_id,
            boot_id=boot_id,
            max_concurrent_uploads=1,
            max_concurrent_uploads_per_tenant=1,
            max_queued_uploads=10,
            max_queued_uploads_per_tenant=5,
            lease_ttl_seconds=60,
            discovery_tenants=16,
            process_identity_reader=read_process_identity,
            reconcile_object=reconcile,
        )
        self.service._upload_admission = coordinator

        with self.sessions.begin() as session:
            session.execute(delete(UploadAdmissionRequestRecord))
            session.execute(delete(UploadAdmissionTenantCursorRecord))

        context = multiprocessing.get_context("spawn")
        result_queue = context.Queue()
        chunk_id = str(uuid4())
        worker = context.Process(
            target=_accept_chunk_blocked_upload_process,
            args=(
                self.engine.url.render_as_string(hide_password=False),
                self.s3.meta.endpoint_url,
                self.bucket,
                ingestion_id,
                chunk_id,
                worker_id,
                boot_id,
                result_queue,
                "client_put",
            ),
        )
        worker_started = False
        try:
            worker.start()
            worker_started = True
            kind, worker_pid = result_queue.get(timeout=30)
            self.assertEqual(kind, "put_object_started")
            self.assertEqual(worker_pid, worker.pid)

            with self.sessions.begin() as session:
                row = session.query(UploadAdmissionRequestRecord).filter_by(
                    ingestion_id=ingestion_id
                ).with_for_update().one()
                request_id = row.id
                self.assertEqual(row.state, "RESERVED")
                self.assertEqual(row.process_pid, worker_pid)
                row.lease_expires_at = datetime.now(timezone.utc) - timedelta(
                    seconds=1
                )

            # The worker is inside the S3 client's put_object call. Expiry alone
            # cannot release its slot while that exact process is still alive.
            self.assertEqual(coordinator.reap_terminal(), 0)
            self.assertEqual(coordinator.get_state(request_id), "RESERVED")

            worker.terminate()
            worker.join(timeout=10)
            self.assertFalse(worker.is_alive())
            self.assertEqual(coordinator.reap_terminal(), 1)
            self.assertEqual(coordinator.get_state(request_id), "EXPIRED")
            self.assertIn(request_id, reconciled)

            with self.sessions() as session:
                self.assertEqual(
                    session.query(IngestionChunkRecord)
                    .filter_by(ingestion_id=ingestion_id)
                    .count(),
                    0,
                )
        finally:
            if worker_started and worker.is_alive():
                worker.terminate()
                worker.join(timeout=5)
                if worker.is_alive():
                    worker.kill()
                    worker.join(timeout=5)
            if worker_started:
                worker.join(timeout=5)
            result_queue.close()
            result_queue.join_thread()

    def test_upload_admission_reclaims_reservation_after_worker_process_death(self):
        tenant = "tenant-worker-death"
        job_id, ingestion_id = self._create_tenant_ingestion(tenant, "death")
        reconciled = []
        coordinator, _acquired, _released = self._upload_admission_coordinator(
            reconcile_object=lambda snapshot: (
                reconciled.append(snapshot["request_id"]) or "CLEANED"
            ),
            process_identity_reader=read_process_identity,
        )
        request_id = coordinator.enqueue(
            ingestion_id,
            job_id,
            tenant,
            str(uuid4()),
            "s3://video-test/{}/worker-death".format(ingestion_id),
            30,
        )
        context = multiprocessing.get_context("spawn")
        result_queue = context.Queue()
        process = context.Process(
            target=_reserve_upload_admission_and_hold_process,
            args=(
                self.engine.url.render_as_string(hide_password=False),
                request_id,
                "integration-host",
                "integration-boot",
                result_queue,
            ),
        )
        process.start()
        try:
            kind, reserved_id, worker_pid, reservation = result_queue.get(timeout=30)
            self.assertEqual(kind, "reserved")
            self.assertEqual(reserved_id, request_id)
            with self.sessions.begin() as session:
                row = session.get(UploadAdmissionRequestRecord, request_id)
                self.assertEqual(row.process_pid, worker_pid)
                row.lease_expires_at = (
                    datetime.now(timezone.utc) - timedelta(seconds=1)
                )

            # Lease expiry alone must not reclaim a still-live local process.
            self.assertEqual(coordinator.reap_terminal(), 0)
            self.assertEqual(coordinator.get_state(request_id), "RESERVED")

            process.terminate()
            process.join(timeout=10)
            self.assertFalse(process.is_alive())

            # The exact owner PID is now terminal in the same host boot epoch.
            self.assertEqual(coordinator.reap_terminal(), 1)
            self.assertEqual(coordinator.get_state(request_id), "EXPIRED")
            self.assertIn(request_id, reconciled)
            # A late renewal carrying the former owner's token cannot revive
            # a reservation after the reaper has terminalized it.
            with self.assertRaises(UploadAdmissionConflict):
                coordinator.renew(reservation)
            with self.sessions() as session:
                row = session.get(UploadAdmissionRequestRecord, request_id)
                self.assertIsNone(row.worker_id)
                self.assertIsNone(row.boot_id)
                self.assertEqual(row.reconciliation_result, "CLEANED")
        finally:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)

    def test_upload_admission_fairness_and_capacity_across_independent_processes(self):
        tenant_requests = {}
        coordinator, _acquired, _released = self._upload_admission_coordinator(
            max_concurrent=1,
            max_per_tenant=1,
            max_queued=10,
            max_queued_per_tenant=5,
        )
        for tenant in ("tenant-process-a", "tenant-process-b", "tenant-process-c"):
            job_id, ingestion_id = self._create_tenant_ingestion(tenant, tenant[-1])
            tenant_requests[tenant] = []
            for index in range(2):
                request_id = coordinator.enqueue(
                    ingestion_id,
                    job_id,
                    tenant,
                    str(uuid4()),
                    "s3://video-test/{}/process-{}".format(ingestion_id, index),
                    30,
                )
                tenant_requests[tenant].append(request_id)

        request_ids = [
            request_id
            for requests in tenant_requests.values()
            for request_id in requests
        ]
        context = multiprocessing.get_context("spawn")
        result_queue = context.Queue()
        database_url = self.engine.url.render_as_string(hide_password=False)
        processes = [
            context.Process(
                target=_reserve_upload_admission_in_process,
                args=(
                    database_url,
                    request_id,
                    "integration-host",
                    "integration-boot",
                    result_queue,
                ),
            )
            for request_id in request_ids
        ]
        started_processes = []
        completed = set()
        acquired = set()
        errors = []
        try:
            for process in processes:
                process.start()
                started_processes.append(process)

            while len(completed) < len(request_ids):
                try:
                    message = result_queue.get(timeout=30)
                except Empty:
                    errors.append("timed out waiting for independent admission workers")
                    break
                kind, request_id, tenant_id, _pid = message
                if kind == "acquired":
                    acquired.add(request_id)
                elif kind == "error":
                    errors.append("{}: {}".format(request_id, tenant_id))
                    completed.add(request_id)
                elif kind == "done":
                    completed.add(request_id)
        finally:
            # Join successful workers first; terminate and then kill only workers
            # that fail to exit, so a failed assertion cannot leak child processes.
            for process in started_processes:
                process.join(timeout=10)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=5)
                if process.is_alive():
                    errors.append("independent admission worker could not be stopped")
                elif process.exitcode not in (0, None):
                    errors.append(
                        "independent admission worker exited {}".format(
                            process.exitcode
                        )
                    )
            result_queue.close()
            result_queue.join_thread()

        self.assertEqual(errors, [])
        self.assertEqual(acquired, set(request_ids))

        with self.sessions() as session:
            rows = (
                session.query(UploadAdmissionRequestRecord)
                .filter(UploadAdmissionRequestRecord.id.in_(request_ids))
                .order_by(
                    UploadAdmissionRequestRecord.reserved_at.asc(),
                    UploadAdmissionRequestRecord.id.asc(),
                )
                .all()
            )
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(row.state == "RELEASED" for row in rows))
        self.assertTrue(all(row.reserved_at is not None for row in rows))
        self.assertTrue(all(row.released_at is not None for row in rows))

        admitted_tenants = [row.tenant_id for row in rows]
        self.assertEqual(len(set(admitted_tenants[:3])), 3)
        self.assertEqual(len(set(admitted_tenants[3:])), 3)
        for index in range(len(rows) - 1):
            previous = rows[index]
            following = rows[index + 1]
            self.assertLessEqual(previous.released_at, following.reserved_at)

    def test_durable_upload_admission_rotates_tenant_heads_and_counts_reservations(self):
        job_a, ingestion_a = self._create_tenant_ingestion("tenant-a", "a")
        job_b, ingestion_b = self._create_tenant_ingestion("tenant-b", "b")
        coordinator, acquired, released = self._upload_admission_coordinator(
            max_concurrent=1,
            max_per_tenant=1,
        )
        chunk_a = str(uuid4())
        chunk_b = str(uuid4())
        request_a = coordinator.enqueue(
            ingestion_a, job_a, "tenant-a", chunk_a,
            "s3://video-test/" + ingestion_a + "/chunk-a", 5,
        )
        request_b = coordinator.enqueue(
            ingestion_b, job_b, "tenant-b", chunk_b,
            "s3://video-test/" + ingestion_b + "/chunk-b", 5,
        )

        self.assertIsNone(coordinator.try_reserve(request_b))
        reservation_a = coordinator.try_reserve(request_a)
        self.assertIsNotNone(reservation_a)
        self.assertEqual(reservation_a["tenant_key"], "tenant:tenant-a")
        self.assertIsNone(coordinator.try_reserve(request_b))

        coordinator.release_connection(reservation_a)
        self.assertEqual(released, ["tenant-a"])
        coordinator.complete(reservation_a, outcome="RELEASED")
        reservation_b = coordinator.try_reserve(request_b)
        self.assertIsNotNone(reservation_b)
        self.assertEqual(reservation_b["tenant_key"], "tenant:tenant-b")
        coordinator.release_connection(reservation_b)
        coordinator.complete(reservation_b, outcome="RELEASED")
        self.assertEqual(acquired, ["tenant-a", "tenant-b"])

    def test_durable_upload_admission_bounds_queue_and_fences_stale_tokens(self):
        job_id, ingestion_id = self._create_tenant_ingestion("tenant-cap", "a")
        coordinator, acquired, released = self._upload_admission_coordinator(
            max_concurrent=1,
            max_per_tenant=1,
            max_queued=4,
            max_queued_per_tenant=1,
        )
        chunk_id = str(uuid4())
        request_id = coordinator.enqueue(
            ingestion_id, job_id, "tenant-cap", chunk_id,
            "s3://video-test/" + ingestion_id + "/chunk", 5,
        )
        self.assertEqual(
            coordinator.enqueue(
                ingestion_id, job_id, "tenant-cap", chunk_id,
                "s3://video-test/" + ingestion_id + "/chunk", 5,
            ),
            request_id,
        )
        with self.assertRaises(UploadAdmissionBackpressure):
            coordinator.enqueue(
                ingestion_id, job_id, "tenant-cap", str(uuid4()),
                "s3://video-test/" + ingestion_id + "/other", 5,
            )

        reservation = coordinator.try_reserve(request_id)
        self.assertIsNotNone(reservation)
        stale = dict(reservation)
        stale["lease_token_sha256"] = "0" * 64
        with self.assertRaises(UploadAdmissionConflict):
            coordinator.complete(stale, outcome="RELEASED")
        renewed_until = coordinator.renew(reservation)
        self.assertIsNotNone(renewed_until)
        coordinator.release_connection(reservation)
        coordinator.complete(
            reservation,
            outcome="RECONCILE_REQUIRED",
            error_code="object_cleanup_pending",
        )
        with self.sessions() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).one()
            self.assertEqual(row.state, "RECONCILE_REQUIRED")
            self.assertIsNotNone(row.lease_token_sha256)
            self.assertIsNotNone(row.lease_expires_at)
        coordinator.complete(reservation, outcome="EXPIRED")
        with self.sessions() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).one()
            self.assertEqual(row.state, "EXPIRED")
            self.assertIsNone(row.lease_token_sha256)
            self.assertIsNone(row.lease_expires_at)



    def test_saturated_tenant_head_does_not_block_another_tenant(self):
        job_a, ingestion_a = self._create_tenant_ingestion("tenant-saturated", "a")
        job_b, ingestion_b = self._create_tenant_ingestion("tenant-available", "b")
        coordinator, _acquired, _released = self._upload_admission_coordinator(
            max_concurrent=2,
            max_per_tenant=1,
            discovery_tenants=1,
        )
        request_a1 = coordinator.enqueue(
            ingestion_a, job_a, "tenant-saturated", str(uuid4()),
            "s3://video-test/" + ingestion_a + "/chunk-a1", 5,
        )
        reservation_a1 = coordinator.try_reserve(request_a1)
        self.assertIsNotNone(reservation_a1)

        request_a2 = coordinator.enqueue(
            ingestion_a, job_a, "tenant-saturated", str(uuid4()),
            "s3://video-test/" + ingestion_a + "/chunk-a2", 5,
        )
        request_b1 = coordinator.enqueue(
            ingestion_b, job_b, "tenant-available", str(uuid4()),
            "s3://video-test/" + ingestion_b + "/chunk-b1", 5,
        )
        reservation_b1 = coordinator.try_reserve(request_b1)
        self.assertIsNotNone(reservation_b1)
        coordinator.release_connection(reservation_b1)
        coordinator.complete(reservation_b1, outcome="RELEASED")

        request_b2 = coordinator.enqueue(
            ingestion_b, job_b, "tenant-available", str(uuid4()),
            "s3://video-test/" + ingestion_b + "/chunk-b2", 5,
        )
        self.assertIsNone(coordinator.try_reserve(request_a2))
        reservation_b2 = coordinator.try_reserve(request_b2)
        self.assertIsNotNone(reservation_b2)
        self.assertEqual(reservation_b2["tenant_key"], "tenant:tenant-available")

        coordinator.release_connection(reservation_a1)
        coordinator.complete(reservation_a1, outcome="RELEASED")
        coordinator.release_connection(reservation_b2)
        coordinator.complete(reservation_b2, outcome="RELEASED")
        reservation_a2 = coordinator.try_reserve(request_a2)
        self.assertIsNotNone(reservation_a2)
        coordinator.release_connection(reservation_a2)
        coordinator.complete(reservation_a2, outcome="RELEASED")

    def test_upload_admission_reaper_claims_finished_upload_exclusively(self):
        job_id, ingestion_id = self._create_tenant_ingestion("tenant-reaper", "a")
        reconciled = []
        holder = {"calls": 0}
        coordinator = None

        def reconcile(snapshot):
            holder["calls"] += 1
            self.assertEqual(coordinator.reap_terminal(), 0)
            if holder["calls"] == 1:
                raise RuntimeError("simulated transient reconciliation failure")
            reconciled.append(snapshot["request_id"])
            return "CLEANED"

        coordinator, acquired, released = self._upload_admission_coordinator(
            reconcile_object=reconcile,
        )
        request_id = coordinator.enqueue(
            ingestion_id, job_id, "tenant-reaper", str(uuid4()),
            "s3://video-test/" + ingestion_id + "/reaper-chunk", 5,
        )
        reservation = coordinator.try_reserve(request_id)
        self.assertIsNotNone(reservation)
        coordinator.release_connection(reservation)

        with self.sessions.begin() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).with_for_update().one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

        # An expired lease is not proof that the synchronous object upload stopped.
        self.assertEqual(coordinator.reap_terminal(), 0)
        self.assertEqual(coordinator.get_state(request_id), "RESERVED")

        coordinator.complete(
            reservation,
            outcome="RECONCILE_REQUIRED",
            error_code="object_cleanup_pending",
        )
        # The finished upload is now eligible, but the reaper claims it before
        # calling external cleanup; a nested reaper cannot acquire the same claim.
        self.assertEqual(coordinator.reap_terminal(), 0)
        self.assertEqual(coordinator.reap_terminal(), 0)
        self.assertEqual(holder["calls"], 1)
        self.assertEqual(coordinator.get_state(request_id), "RECONCILE_REQUIRED")

        # A failed callback is no longer in flight. Its backoff expires before
        # the same process can safely retry the row.
        with self.sessions.begin() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).with_for_update().one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.assertEqual(coordinator.reap_terminal(), 1)
        self.assertEqual(holder["calls"], 2)
        self.assertEqual(reconciled, [request_id])
        self.assertEqual(coordinator.get_state(request_id), "EXPIRED")


    def test_upload_admission_reaper_requires_terminal_owner_or_finished_upload(self):
        job_id, ingestion_id = self._create_tenant_ingestion("tenant-reaper", "a")
        reconciled = []
        coordinator, acquired, released = self._upload_admission_coordinator(
            reconcile_object=lambda snapshot: (
                reconciled.append(snapshot["request_id"]) or "CLEANED"
            ),
        )
        request_id = coordinator.enqueue(
            ingestion_id, job_id, "tenant-reaper", str(uuid4()),
            "s3://video-test/" + ingestion_id + "/reaper-chunk", 5,
        )
        reservation = coordinator.try_reserve(request_id)
        self.assertIsNotNone(reservation)
        coordinator.release_connection(reservation)

        with self.sessions.begin() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).with_for_update().one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

        # An expired lease is not proof that the synchronous object upload stopped.
        self.assertEqual(coordinator.reap_terminal(), 0)
        self.assertEqual(coordinator.get_state(request_id), "RESERVED")

        # Once the upload call has returned and cleanup is uncertain, the durable
        # row records that fact; the reaper can now safely retry object reconciliation.
        coordinator.complete(
            reservation,
            outcome="RECONCILE_REQUIRED",
            error_code="object_cleanup_pending",
        )
        self.assertEqual(coordinator.reap_terminal(), 1)
        self.assertEqual(reconciled, [request_id])
        self.assertEqual(coordinator.get_state(request_id), "EXPIRED")


    def test_upload_admission_reaper_advances_past_live_owner(self):
        job_a, ingestion_a = self._create_tenant_ingestion("tenant-reaper-live", "a")
        job_b, ingestion_b = self._create_tenant_ingestion("tenant-reaper-dead", "b")
        reconciled = []
        coordinator, acquired, released = self._upload_admission_coordinator(
            max_concurrent=2,
            max_per_tenant=2,
            reaper_batch_size=1,
            reconcile_object=lambda snapshot: (
                reconciled.append(snapshot["request_id"]) or "CLEANED"
            ),
        )
        request_a = coordinator.enqueue(
            ingestion_a, job_a, "tenant-reaper-live", str(uuid4()),
            "s3://video-test/" + ingestion_a + "/live-chunk", 5,
        )
        reservation_a = coordinator.try_reserve(request_a)
        self.assertIsNotNone(reservation_a)
        request_b = coordinator.enqueue(
            ingestion_b, job_b, "tenant-reaper-dead", str(uuid4()),
            "s3://video-test/" + ingestion_b + "/dead-chunk", 5,
        )
        reservation_b = coordinator.try_reserve(request_b)
        self.assertIsNotNone(reservation_b)
        coordinator.release_connection(reservation_a)
        coordinator.release_connection(reservation_b)

        now = datetime.now(timezone.utc)
        with self.sessions.begin() as session:
            row_a = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_a
            ).with_for_update().one()
            row_b = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_b
            ).with_for_update().one()
            row_a.lease_expires_at = now - timedelta(seconds=10)
            row_b.lease_expires_at = now - timedelta(seconds=5)
            row_b.process_start_ticks = 99999

        # The first bounded scan sees the live owner and advances its cursor.
        self.assertEqual(coordinator.reap_terminal(), 0)
        self.assertEqual(coordinator.get_state(request_a), "RESERVED")
        # The next scan reaches B instead of selecting A forever.
        self.assertEqual(coordinator.reap_terminal(), 1)
        self.assertEqual(coordinator.get_state(request_b), "EXPIRED")
        self.assertEqual(reconciled, [request_b])

    def test_upload_admission_reaper_wraps_scan_after_retry_moves_lease(self):
        job_a, ingestion_a = self._create_tenant_ingestion("tenant-wrap-a", "a")
        job_b, ingestion_b = self._create_tenant_ingestion("tenant-wrap-b", "b")
        holder = {"request_b": None, "b_calls": 0, "a_calls": 0}

        def reconcile(snapshot):
            if snapshot["request_id"] == holder["request_b"]:
                holder["b_calls"] += 1
                return "INCOMPLETE"
            holder["a_calls"] += 1
            return "CLEANED"

        coordinator, _acquired, _released = self._upload_admission_coordinator(
            max_concurrent=2,
            max_per_tenant=2,
            reaper_batch_size=1,
            reconcile_object=reconcile,
        )
        request_a = coordinator.enqueue(
            ingestion_a, job_a, "tenant-wrap-a", str(uuid4()),
            "s3://video-test/" + ingestion_a + "/wrap-a", 5,
        )
        reservation_a = coordinator.try_reserve(request_a)
        self.assertIsNotNone(reservation_a)
        request_b = coordinator.enqueue(
            ingestion_b, job_b, "tenant-wrap-b", str(uuid4()),
            "s3://video-test/" + ingestion_b + "/wrap-b", 5,
        )
        holder["request_b"] = request_b
        reservation_b = coordinator.try_reserve(request_b)
        self.assertIsNotNone(reservation_b)
        coordinator.release_connection(reservation_a)
        coordinator.release_connection(reservation_b)

        now = datetime.now(timezone.utc)
        with self.sessions.begin() as session:
            row_a = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_a
            ).with_for_update().one()
            row_b = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_b
            ).with_for_update().one()
            row_a.lease_expires_at = now - timedelta(seconds=10)
            row_b.lease_expires_at = now - timedelta(seconds=5)
            row_b.process_start_ticks = 99999
            row_b.upload_finished_at = now

        # A is skipped while its owner is alive; B then fails and moves its
        # lease beyond the fixed scan boundary.
        self.assertEqual(coordinator.reap_terminal(), 0)
        self.assertEqual(coordinator.reap_terminal(), 0)
        self.assertEqual(holder["b_calls"], 1)

        # Once A's owner is terminal and B's backoff has elapsed, a new scan
        # cycle must revisit A instead of repeatedly selecting B.
        with self.sessions.begin() as session:
            row_a = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_a
            ).with_for_update().one()
            row_b = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_b
            ).with_for_update().one()
            row_a.process_start_ticks = 99999
            row_b.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

        self.assertEqual(coordinator.reap_terminal(), 1)
        self.assertEqual(coordinator.get_state(request_a), "EXPIRED")
        self.assertEqual(coordinator.get_state(request_b), "RECONCILE_REQUIRED")
        self.assertEqual(holder["a_calls"], 1)
        self.assertEqual(holder["b_calls"], 1)


    def test_upload_admission_reaper_treats_reused_pid_as_terminal_owner(self):
        job_id, ingestion_id = self._create_tenant_ingestion(
            "tenant-reused-pid", "reused"
        )
        reconciled = []

        def reconcile(snapshot):
            reconciled.append(snapshot["request_id"])
            return "CLEANED"

        coordinator, _acquired, _released = self._upload_admission_coordinator(
            worker_id="integration-reused-pid-worker",
            boot_id="integration-reused-pid-boot",
            reconcile_object=reconcile,
        )
        request_id = coordinator.enqueue(
            ingestion_id,
            job_id,
            "tenant-reused-pid",
            str(uuid4()),
            "s3://video-test/{}/reused-pid".format(ingestion_id),
            5,
        )
        reservation = coordinator.try_reserve(request_id)
        self.assertIsNotNone(reservation)
        coordinator.release_connection(reservation)

        with self.sessions.begin() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).with_for_update().one()
            original_pid = row.process_pid
            original_start_ticks = row.process_start_ticks
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            # Same numeric PID, different start time: the original owner was
            # replaced by a new process and must not retain the old lease.
            row.process_start_ticks = original_start_ticks + 1

        self.assertEqual(original_pid, os.getpid())
        self.assertEqual(coordinator.reap_terminal(), 1)
        self.assertEqual(coordinator.get_state(request_id), "EXPIRED")
        self.assertIn(request_id, reconciled)

    def test_upload_admission_reaper_fails_closed_on_pid_namespace_mismatch(self):
        job_control, ingestion_control = self._create_tenant_ingestion(
            "tenant-namespace-control", "control"
        )
        job_mismatch, ingestion_mismatch = self._create_tenant_ingestion(
            "tenant-namespace-mismatch", "mismatch"
        )
        actual_identity = read_process_identity(os.getpid())
        self.assertIsNotNone(actual_identity)
        namespace_inode = actual_identity["pid_namespace_inode"]
        start_ticks = actual_identity["start_ticks"]
        control_pid = os.getpid() + 100000
        mismatch_pid = os.getpid() + 100001
        fake_identities = {
            control_pid: {
                "pid": control_pid,
                "start_ticks": start_ticks + 1,
                "pid_namespace_inode": namespace_inode,
                "current_pid_namespace_inode": namespace_inode,
                "state": "S",
            },
            mismatch_pid: {
                "pid": mismatch_pid,
                "start_ticks": start_ticks + 1,
                "pid_namespace_inode": namespace_inode,
                "current_pid_namespace_inode": namespace_inode + 1,
                "state": "S",
            },
        }

        def process_identity_reader(pid):
            if pid == os.getpid():
                return actual_identity
            return fake_identities.get(pid)

        reconciled = []

        def reconcile(snapshot):
            reconciled.append(snapshot["request_id"])
            return "CLEANED"

        coordinator, _acquired, _released = self._upload_admission_coordinator(
            worker_id="integration-namespace-worker",
            boot_id="integration-namespace-boot",
            max_concurrent=2,
            max_per_tenant=2,
            process_identity_reader=process_identity_reader,
            reconcile_object=reconcile,
        )
        control_request = coordinator.enqueue(
            ingestion_control,
            job_control,
            "tenant-namespace-control",
            str(uuid4()),
            "s3://video-test/{}/namespace-control".format(ingestion_control),
            5,
        )
        mismatch_request = coordinator.enqueue(
            ingestion_mismatch,
            job_mismatch,
            "tenant-namespace-mismatch",
            str(uuid4()),
            "s3://video-test/{}/namespace-mismatch".format(ingestion_mismatch),
            5,
        )
        control_reservation = coordinator.try_reserve(control_request)
        mismatch_reservation = coordinator.try_reserve(mismatch_request)
        self.assertIsNotNone(control_reservation)
        self.assertIsNotNone(mismatch_reservation)
        coordinator.release_connection(control_reservation)
        coordinator.release_connection(mismatch_reservation)

        with self.sessions.begin() as session:
            control_row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=control_request
            ).with_for_update().one()
            mismatch_row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=mismatch_request
            ).with_for_update().one()
            for row, fake_pid in (
                (control_row, control_pid),
                (mismatch_row, mismatch_pid),
            ):
                # Simulate a reused PID: the observed process start time differs
                # from the original owner recorded in the reservation.
                row.process_pid = fake_pid
                row.process_start_ticks = start_ticks
                row.pid_namespace_inode = namespace_inode
                row.lease_expires_at = datetime.now(timezone.utc) - timedelta(
                    seconds=1
                )

        # Matching namespace plus changed start ticks is terminal evidence;
        # mismatching namespace must override the same terminal-looking evidence.
        for _ in range(3):
            coordinator.reap_terminal()
            if coordinator.get_state(control_request) == "EXPIRED":
                break

        self.assertEqual(coordinator.get_state(control_request), "EXPIRED")
        self.assertEqual(coordinator.get_state(mismatch_request), "RESERVED")
        self.assertIn(control_request, reconciled)
        self.assertNotIn(mismatch_request, reconciled)
        coordinator.complete(mismatch_reservation)

    def test_upload_admission_reaper_claim_preserves_terminal_owner_evidence(self):
        job_id, ingestion_id = self._create_tenant_ingestion("tenant-terminal-evidence", "a")
        calls = {"count": 0}

        def reconcile(_snapshot):
            calls["count"] += 1
            return "INCOMPLETE" if calls["count"] == 1 else "CLEANED"

        coordinator, _acquired, _released = self._upload_admission_coordinator(
            reconcile_object=reconcile,
        )
        request_id = coordinator.enqueue(
            ingestion_id, job_id, "tenant-terminal-evidence", str(uuid4()),
            "s3://video-test/" + ingestion_id + "/terminal-evidence", 5,
        )
        reservation = coordinator.try_reserve(request_id)
        self.assertIsNotNone(reservation)
        coordinator.release_connection(reservation)

        with self.sessions.begin() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).with_for_update().one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            row.process_start_ticks = 99999

        self.assertEqual(coordinator.reap_terminal(), 0)
        with self.sessions() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).one()
            self.assertIsNotNone(row.upload_finished_at)
            self.assertEqual(row.last_error, "reconciliation_incomplete")

        with self.sessions.begin() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).with_for_update().one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

        self.assertEqual(coordinator.reap_terminal(), 1)
        self.assertEqual(coordinator.get_state(request_id), "EXPIRED")
        self.assertEqual(calls["count"], 2)

    def test_upload_admission_reaper_finalizes_persisted_result_after_retryable_failure(self):
        job_id, ingestion_id = self._create_tenant_ingestion("tenant-finalize-retry", "a")
        callback_calls = {"count": 0}

        def reconcile(_snapshot):
            callback_calls["count"] += 1
            return "CLEANED"

        coordinator, _acquired, _released = self._upload_admission_coordinator(
            reconcile_object=reconcile,
        )
        request_id = coordinator.enqueue(
            ingestion_id, job_id, "tenant-finalize-retry", str(uuid4()),
            "s3://video-test/" + ingestion_id + "/finalize-retry", 5,
        )
        reservation = coordinator.try_reserve(request_id)
        self.assertIsNotNone(reservation)
        coordinator.release_connection(reservation)
        with self.sessions.begin() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).with_for_update().one()
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            row.process_start_ticks = 99999

        original_finalize = coordinator._finalize_reconciliation
        fail_once = {"value": True}

        def finalize_once(snapshot, outcome):
            if fail_once["value"]:
                fail_once["value"] = False
                raise RuntimeError("simulated transient finalization failure")
            return original_finalize(snapshot, outcome)

        coordinator._finalize_reconciliation = finalize_once
        self.assertEqual(coordinator.reap_terminal(), 0)
        with self.sessions() as session:
            row = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_id
            ).one()
            self.assertEqual(row.state, "RECONCILE_REQUIRED")
            self.assertEqual(row.reconciliation_result, "CLEANED")
            self.assertIsNotNone(row.reconciliation_result_at)

        recovery, _acquired, _released = self._upload_admission_coordinator(
            reconcile_object=lambda _snapshot: self.fail(
                "persisted reconciliation results must finalize without rerunning cleanup"
            ),
            clear_existing=False,
        )
        self.assertEqual(recovery.reap_terminal(), 1)
        self.assertEqual(recovery.get_state(request_id), "EXPIRED")
        self.assertEqual(callback_calls["count"], 1)

    def test_upload_admission_reaper_does_not_preclaim_unstarted_batch_rows(self):
        job_a, ingestion_a = self._create_tenant_ingestion("tenant-preclaim-a", "a")
        job_b, ingestion_b = self._create_tenant_ingestion("tenant-preclaim-b", "b")
        holder = {"request_a": None, "calls": []}

        def reconcile(snapshot):
            holder["calls"].append(snapshot["request_id"])
            if snapshot["request_id"] == holder["request_a"]:
                raise RuntimeError("simulated first callback failure")
            return "CLEANED"

        coordinator, _acquired, _released = self._upload_admission_coordinator(
            max_concurrent=2,
            max_per_tenant=2,
            reaper_batch_size=2,
            reconcile_object=reconcile,
        )
        request_a = coordinator.enqueue(
            ingestion_a, job_a, "tenant-preclaim-a", str(uuid4()),
            "s3://video-test/" + ingestion_a + "/preclaim-a", 5,
        )
        holder["request_a"] = request_a
        reservation_a = coordinator.try_reserve(request_a)
        self.assertIsNotNone(reservation_a)
        request_b = coordinator.enqueue(
            ingestion_b, job_b, "tenant-preclaim-b", str(uuid4()),
            "s3://video-test/" + ingestion_b + "/preclaim-b", 5,
        )
        reservation_b = coordinator.try_reserve(request_b)
        self.assertIsNotNone(reservation_b)
        coordinator.release_connection(reservation_a)
        coordinator.release_connection(reservation_b)

        now = datetime.now(timezone.utc)
        with self.sessions.begin() as session:
            row_a = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_a
            ).with_for_update().one()
            row_b = session.query(UploadAdmissionRequestRecord).filter_by(
                id=request_b
            ).with_for_update().one()
            row_a.lease_expires_at = now - timedelta(seconds=10)
            row_b.lease_expires_at = now - timedelta(seconds=5)
            row_a.process_start_ticks = 99999
            row_b.process_start_ticks = 99999

        original_set_error = coordinator._set_reconcile_error
        fail_set_once = {"value": True}

        def set_error_once(snapshot, error_code):
            if snapshot["request_id"] == request_a and fail_set_once["value"]:
                fail_set_once["value"] = False
                raise RuntimeError("simulated error-persistence failure")
            return original_set_error(snapshot, error_code)

        coordinator._set_reconcile_error = set_error_once
        self.assertEqual(coordinator.reap_terminal(), 0)
        self.assertEqual(coordinator.get_state(request_b), "RESERVED")

        self.assertEqual(coordinator.reap_terminal(), 1)
        self.assertEqual(coordinator.get_state(request_a), "RECONCILE_REQUIRED")
        self.assertEqual(coordinator.get_state(request_b), "EXPIRED")
        self.assertEqual(holder["calls"], [request_a, request_b])

    def test_accept_chunk_skips_reaper_when_scheduler_is_contended(self):
        job_id, ingestion_id = self._create_tenant_ingestion("tenant-reaper-contention", "a")
        coordinator, _acquired, _released = self._upload_admission_coordinator(
            reconcile_object=lambda _snapshot: "CLEANED",
        )
        original_lock = coordinator._scheduler_lock
        lock_calls = {"count": 0}

        def contend_once(session):
            if lock_calls["count"] == 0:
                lock_calls["count"] += 1
                raise UploadAdmissionBackpressure("simulated scheduler contention")
            return original_lock(session)

        coordinator._scheduler_lock = contend_once
        self.service._upload_admission = coordinator
        payload = b"12345678"
        result = self.service.accept_chunk(
            ingestion_id,
            str(uuid4()),
            0,
            0,
            payload,
            hashlib.sha256(payload).hexdigest(),
        )
        self.assertTrue(result["accepted"])
        self.assertEqual(lock_calls["count"], 1)

    def test_accept_chunk_persists_admission_before_upload_and_releases_after_commit(self):
        job_id, ingestion_id = self._create_tenant_ingestion("tenant-service", "a")
        with self.sessions.begin() as session:
            session.query(UploadAdmissionRequestRecord).delete(
                synchronize_session=False
            )
            session.query(UploadAdmissionTenantCursorRecord).delete(
                synchronize_session=False
            )
        coordinator = UploadAdmissionCoordinator(
            self.sessions,
            self.service._acquire_distributed_upload_slot,
            self.service._release_distributed_upload_slot,
            worker_id="integration-host",
            boot_id="integration-boot",
            max_concurrent_uploads=self.service._max_concurrent_uploads,
            max_concurrent_uploads_per_tenant=self.service._max_concurrent_uploads_per_tenant,
            max_queued_uploads=10,
            max_queued_uploads_per_tenant=5,
            lease_ttl_seconds=60,
            discovery_tenants=16,
            process_identity_reader=lambda pid: {
                "pid": pid,
                "start_ticks": 12345,
                "pid_namespace_inode": 67890,
                "current_pid_namespace_inode": 67890,
                "state": "S",
            },
            reconcile_object=self.service._reconcile_upload_admission_object,
        )
        self.service._upload_admission = coordinator
        payload = b"12345678"
        chunk_id = str(uuid4())
        result = self.service.accept_chunk(
            ingestion_id,
            chunk_id,
            0,
            0,
            payload,
            hashlib.sha256(payload).hexdigest(),
        )
        self.assertEqual(result["accepted"], True)
        self.assertEqual(result["replayed"], False)
        with self.sessions() as session:
            admission = session.query(UploadAdmissionRequestRecord).filter_by(
                ingestion_id=ingestion_id,
                chunk_id=chunk_id,
            ).one()
            chunk = session.query(IngestionChunkRecord).filter_by(
                ingestion_id=ingestion_id,
                chunk_id=chunk_id,
            ).one()
            self.assertEqual(admission.state, "RELEASED")
            self.assertEqual(admission.object_uri, chunk.object_uri)
            self.assertIsNotNone(admission.upload_started_at)
            self.assertIsNotNone(admission.upload_finished_at)
            self.assertIsNotNone(admission.released_at)

    def test_failed_admission_completion_is_retried_without_owner_reclamation(self):
        job_id, ingestion_id = self._create_tenant_ingestion("tenant-completion", "a")
        coordinator = UploadAdmissionCoordinator(
            self.sessions,
            self.service._acquire_distributed_upload_slot,
            self.service._release_distributed_upload_slot,
            worker_id="integration-host",
            boot_id="integration-boot",
            max_concurrent_uploads=self.service._max_concurrent_uploads,
            max_concurrent_uploads_per_tenant=self.service._max_concurrent_uploads_per_tenant,
            max_queued_uploads=10,
            max_queued_uploads_per_tenant=5,
            lease_ttl_seconds=60,
            discovery_tenants=16,
            process_identity_reader=lambda pid: {
                "pid": pid,
                "start_ticks": 12345,
                "pid_namespace_inode": 67890,
                "current_pid_namespace_inode": 67890,
                "state": "S",
            },
            reconcile_object=self.service._reconcile_upload_admission_object,
        )
        self.service._upload_admission = coordinator
        original_complete = coordinator.complete

        def fail_completion(*args, **kwargs):
            raise RuntimeError("simulated durable completion write failure")

        coordinator.complete = fail_completion
        payload = b"12345678"
        chunk_id = str(uuid4())
        result = self.service.accept_chunk(
            ingestion_id,
            chunk_id,
            0,
            0,
            payload,
            hashlib.sha256(payload).hexdigest(),
        )
        self.assertTrue(result["accepted"])

        with self.sessions() as session:
            admission = session.query(UploadAdmissionRequestRecord).filter_by(
                ingestion_id=ingestion_id,
                chunk_id=chunk_id,
            ).one()
            chunk = session.query(IngestionChunkRecord).filter_by(
                ingestion_id=ingestion_id,
                chunk_id=chunk_id,
            ).one()
            admission_id = admission.id
            object_uri = admission.object_uri
            self.assertEqual(admission.state, "RESERVED")
            self.assertIsNone(admission.upload_finished_at)
            self.assertEqual(admission.object_uri, chunk.object_uri)
        self.assertEqual(len(coordinator._pending_completion_obligations), 1)

        # Once the database is writable again, the next on-demand recovery pass
        # retries the known-finished completion before considering owner reaping.
        coordinator.complete = original_complete
        self.assertEqual(coordinator.reap_terminal(), 0)
        self.assertEqual(coordinator.get_state(admission_id), "RELEASED")
        self.assertEqual(len(coordinator._pending_completion_obligations), 0)
        with self.sessions() as session:
            committed = session.query(IngestionChunkRecord).filter_by(
                ingestion_id=ingestion_id,
                chunk_id=chunk_id,
            ).one()
            self.assertEqual(committed.object_uri, object_uri)

    def test_postgres_resume_s3_immutability_and_final_artifact_boundary(self):
        source = b"postgres-s3-incremental-source"
        chunk_size = 12
        ingestion = self.service.create(
            self.job_id,
            "source.mp4",
            chunk_size,
            expected_size_bytes=len(source),
            expected_sha256=hashlib.sha256(source).hexdigest(),
        )
        ingestion_id = ingestion["id"]
        self.assertEqual(ingestion["revision"], 0)
        first = source[:chunk_size]
        first_id = str(uuid4())
        first_hash = hashlib.sha256(first).hexdigest()
        accepted = self.service.accept_chunk(
            ingestion_id, first_id, 0, 0, first, first_hash
        )
        self.assertFalse(accepted["replayed"])
        self.assertEqual(self.service.get(ingestion_id)["revision"], 1)
        self.assertTrue(self.service.accept_chunk(
            ingestion_id, first_id, 0, 0, first, first_hash
        )["replayed"])
        self.assertEqual(self.service.get(ingestion_id)["revision"], 1)

        provisional = self.service.progressive_view(ingestion_id)
        self.assertEqual(provisional["status"], "PROVISIONAL")
        self.assertIsNone(provisional["final_artifact_uri"])
        self.assertTrue(self.service.input_contract_satisfied(
            ingestion_id, InputContract(min_bytes=chunk_size)
        ))
        with self.sessions() as session:
            self.assertEqual(
                session.query(ArtifactRecord).filter_by(job_id=self.job_id).count(),
                0,
                "provisional chunks must not become workflow Artifacts",
            )

        # A fresh service instance must resume from PostgreSQL, not process memory.
        restarted = IncrementalIngestionService(
            artifact_store=self.store,
            engine=self.engine,
            max_chunk_size_bytes=1024,
            max_concurrent_uploads=2,
        )
        second = source[chunk_size:chunk_size * 2]
        restarted.accept_chunk(
            ingestion_id,
            str(uuid4()),
            1,
            chunk_size,
            second,
            hashlib.sha256(second).hexdigest(),
        )
        third = source[chunk_size * 2:]
        restarted.accept_chunk(
            ingestion_id,
            str(uuid4()),
            2,
            chunk_size * 2,
            third,
            hashlib.sha256(third).hexdigest(),
        )
        self.assertEqual(restarted.get(ingestion_id)["revision"], 3)
        final = restarted.finalize(ingestion_id)
        self.assertEqual(final["state"], "COMPLETE")
        self.assertEqual(final["revision"], 5)
        self.assertEqual(final["final_size_bytes"], len(source))
        self.assertEqual(final["final_sha256"], hashlib.sha256(source).hexdigest())
        with tempfile.TemporaryDirectory() as directory:
            destination = os.path.join(directory, "final-source.mp4")
            readback = self.store.download_file(
                final["final_artifact_uri"],
                destination,
                expected_sha256=final["final_sha256"],
            )
            self.assertEqual(readback["size_bytes"], len(source))
            with open(destination, "rb") as stream:
                self.assertEqual(stream.read(), source)
        with self.sessions() as session:
            artifact = session.get(ArtifactRecord, final["final_artifact_id"])
            self.assertIsNotNone(artifact)
            self.assertEqual(artifact.job_id, self.job_id)
            self.assertEqual(artifact.status, "AVAILABLE")
            self.assertEqual(artifact.uri, final["final_artifact_uri"])
            self.assertEqual(
                session.query(ArtifactRecord).filter_by(job_id=self.job_id).count(),
                1,
            )
        restarted.close()


    def test_ingestion_resumes_after_worker_process_exits(self):
        source = b"aaaaBBBB"
        chunk_size = 4
        ingestion_id = self.service.create(
            self.job_id,
            "process-restart.mp4",
            chunk_size,
            expected_size_bytes=len(source),
            expected_sha256=hashlib.sha256(source).hexdigest(),
        )["id"]
        remote_chunk_id = "6a70f3b2-cba8-4ed1-bf8f-88c273c3e2e1"
        context = multiprocessing.get_context("spawn")
        result_queue = context.Queue()
        worker = context.Process(
            target=_accept_chunk_then_exit_process,
            args=(
                self.database_url,
                self.endpoint,
                self.bucket,
                ingestion_id,
                remote_chunk_id,
                1,
                chunk_size,
                source[chunk_size:],
                result_queue,
            ),
        )
        worker.start()
        result = result_queue.get(timeout=30)
        worker.join(timeout=30)
        if worker.is_alive():
            worker.terminate()
            worker.join(timeout=5)
        result_queue.close()
        self.assertEqual(result, ("accepted", 1))
        self.assertEqual(worker.exitcode, 0)

        # The parent service has no worker memory to rely on: it must discover
        # the committed out-of-order chunk from PostgreSQL after child exit.
        resumed = self.service.get(ingestion_id)
        self.assertEqual([chunk["index"] for chunk in resumed["chunks"]], [1])
        self.assertEqual(resumed["contiguous_bytes"], 0)

        first = source[:chunk_size]
        self.service.accept_chunk(
            ingestion_id,
            str(uuid4()),
            0,
            0,
            first,
            hashlib.sha256(first).hexdigest(),
        )
        # Retrying the exact remote identity after process restart is idempotent.
        replay = self.service.accept_chunk(
            ingestion_id,
            remote_chunk_id,
            1,
            chunk_size,
            source[chunk_size:],
            hashlib.sha256(source[chunk_size:]).hexdigest(),
        )
        self.assertTrue(replay["replayed"])
        snapshot = self.service.get(ingestion_id)
        self.assertEqual(snapshot["contiguous_bytes"], len(source))
        self.assertEqual([chunk["index"] for chunk in snapshot["chunks"]], [0, 1])

        final = self.service.finalize(ingestion_id)
        self.assertEqual(final["state"], "COMPLETE")
        self.assertEqual(final["final_size_bytes"], len(source))
        self.assertEqual(final["final_sha256"], hashlib.sha256(source).hexdigest())

    def test_distributed_upload_admission_is_global_and_tenant_scoped(self):
        second_engine = create_engine(
            self.database_url, future=True, pool_pre_ping=True
        )
        first_service = IncrementalIngestionService(
            artifact_store=self.store,
            engine=self.engine,
            max_chunk_size_bytes=1024,
            max_concurrent_uploads=2,
            max_concurrent_uploads_per_tenant=1,
            upload_wait_seconds=0.05,
        )
        second_service = IncrementalIngestionService(
            artifact_store=self.store,
            engine=second_engine,
            max_chunk_size_bytes=1024,
            max_concurrent_uploads=2,
            max_concurrent_uploads_per_tenant=1,
            upload_wait_seconds=0.05,
        )
        reservations = []
        try:
            tenant_a_first = first_service._acquire_distributed_upload_slot(
                "tenant-a"
            )
            self.assertIsNotNone(tenant_a_first)
            reservations.append((first_service, tenant_a_first))

            # A second independent engine cannot exceed tenant A's one-slot cap.
            self.assertIsNone(
                second_service._acquire_distributed_upload_slot("tenant-a")
            )

            # Tenant B can use the other global slot while tenant A is active.
            tenant_b = second_service._acquire_distributed_upload_slot("tenant-b")
            self.assertIsNotNone(tenant_b)
            reservations.append((second_service, tenant_b))

            # A third tenant is bounded by the shared global pool, not its
            # process-local semaphore or its own per-tenant allowance.
            self.assertIsNone(
                first_service._acquire_distributed_upload_slot("tenant-c")
            )

            first_service._release_distributed_upload_slot(tenant_a_first)
            reservations = [
                item for item in reservations if item[1] is not tenant_a_first
            ]
            tenant_c = first_service._acquire_distributed_upload_slot("tenant-c")
            self.assertIsNotNone(tenant_c)
            reservations.append((first_service, tenant_c))
        finally:
            for service, reservation in reversed(reservations):
                service._release_distributed_upload_slot(reservation)
            first_service.close()
            second_service.close()
            second_engine.dispose()

    def test_admission_connections_do_not_starve_a_single_connection_ledger_pool(self):
        # Even with multiple active uploads, advisory-lock sessions use their
        # own NullPool and cannot occupy the only ledger connection.
        small_pool_engine = create_engine(
            self.database_url,
            future=True,
            pool_pre_ping=True,
            pool_size=1,
            max_overflow=0,
            pool_timeout=0.2,
        )
        service = IncrementalIngestionService(
            artifact_store=self.store,
            engine=small_pool_engine,
            max_chunk_size_bytes=1024,
            max_concurrent_uploads=2,
            max_concurrent_uploads_per_tenant=1,
            upload_wait_seconds=0.05,
        )
        reservations = []
        try:
            first = service._acquire_distributed_upload_slot("tenant-a")
            second = service._acquire_distributed_upload_slot("tenant-b")
            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            reservations.extend([first, second])

            with service._sessions.begin() as session:
                self.assertEqual(session.execute(text("SELECT 1")).scalar(), 1)
        finally:
            for reservation in reversed(reservations):
                service._release_distributed_upload_slot(reservation)
            service.close()
            small_pool_engine.dispose()

    def test_get_snapshot_holds_ingestion_revision_lock_across_chunk_read(self):
        chunk_size = 4
        ingestion_id = str(uuid4())
        self.service.create(
            self.job_id,
            "snapshot.mp4",
            chunk_size,
            expected_size_bytes=chunk_size * 2,
            ingestion_id=ingestion_id,
        )
        first = b"aaaa"
        self.service.accept_chunk(
            ingestion_id, str(uuid4()), 0, 0, first,
            hashlib.sha256(first).hexdigest(),
        )

        row_read = threading.Event()
        writer_lock_attempted = threading.Event()
        release_reader = threading.Event()

        def pause_after_revision_read(
                connection, cursor, statement, parameters, context, executemany):
            normalized = statement.upper()
            if "FROM WORKFLOW_INGESTIONS" in normalized and "FOR SHARE" in normalized:
                row_read.set()
                if not release_reader.wait(timeout=10):
                    raise RuntimeError("reader lock test timed out")

        def observe_writer_lock(
                connection, cursor, statement, parameters, context, executemany):
            normalized = statement.upper()
            if "FROM WORKFLOW_INGESTIONS" in normalized and "FOR UPDATE" in normalized:
                writer_lock_attempted.set()

        event.listen(self.engine, "after_cursor_execute", pause_after_revision_read)
        event.listen(self.engine, "before_cursor_execute", observe_writer_lock)
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                reader = executor.submit(self.service.get, ingestion_id)
                self.assertTrue(row_read.wait(timeout=5))
                second = b"bbbb"
                writer = executor.submit(
                    self.service.accept_chunk,
                    ingestion_id,
                    str(uuid4()),
                    1,
                    chunk_size,
                    second,
                    hashlib.sha256(second).hexdigest(),
                )
                self.assertTrue(writer_lock_attempted.wait(timeout=5))
                self.assertFalse(
                    writer.done(),
                    "chunk writer must wait for the snapshot's shared ingestion lock",
                )
                release_reader.set()
                snapshot = reader.result(timeout=5)
                writer.result(timeout=10)
        finally:
            release_reader.set()
            event.remove(self.engine, "after_cursor_execute", pause_after_revision_read)
            event.remove(self.engine, "before_cursor_execute", observe_writer_lock)

        self.assertEqual(snapshot["revision"], 1)
        self.assertEqual(len(snapshot["chunks"]), 1)
        current = self.service.get(ingestion_id)
        self.assertEqual(current["revision"], 2)
        self.assertEqual(len(current["chunks"]), 2)

    def test_postgres_provisional_gate_coalesces_and_cancels_only_its_own_intent(self):
        payload = b"ready-prefix"
        workflow_job_id = str(uuid4())
        preview_ingestion_id = str(uuid4())
        thumbnail_ingestion_id = str(uuid4())

        def input_node(node_id, stage_key, ingestion_id):
            return {
                "node_id": node_id,
                "operation": "video.input.check",
                "stage_key": stage_key,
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
                    "min_bytes": len(payload),
                    "min_duration_seconds": 0,
                },
            }

        execution_plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": workflow_job_id,
            "nodes": [
                input_node("preview", "preview", preview_ingestion_id),
                input_node("thumbnail", "thumbnail", thumbnail_ingestion_id),
            ],
        }
        repository = WorkflowRepository(self.database_url, engine=self.engine)
        repository.create_job(
            job_id=workflow_job_id,
            idempotency_key="incremental-ingestion-plan-" + workflow_job_id,
            request_hash="c" * 64,
            reference_id="incremental-ingestion-plan",
            workflow_name="video.vod",
            execution_plan=execution_plan,
            enqueue_dispatch=True,
            execution_backend="durable_vod_v1",
        )
        created_job = repository.get_job_snapshot(workflow_job_id)
        self.service.create(
            workflow_job_id, "preview.mp4", len(payload),
            expected_size_bytes=len(payload), ingestion_id=preview_ingestion_id,
        )
        self.service.create(
            workflow_job_id, "thumbnail.mp4", len(payload),
            expected_size_bytes=len(payload), ingestion_id=thumbnail_ingestion_id,
        )
        self.assertEqual(repository.get_ready_node_ids(workflow_job_id), [])
        with self.assertRaises(InvalidStateTransition):
            repository.claim_node_attempt(
                workflow_job_id, "preview", lease_owner="premature-worker"
            )

        with self.assertRaisesRegex(
                DBAPIError, "workflow Stage input contract is immutable"):
            with self.sessions.begin() as session:
                session.execute(
                    update(StageRecord)
                    .where(
                        StageRecord.workflow_id
                        == created_job["workflow"]["id"]
                    )
                    .values(input_contract_json={})
                )

        self.service.accept_chunk(
            preview_ingestion_id, str(uuid4()), 0, 0, payload,
            hashlib.sha256(payload).hexdigest(),
        )
        self.service.accept_chunk(
            thumbnail_ingestion_id, str(uuid4()), 0, 0, payload,
            hashlib.sha256(payload).hexdigest(),
        )
        with self.sessions() as session:
            intents = session.query(OutboxRecord).filter_by(
                job_id=workflow_job_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
            ).all()
            self.assertEqual(len(intents), 1)
            outbox = intents[0]
            cursor = session.get(WorkflowTenantDispatchCursorRecord, "system")
            self.assertIsNotNone(cursor)
            self.assertEqual(outbox.payload_json["eligible_stage_key"], "preview")
            self.assertEqual(
                len(outbox.payload_json["eligible_stages"]), 2
            )
            self.assertEqual(outbox.payload_json["source_ingestion_id"], preview_ingestion_id)
            self.assertEqual(outbox.payload_json["source_revision"], 1)
            self.assertEqual(outbox.payload_json["source_state"], "OPEN")
            self.assertEqual(outbox.payload_json["input_contract_version"], 1)
            self.assertEqual(outbox.payload_json["eligibility_decision"], "SATISFIED")
            self.assertEqual(
                outbox.payload_json["contiguous_prefix_bytes"], len(payload)
            )
            self.assertEqual(outbox.payload_json["minimum_bytes"], len(payload))
            self.assertEqual(
                len(outbox.payload_json["input_contract_sha256"]), 64
            )
            self.assertIn("evaluated_at", outbox.payload_json)
            self.assertEqual(outbox.state, "PENDING")
        self.assertEqual(
            repository.get_ready_node_ids(workflow_job_id),
            ["preview", "thumbnail"],
        )

        # Cancelling one source removes only its eligibility evidence from the
        # shared pending wake-up; the other Stage remains dispatchable.
        self.service.cancel(preview_ingestion_id)
        with self.sessions() as session:
            outbox = session.query(OutboxRecord).filter_by(
                job_id=workflow_job_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
            ).one()
            self.assertEqual(outbox.state, "PENDING")
            self.assertEqual(len(outbox.payload_json["eligible_stages"]), 1)
            self.assertEqual(
                outbox.payload_json["source_ingestion_id"],
                thumbnail_ingestion_id,
            )
        self.assertEqual(repository.get_ready_node_ids(workflow_job_id), ["thumbnail"])

        self.service.cancel(thumbnail_ingestion_id)
        with self.sessions() as session:
            outbox = session.query(OutboxRecord).filter_by(
                job_id=workflow_job_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
            ).one()
            self.assertEqual(outbox.state, "CANCELLED")
            self.assertEqual(outbox.payload_json["eligible_stages"], [])
        self.assertEqual(repository.get_ready_node_ids(workflow_job_id), [])
        with self.assertRaises(InvalidStateTransition):
            repository.claim_node_attempt(
                workflow_job_id, "preview", lease_owner="stale-dispatch-worker"
            )

    def test_postgres_cancellation_removes_only_its_own_s3_chunks(self):
        other_job_id = str(uuid4())
        with self.sessions.begin() as session:
            session.add(JobRecord(
                id=other_job_id,
                idempotency_key="incremental-ingestion-" + other_job_id,
                request_hash="b" * 64,
                reference_id="incremental-ingestion-isolation",
            ))
        first = self.service.create(
            self.job_id, "first.mp4", 4,
            expected_size_bytes=4,
        )["id"]
        second = self.service.create(
            other_job_id, "second.mp4", 4,
            expected_size_bytes=4,
        )["id"]
        payload = b"data"
        checksum = hashlib.sha256(payload).hexdigest()
        self.service.accept_chunk(first, str(uuid4()), 0, 0, payload, checksum)
        self.service.accept_chunk(second, str(uuid4()), 0, 0, payload, checksum)
        first_uri = self.service.progressive_view(first)["chunks"][0]["artifact_uri"]
        second_uri = self.service.progressive_view(second)["chunks"][0]["artifact_uri"]

        self.service.cancel(first)

        with self.assertRaises(ArtifactNotFound):
            self.store.head(first_uri)
        self.assertEqual(self.store.head(second_uri)["size_bytes"], len(payload))
        self.assertEqual(self.service.progressive_view(first)["status"], "UNAVAILABLE")
        self.assertEqual(self.service.progressive_view(first)["chunks"], [])

    def test_postgres_provisional_gate_commits_dispatch_and_tenant_cursor(self):
        payload = b"ready-prefix"
        ingestion_id = self.service.create(
            self.job_id,
            "progressive.mp4",
            len(payload),
            expected_size_bytes=len(payload),
        )["id"]
        workflow_id = str(uuid4())
        execution_plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": self.job_id,
            "nodes": [{
                "node_id": "preview",
                "operation": "video.input.check",
                "stage_key": "preview",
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
                    "min_bytes": len(payload),
                    "min_duration_seconds": 0,
                },
            }],
        }
        with self.sessions.begin() as session:
            workflow = WorkflowRecord(
                id=workflow_id,
                job_id=self.job_id,
                name="video.vod",
                state="QUEUED",
                execution_backend="durable_vod_v1",
                workflow_version="1",
                execution_plan_schema_version=1,
                execution_plan_fingerprint=execution_plan_sha256(execution_plan),
                execution_plan_json=execution_plan,
            )
            session.add(workflow)
            session.flush()
            session.add(StageRecord(
                id=str(uuid4()),
                workflow_id=workflow_id,
                stage_key="preview",
                operation="video.input.check",
                ordinal=0,
                status="PENDING",
                input_contract_json={
                    "provisional_input": {
                        "version": 1,
                        "ingestion_id": ingestion_id,
                        "mode": "PROVISIONAL_PREFIX",
                        "min_bytes": len(payload),
                        "min_duration_seconds": 0,
                    }
                },
                output_contract_json={},
            ))
            session.flush()
        with self.assertRaisesRegex(
                DBAPIError, "workflow Stage input contract is immutable"):
            with self.sessions.begin() as session:
                session.execute(
                    update(StageRecord)
                    .where(StageRecord.workflow_id == workflow_id)
                    .values(input_contract_json={})
                )
        repository = WorkflowRepository(self.database_url, engine=self.engine)
        self.assertEqual(repository.get_ready_node_ids(self.job_id), [])
        with self.assertRaises(InvalidStateTransition):
            repository.claim_node_attempt(
                self.job_id, "preview", lease_owner="premature-worker"
            )
        self.service.accept_chunk(
            ingestion_id,
            str(uuid4()),
            0,
            0,
            payload,
            hashlib.sha256(payload).hexdigest(),
        )
        with self.sessions() as session:
            outbox = session.query(OutboxRecord).filter_by(
                job_id=self.job_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
            ).one()
            cursor = session.get(WorkflowTenantDispatchCursorRecord, "system")
            self.assertIsNotNone(cursor)
            self.assertEqual(
                outbox.payload_json["eligible_stage_key"], "preview"
            )
            self.assertEqual(outbox.payload_json["source_ingestion_id"], ingestion_id)
            self.assertEqual(outbox.payload_json["source_revision"], 1)
            self.assertEqual(outbox.payload_json["source_state"], "OPEN")
            self.assertEqual(outbox.payload_json["input_contract_version"], 1)
            self.assertEqual(
                outbox.payload_json["eligibility_decision"], "SATISFIED"
            )
            self.assertEqual(
                outbox.payload_json["contiguous_prefix_bytes"], len(payload)
            )
            self.assertEqual(
                outbox.payload_json["minimum_bytes"], len(payload)
            )
            self.assertEqual(
                len(outbox.payload_json["input_contract_sha256"]), 64
            )
            self.assertIn("evaluated_at", outbox.payload_json)
            self.assertEqual(outbox.state, "PENDING")
        self.assertEqual(repository.get_ready_node_ids(self.job_id), ["preview"])
        # A stale outbox intent cannot start work after ingestion cancellation.
        self.service.cancel(ingestion_id)
        self.assertEqual(repository.get_ready_node_ids(self.job_id), [])
        with self.assertRaises(InvalidStateTransition):
            repository.claim_node_attempt(
                self.job_id, "preview", lease_owner="stale-dispatch-worker"
            )


    def test_multi_process_reorder_window_is_database_enforced(self):
        """Independent workers cannot exceed the durable per-ingestion reorder window."""
        payloads = [b"aaaa", b"bbbb", b"cccc", b"dddd"]
        ingestion_id = self.service.create(
            self.job_id,
            "multi-process.mp4",
            4,
            expected_size_bytes=16,
            expected_sha256=hashlib.sha256(b"".join(payloads)).hexdigest(),
            max_pending_chunks=2,
        )["id"]
        context = multiprocessing.get_context("spawn")

        def run_workers(indices):
            barrier = context.Barrier(len(indices))
            result_queue = context.Queue()
            workers = [
                context.Process(
                    target=_accept_ingestion_chunk_in_process,
                    args=(
                        self.database_url,
                        self.endpoint,
                        self.bucket,
                        ingestion_id,
                        index,
                        payloads[index],
                        barrier,
                        result_queue,
                    ),
                )
                for index in indices
            ]
            for worker in workers:
                worker.start()
            results = []
            try:
                for _ in workers:
                    results.append(result_queue.get(timeout=30))
            finally:
                for worker in workers:
                    worker.join(timeout=30)
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=5)
                result_queue.close()
            self.assertTrue(
                all(worker.exitcode == 0 for worker in workers),
                "all independent ingestion workers must exit cleanly",
            )
            return sorted(results)

        # With no contiguous prefix, indexes 2 and 3 are outside the shared
        # two-chunk reorder window, even though each process has its own semaphore.
        self.assertEqual(
            run_workers([2, 3]),
            [("IngestionBackpressure", 2), ("IngestionBackpressure", 3)],
        )
        self.assertEqual(self.service.get(ingestion_id)["chunks"], [])

        # Once indexes 0 and 1 are durable, two independent processes may
        # concurrently fill the newly opened window without losing either chunk.
        for index in (0, 1):
            self.service.accept_chunk(
                ingestion_id,
                str(uuid4()),
                index,
                index * 4,
                payloads[index],
                hashlib.sha256(payloads[index]).hexdigest(),
            )
        self.assertEqual(
            run_workers([2, 3]),
            [("accepted", 2), ("accepted", 3)],
        )
        snapshot = self.service.get(ingestion_id)
        self.assertEqual(snapshot["contiguous_bytes"], 16)
        self.assertEqual([chunk["index"] for chunk in snapshot["chunks"]], [0, 1, 2, 3])

if __name__ == "__main__":
    unittest.main()
