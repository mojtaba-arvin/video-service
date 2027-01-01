"""PostgreSQL-backed tests for durable workflow state and recovery."""

import hashlib
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select, func, event, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding, PrivateFormat, NoEncryption, PublicFormat,
)
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from secret_canary_assertions import assert_canary_absent

from video_streaming.workflows.domain import (
    AttemptLeaseLost,
    AttemptState,
    IdempotencyConflict,
    InvalidStateTransition,
    ProviderAdmissionCapacityExceeded,
    StageAlreadyRunning,
    StageState,
    WorkflowState,
    JobState,
    TenantQuotaExceeded,
    TenantQuotaPolicyMissing,
)
from video_streaming.workflows.repository import (
    WorkflowRepository, WorkflowRecord, JobRecord, AttemptRecord,
    ArtifactRecord, WorkflowEventRecord, StageRecord, OutboxRecord, CapacityPoolRecord,
    StageDependencyRecord, TenantJobQuotaPolicyRecord, TenantJobQuotaAuditRecord,
    TenantCapacityPolicyRecord, CapacityReservationRecord,
    CreativeSceneRecord, CreativeAssetRecord,
    CreativeProjectRevisionReferenceRecord,
    CreativeAssetProvenanceRecord, CreativeAssetProvenanceParentRecord,
    WorkflowTenantDispatchCursorRecord, AttemptTerminationReceiptRecord,
    AttemptScopeOwnershipRecord, WorkflowScratchOwnershipRecord,
    LegacyTaskExecutionRecord, utcnow
)
from video_streaming.security import RequestPrincipal, AuthorizationError
from video_streaming.execution.termination_receipts import sign_termination_receipt
from video_streaming.workflows.execution_plan import execution_plan_sha256


from video_streaming.workflows.vod_plan import build_vod_execution_plan
from video_streaming.workflows.pareto_planner import build_plan_outputs_v3
from video_streaming.workflows.artifacts import attempt_scoped_object_key
from video_streaming.workflows.incremental_ingestion import IngestionSessionRecord


def _plan_outputs_v3_concurrency_fixture():
    now_unix = int(time.time())
    image_identity = "sha256:" + ("a" * 64)
    profiles = [
        {
            "profile_id": "av1-nvenc-1080p-hls",
            "codec_family": "av1",
            "encoder": "av1_nvenc",
            "path": "hardware",
            "preset": "p5",
            "width": 1920,
            "height": 1080,
            "base_kbps": 2400,
            "cpu_seconds_per_minute": 4,
            "status": "verified",
            "enabled": True,
            "image_identity": image_identity,
            "smoke_test_id": "b" * 64,
            "smoke_evidence_sha256": "d" * 64,
            "smoke_evidence_created_at_unix": now_unix - 1,
            "smoke_evidence_expires_at_unix": now_unix + 3599,
            "ffmpeg_version": "7.1.1",
            "encoder_version": "nvenc-12.4",
            "pixel_format": "yuv420p",
            "bit_depth": 8,
            "chroma": "4:2:0",
            "packaging": "hls",
            "hardware_class": "nvidia-l4",
            "device_identity": "pci:0000:01:00.0",
            "driver_version": "550.90",
            "runtime_version": "cuda-12.4",
            "gpu_seconds_per_minute": 30,
        },
        {
            "profile_id": "svt-av1-1080p-hls",
            "codec_family": "av1",
            "encoder": "libsvtav1",
            "path": "software",
            "preset": "6",
            "width": 1920,
            "height": 1080,
            "base_kbps": 1500,
            "cpu_seconds_per_minute": 24,
            "status": "verified",
            "enabled": True,
            "image_identity": image_identity,
            "smoke_test_id": "c" * 64,
            "smoke_evidence_sha256": "e" * 64,
            "smoke_evidence_created_at_unix": now_unix - 1,
            "smoke_evidence_expires_at_unix": now_unix + 3599,
            "ffmpeg_version": "7.1.1",
            "encoder_version": "libsvtav1-2.3.0",
            "pixel_format": "yuv420p",
            "bit_depth": 8,
            "chroma": "4:2:0",
            "packaging": "hls",
        },
    ]
    shots = [
        {"start_ms": 0, "end_ms": 10000, "complexity_score": 0.2},
        {"start_ms": 10000, "end_ms": 30000, "complexity_score": 0.9},
    ]
    costs = {
        "version": "price-card-2026-12",
        "currency": "USD",
        "cpu_cost_per_second": "0.00005",
        "storage_cost_per_gb_month": "0.023",
        "cdn_egress_cost_per_gb": "0.08",
    }
    return build_plan_outputs_v3(
        shots, 30000, profiles, image_identity, costs, now_unix=now_unix
    )


@unittest.skipUnless(
    os.environ.get("WORKFLOW_DATABASE_URL"),
    "PostgreSQL workflow integration job supplies WORKFLOW_DATABASE_URL",
)
class WorkflowRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.ingestion_scratch_root_path = "/tmp/video-service-ingestion-scratch-{}".format(uuid4())
        # Capacity-pool tests share the disposable PostgreSQL integration DB.
        # Expire reservations and disable pools so one test cannot leak an
        # enabled global pool into the first-activation ownership test.
        now = utcnow()
        with self.repository._session.begin() as session:
            session.query(CapacityReservationRecord).filter(
                CapacityReservationRecord.state.in_(
                    ("RESERVED", "RECONCILE_REQUIRED")
                )
            ).update(
                {
                    CapacityReservationRecord.state: "EXPIRED",
                    CapacityReservationRecord.released_at: now,
                    CapacityReservationRecord.updated_at: now,
                },
                synchronize_session=False,
            )
            session.query(CapacityPoolRecord).update(
                {CapacityPoolRecord.enabled: False},
                synchronize_session=False,
            )

    def test_start_publishing_checks_lease_after_job_lock(self):
        events = []
        stage = SimpleNamespace(
            id=1,
            workflow_id=2,
            stage_key="publish",
            status=StageState.PROCESSING.value,
        )
        attempt = SimpleNamespace(
            id=3,
            stage_id=1,
            state=AttemptState.RUNNING.value,
        )
        job = SimpleNamespace(
            id="job-lease-order",
            state=JobState.RUNNING.value,
        )

        class Result:
            @staticmethod
            def scalar_one_or_none():
                return job

        class Session:
            def begin(self):
                return self

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            @staticmethod
            def get(_model, _record_id):
                return attempt

            @staticmethod
            def execute(_statement):
                events.append("job_lock")
                return Result()

        repository = object.__new__(WorkflowRepository)
        repository._session = Session()
        repository._find_stage = lambda *_args, **_kwargs: stage
        repository._assert_attempt_lease = (
            lambda *_args, **_kwargs: events.append("lease_check")
        )
        repository._transition = lambda *_args, **_kwargs: None
        with patch("video_streaming.workflows.repository._record_event"):
            repository.start_publishing(
                "job-lease-order", "publish", 3, lease_token="lease-token"
            )

        self.assertEqual(events, ["job_lock", "lease_check"])


    def test_mark_validated_rechecks_lease_after_job_lock(self):
        events = []
        stage = SimpleNamespace(
            id=1,
            workflow_id=2,
            stage_key="validate",
            status=StageState.PROCESSING.value,
        )
        attempt = SimpleNamespace(
            id=3,
            stage_id=1,
            state=AttemptState.RUNNING.value,
        )
        job = SimpleNamespace(
            id="job-validation-lease-order",
            state=JobState.RUNNING.value,
        )

        class Result:
            @staticmethod
            def scalar_one_or_none():
                return job

        class Session:
            def begin(self):
                return self

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            @staticmethod
            def get(_model, _record_id):
                return attempt

            @staticmethod
            def execute(_statement):
                events.append("job_lock")
                return Result()

        checks = {"count": 0}

        def assert_live_lease(*_args, **_kwargs):
            checks["count"] += 1
            events.append("lease_check")
            if checks["count"] == 2:
                raise AttemptLeaseLost("lease expired while waiting for Job lock")

        repository = object.__new__(WorkflowRepository)
        repository._session = Session()
        repository._find_stage = lambda *_args, **_kwargs: stage
        repository._assert_attempt_lease = assert_live_lease

        with self.assertRaises(AttemptLeaseLost):
            repository.mark_validated(
                "job-validation-lease-order",
                "validate",
                3,
                {"valid": True, "errors": []},
                lease_token="lease-token",
            )

        self.assertEqual(events, ["lease_check", "job_lock", "lease_check"])
        self.assertEqual(stage.status, StageState.PROCESSING.value)
        self.assertEqual(attempt.state, AttemptState.RUNNING.value)


    @classmethod
    def setUpClass(cls):
        import os
        database_url = os.environ.get("WORKFLOW_DATABASE_URL")
        if not database_url:
            raise RuntimeError(
                "WORKFLOW_DATABASE_URL must point at the migrated test database"
            )
        cls.repository = WorkflowRepository(database_url)

    @classmethod
    def tearDownClass(cls):
        cls.repository.close()

    def test_provider_global_admission_lock_serializes_cross_tenant_submissions(self):
        barrier = threading.Barrier(2)
        plans = {}

        def submit(tenant):
            job_id = str(uuid4())
            plans[job_id] = {
                "schema_version": 1,
                "workflow_name": "video.vod",
                "workflow_version": "1",
                "job_id": job_id,
                "nodes": [{
                    "node_id": "provider-root",
                    "operation": "video.input.analyze",
                    "stage_key": "provider-root",
                    "depends_on": [],
                    "parameters": {"input_name": "source"},
                    "retry_policy": {
                        "max_attempts": 3,
                        "backoff": "exponential",
                        "initial_delay_seconds": 1,
                        "max_delay_seconds": 60,
                    },
                    "resource_profile": "probe",
                }],
            }
            barrier.wait(timeout=10)
            try:
                return self.repository.create_job(
                    job_id=job_id,
                    idempotency_key="provider-global-" + tenant,
                    request_hash=hashlib.sha256(
                        tenant.encode("utf-8")
                    ).hexdigest(),
                    execution_plan=plans[job_id],
                    execution_backend="durable_vod_v1",
                    enqueue_dispatch=True,
                    owner_principal=self.make_owner_principal(
                        tenant=tenant, subject="provider-client"
                    ),
                    metadata={"provider_contract_version": "v1"},
                    global_active_job_limit=1,
                )
            except ProviderAdmissionCapacityExceeded:
                return "SATURATED"

        tenants = ("provider-tenant-a-" + str(uuid4()),
                   "provider-tenant-b-" + str(uuid4()))
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(submit, tenants))

        self.assertEqual(sum(item != "SATURATED" for item in outcomes), 1)
        self.assertEqual(outcomes.count("SATURATED"), 1)
        self.assertEqual(self.repository.count_active_provider_jobs(), 1)

    def test_quota_provisioning_is_versioned_and_audited_atomically(self):
        tenant = "quota-audit-" + str(uuid4())
        operator = self.make_owner_principal(
            tenant="quota-operator", subject="operator-42",
            scopes=["video.tenant.quota.admin"]
        )
        first = self.repository.provision_tenant_job_quota_policy(
            tenant, 3, operator, "Initial capacity allocation",
            max_submissions_per_minute=10,
        )
        second = self.repository.provision_tenant_job_quota_policy(
            tenant, 5, operator, "Approved capacity increase",
            max_submissions_per_minute=25,
        )
        self.assertEqual(first["policy_version"], 1)
        self.assertEqual(second["policy_version"], 2)
        self.assertEqual(first["max_submissions_per_minute"], 10)
        self.assertEqual(second["max_submissions_per_minute"], 25)
        with self.repository._session() as session:
            events = session.execute(
                select(TenantJobQuotaAuditRecord)
                .where(TenantJobQuotaAuditRecord.tenant_id == tenant)
                .order_by(TenantJobQuotaAuditRecord.policy_version)
            ).scalars().all()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].previous_max_active_jobs, None)
        self.assertEqual(events[0].max_active_jobs, 3)
        self.assertEqual(events[1].previous_max_active_jobs, 3)
        self.assertEqual(events[1].max_active_jobs, 5)
        self.assertEqual(events[0].previous_max_submissions_per_minute, None)
        self.assertEqual(events[0].max_submissions_per_minute, 10)
        self.assertEqual(events[1].previous_max_submissions_per_minute, 10)
        self.assertEqual(events[1].max_submissions_per_minute, 25)
        self.assertEqual(events[1].operator_issuer, operator.issuer)
        self.assertEqual(events[1].operator_subject, operator.subject)
        self.assertEqual(events[1].reason, "Approved capacity increase")

        latest = self.repository.list_tenant_job_quota_audit_events(
            operator, tenant_id=tenant, limit=1
        )
        self.assertEqual(len(latest), 1)
        self.assertEqual(latest[0]["policy_version"], 2)
        self.assertEqual(latest[0]["previous_max_active_jobs"], 3)
        self.assertEqual(latest[0]["max_active_jobs"], 5)
        self.assertEqual(latest[0]["previous_max_submissions_per_minute"], 10)
        self.assertEqual(latest[0]["max_submissions_per_minute"], 25)
        self.assertEqual(latest[0]["reason"], "Approved capacity increase")
        self.assertEqual(
            len(self.repository.list_tenant_job_quota_audit_events(
                operator, tenant_id=tenant, limit=10
            )),
            2,
        )
        with self.assertRaises(AuthorizationError):
            self.repository.list_tenant_job_quota_audit_events(
                self.make_owner_principal(), tenant_id=tenant
            )
        with self.assertRaises(ValueError):
            self.repository.list_tenant_job_quota_audit_events(
                operator, tenant_id=tenant, limit=1001
            )

    def test_quota_provisioning_requires_operator_and_reason(self):
        with self.assertRaises(AuthorizationError):
            self.repository.provision_tenant_job_quota_policy(
                "quota-invalid", 1, None, "reason"
            )
        operator = self.make_owner_principal(
            tenant="quota-operator", scopes=["video.tenant.quota.admin"]
        )
        with self.assertRaises(ValueError):
            self.repository.provision_tenant_job_quota_policy(
                "quota-invalid", 1, operator, "  "
            )

    def create_durable_capacity_job(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "capacity-node",
                "operation": "video.input.check",
                "stage_key": "capacity-stage",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "fixed",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 30,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="capacity-retry-" + job_id,
            request_hash="c" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        return job_id

    def create_reserved_attempt(
            self, worker_id, expires_at, state="RESERVED", decision_json=None,
            termination_evidence_required=True):
        tenant = "reserved-attempt-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant, scopes=["video.jobs:create"]
        )
        job_id = self.create_owned_job(["active"], owner)
        attempt_id, _number, lease_token, _lease_expiry = (
            self.repository.claim_attempt(
                job_id, "active", lease_owner=worker_id, lease_ttl_seconds=30
            )
        )
        snapshot = self.repository.get_job_snapshot(job_id)
        stage = self.repository.get_stage_snapshot(job_id, "active")
        now = utcnow()
        pool_id = "reserved-attempt-pool-" + str(uuid4())
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = expires_at
            session.add(CapacityPoolRecord(
                pool_id=pool_id,
                pool_kind="CPU",
                cpu_capacity_units=100,
                enabled=False,
                policy_version=1,
                created_at=now,
                updated_at=now,
            ))
            session.add(TenantCapacityPolicyRecord(
                tenant_id=tenant,
                max_active_attempts=100,
                max_cpu_units=100,
                policy_version=1,
                updated_at=now,
            ))
            session.add(CapacityReservationRecord(
                id=str(uuid4()),
                job_id=job_id,
                workflow_id=snapshot["workflow"]["id"],
                stage_id=stage["id"],
                attempt_id=attempt_id,
                tenant_id=tenant,
                pool_id=pool_id,
                cpu_units=1,
                policy_version=1,
                lease_owner=worker_id,
                lease_token_hash=lease_hash,
                lease_expires_at=expires_at,
                termination_evidence_required=termination_evidence_required,
                state=state,
                released_at=None,
                decision_json=decision_json or {"reason_codes": ["test"]},
                created_at=now,
                updated_at=now,
            ))
        return job_id, attempt_id, lease_token, tenant, pool_id

    def add_capacity_reservation_for_attempt(
            self, job_id, stage_key, attempt_id, lease_token, worker_id,
            expires_at, state="RESERVED", decision_json=None,
            termination_evidence_required=True):
        snapshot = self.repository.get_job_snapshot(job_id)
        stage = self.repository.get_stage_snapshot(job_id, stage_key)
        now = utcnow()
        pool_id = "attempt-capacity-pool-" + str(uuid4())
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self.repository._session.begin() as session:
            job = session.get(JobRecord, job_id)
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = expires_at
            session.add(CapacityPoolRecord(
                pool_id=pool_id,
                pool_kind="CPU",
                cpu_capacity_units=100,
                enabled=False,
                policy_version=1,
                created_at=now,
                updated_at=now,
            ))
            session.add(TenantCapacityPolicyRecord(
                tenant_id=job.owner_tenant_id,
                max_active_attempts=100,
                max_cpu_units=100,
                policy_version=1,
                updated_at=now,
            ))
            session.add(CapacityReservationRecord(
                id=str(uuid4()),
                job_id=job_id,
                workflow_id=snapshot["workflow"]["id"],
                stage_id=stage["id"],
                attempt_id=attempt_id,
                tenant_id=job.owner_tenant_id,
                pool_id=pool_id,
                cpu_units=1,
                policy_version=1,
                lease_owner=worker_id,
                lease_token_hash=lease_hash,
                lease_expires_at=expires_at,
                termination_evidence_required=termination_evidence_required,
                state=state,
                released_at=None,
                decision_json=decision_json or {"reason_codes": ["test"]},
                created_at=now,
                updated_at=now,
            ))
        return pool_id

    def _create_due_capacity_deferral(self, job_id, due_at):
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        self.assertTrue(self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["POOL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True,
            expected_stage_version=stage["version"],
            admission_window_marker="{}:0".format(stage["version"]),
            retry_after_seconds=1,
            now=due_at - timedelta(seconds=120),
        ))
        return stage


    def create_job(self, stage_key=None):
        job_id = str(uuid4())
        stage_specs = []
        if stage_key:
            stage_specs.append({
                "stage_key": stage_key,
                "operation": "video.package_and_publish",
                "input": {"protocol": "hls"},
            })
        returned_id, created = self.repository.create_job(
            job_id=job_id,
            idempotency_key="idem-{}".format(uuid4()),
            request_hash="a" * 64,
            reference_id="ref-{}".format(uuid4()),
            workflow_name="video.vod",
            stage_specs=stage_specs,
        )
        self.assertTrue(created)
        self.assertEqual(returned_id, job_id)
        return job_id


    def create_ingestion_scratch(
            self, session_state="CANCELLED", record_state="ACTIVE",
            worker_id="host-a", boot_id="boot-a", pid_namespace_inode=30,
            process_identity=True, lease_expires_at=None, root_device=10):
        job_id = self.create_job()
        ingestion_id = str(uuid4())
        record_id = str(uuid4())
        process_values = (
            {
                "process_pid": 4242,
                "process_start_ticks": 123456,
                "pid_namespace_inode": pid_namespace_inode,
            }
            if process_identity else
            {
                "process_pid": None,
                "process_start_ticks": None,
                "pid_namespace_inode": None,
            }
        )
        finalization_values = {}
        complete_values = {}
        with self.repository._session.begin() as session:
            if session_state == "COMPLETE":
                artifact_id = str(uuid4())
                artifact_uri = "s3://media-output/ingestions/{}/source.mp4".format(
                    ingestion_id
                )
                artifact_sha256 = "b" * 64
                session.add(ArtifactRecord(
                    id=artifact_id,
                    job_id=job_id,
                    artifact_type="source",
                    logical_name="source.mp4",
                    uri=artifact_uri,
                    media_type="video/mp4",
                    size_bytes=1,
                    checksum_sha256=artifact_sha256,
                    status="AVAILABLE",
                    metadata_json={},
                ))
                session.flush()
                complete_values = {
                    "final_artifact_id": artifact_id,
                    "final_artifact_uri": artifact_uri,
                    "final_size_bytes": 1,
                    "final_sha256": artifact_sha256,
                }
            if lease_expires_at is not None:
                finalization_values = {
                    "finalization_token_sha256": "f" * 64,
                    "finalization_lease_expires_at": lease_expires_at,
                    "finalization_worker_id": worker_id,
                    "finalization_boot_id": boot_id,
                    "finalization_process_pid": 4242,
                    "finalization_process_start_ticks": 123456,
                    "finalization_pid_namespace_inode": pid_namespace_inode,
                }
            session.add(IngestionSessionRecord(
                id=ingestion_id,
                job_id=job_id,
                source_name="source.mp4",
                chunk_size_bytes=1024,
                max_pending_chunks=10,
                state=session_state,
                cleanup_pending=True,
                **complete_values,
                **finalization_values
            ))
            session.add(WorkflowScratchOwnershipRecord(
                id=record_id,
                owner_kind="INGESTION",
                owner_id=ingestion_id,
                attempt_id=None,
                stage_id=None,
                ingestion_id=ingestion_id,
                purpose="finalize",
                root_path=self.ingestion_scratch_root_path,
                root_device=root_device,
                root_inode=20,
                child_name="ingestion-{}-finalize".format(ingestion_id),
                child_device=None if record_state == "ALLOCATING" else 11,
                child_inode=None if record_state == "ALLOCATING" else 31,
                worker_id=worker_id,
                boot_id=boot_id,
                lease_identity_sha256="a" * 64,
                state=record_state,
                cleanup_attempts=0,
                **process_values
            ))
        return ingestion_id, record_id

    def _claim_ingestion_scratch(self, now=None, **overrides):
        args = {
            "root_path": self.ingestion_scratch_root_path,
            "root_device": 10,
            "root_inode": 20,
            "worker_id": "host-a",
            "boot_id": "boot-a",
            "pid_namespace_inode": 30,
            "limit": 25,
            "claim_ttl_seconds": 60,
            "now": now or utcnow(),
        }
        args.update(overrides)
        return self.repository.claim_ingestion_scratch_cleanup(**args)

    def test_ingestion_scratch_claim_is_exclusive_under_concurrency(self):
        ingestion_id, record_id = self.create_ingestion_scratch()
        barrier = threading.Barrier(2)
        results = []
        lock = threading.Lock()
        now = utcnow()

        def claim():
            barrier.wait()
            result = self._claim_ingestion_scratch(now=now, limit=1)
            with lock:
                results.append(result)

        workers = [
            threading.Thread(target=claim),
            threading.Thread(target=claim),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(sum(len(item["claims"]) for item in results), 1)
        self.assertEqual(sum(item["quarantined"] for item in results), 0)
        self.assertEqual(
            results[0]["claims"][0]["record_id"]
            if results[0]["claims"] else results[1]["claims"][0]["record_id"],
            record_id,
        )

    def test_ingestion_scratch_claim_reclaims_expired_token_and_fences_old_owner(self):
        ingestion_id, record_id = self.create_ingestion_scratch()
        now = utcnow()
        first = self._claim_ingestion_scratch(
            now=now, claim_ttl_seconds=10
        )["claims"][0]
        second = self._claim_ingestion_scratch(
            now=now + timedelta(seconds=11), claim_ttl_seconds=10
        )["claims"][0]
        self.assertNotEqual(first["claim_token"], second["claim_token"])

        with self.assertRaises(InvalidStateTransition):
            self.repository.complete_ingestion_scratch_cleanup(
                record_id=record_id,
                ingestion_id=ingestion_id,
                claim_token=first["claim_token"],
                outcome="CLEANED",
                now=now + timedelta(seconds=12),
            )

        state = self.repository.complete_ingestion_scratch_cleanup(
            record_id=record_id,
            ingestion_id=ingestion_id,
            claim_token=second["claim_token"],
            outcome="RETRY",
            retry_delay_seconds=1,
            max_attempts=2,
            now=now + timedelta(seconds=12),
        )
        self.assertEqual(state, "CLEANUP_PENDING")
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.cleanup_attempts, 1)
            self.assertIsNone(record.claim_token_sha256)

    def test_ingestion_scratch_claim_requires_terminal_session_and_expired_lease(self):
        now = utcnow()
        active_id, active_record = self.create_ingestion_scratch(
            session_state="CANCELLED",
            lease_expires_at=now + timedelta(minutes=5),
        )
        open_id, open_record = self.create_ingestion_scratch(
            session_state="OPEN",
        )
        cancelled_id, cancelled_record = self.create_ingestion_scratch(
            session_state="CANCELLED",
        )
        complete_id, complete_record = self.create_ingestion_scratch(
            session_state="COMPLETE",
        )
        failed_id, failed_record = self.create_ingestion_scratch(
            session_state="FAILED",
            lease_expires_at=now - timedelta(seconds=1),
        )

        result = self._claim_ingestion_scratch(now=now)
        self.assertEqual(
            {claim["record_id"] for claim in result["claims"]},
            {cancelled_record, complete_record, failed_record},
        )
        self.assertEqual(result["quarantined"], 0)
        with self.repository._session() as session:
            active = session.get(WorkflowScratchOwnershipRecord, active_record)
            opened = session.get(WorkflowScratchOwnershipRecord, open_record)
            cancelled = session.get(WorkflowScratchOwnershipRecord, cancelled_record)
            complete = session.get(WorkflowScratchOwnershipRecord, complete_record)
            failed = session.get(WorkflowScratchOwnershipRecord, failed_record)
            self.assertIsNone(active.claim_token_sha256)
            self.assertIsNone(opened.claim_token_sha256)
            self.assertIsNotNone(cancelled.claim_token_sha256)
            self.assertIsNotNone(complete.claim_token_sha256)
            self.assertIsNotNone(failed.claim_token_sha256)

    def test_ingestion_scratch_foreign_worker_or_boot_is_quarantined(self):
        ingestion_id, record_id = self.create_ingestion_scratch(
            worker_id="foreign-host",
            boot_id="foreign-boot",
        )
        result = self._claim_ingestion_scratch()
        self.assertEqual(result["claims"], [])
        self.assertEqual(result["quarantined"], 1)
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            owner = session.get(IngestionSessionRecord, ingestion_id)
            self.assertEqual(record.state, "QUARANTINED")
            self.assertEqual(record.last_error_code, "worker_or_boot_identity_mismatch")
            self.assertIsNone(record.claim_token_sha256)
            self.assertTrue(owner.cleanup_pending)

    def test_ingestion_scratch_root_and_pid_namespace_mismatches_are_quarantined(self):
        _, wrong_root = self.create_ingestion_scratch(root_device=99)
        _, wrong_namespace = self.create_ingestion_scratch(pid_namespace_inode=99)

        result = self._claim_ingestion_scratch()
        self.assertEqual(result["claims"], [])
        self.assertEqual(result["quarantined"], 2)
        with self.repository._session() as session:
            root_record = session.get(WorkflowScratchOwnershipRecord, wrong_root)
            namespace_record = session.get(WorkflowScratchOwnershipRecord, wrong_namespace)
            self.assertEqual(root_record.last_error_code, "root_identity_mismatch")
            self.assertEqual(namespace_record.last_error_code, "pid_namespace_identity_mismatch")

    def test_ingestion_scratch_missing_process_identity_is_quarantined(self):
        _, record_id = self.create_ingestion_scratch(process_identity=False)
        result = self._claim_ingestion_scratch()
        self.assertEqual(result["claims"], [])
        self.assertEqual(result["quarantined"], 1)
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.state, "QUARANTINED")
            self.assertEqual(record.last_error_code, "process_identity_missing")

    def test_ingestion_scratch_retry_exhaustion_quarantines_and_keeps_cleanup_pending(self):
        ingestion_id, record_id = self.create_ingestion_scratch()
        now = utcnow()
        claim = self._claim_ingestion_scratch(now=now)["claims"][0]
        state = self.repository.complete_ingestion_scratch_cleanup(
            record_id=record_id,
            ingestion_id=ingestion_id,
            claim_token=claim["claim_token"],
            outcome="RETRY",
            reason="io_EBUSY",
            retry_delay_seconds=1,
            max_attempts=1,
            now=now,
        )
        self.assertEqual(state, "QUARANTINED")
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            owner = session.get(IngestionSessionRecord, ingestion_id)
            self.assertEqual(record.cleanup_attempts, 1)
            self.assertEqual(record.last_error_code, "cleanup_retry_exhausted")
            self.assertTrue(owner.cleanup_pending)

    def record_test_termination_receipt(
            self, job_id, stage_key, attempt_id, lease_token, worker_id,
            observed_at=None):
        """Record signed test evidence that the exact worker scope is empty."""
        snapshot = self.repository.get_job_snapshot(job_id)
        stage = self.repository.get_stage_snapshot(job_id, stage_key)
        private_key = Ed25519PrivateKey.generate()
        private_bytes = private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        public_bytes = private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        payload = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "job_id": job_id,
            "workflow_id": snapshot["workflow"]["id"],
            "stage_id": stage["id"],
            "lease_identity_sha256": hashlib.sha256(
                lease_token.encode("utf-8")
            ).hexdigest(),
            "worker_id": worker_id,
            "scope_id": "attempt-" + attempt_id,
            "scope_device": 1,
            "scope_inode": 2,
            "boot_id": str(uuid4()),
            "monotonic_ns": 123456789,
            "observed_at": (observed_at or utcnow()).isoformat(),
            "outcome": "CGROUP_KILL",
            "process_exit_codes": [-9],
        }
        envelope = sign_termination_receipt(
            payload, "test-supervisor-key", private_bytes
        )
        result = self.repository.record_supervisor_termination_receipt(
            envelope, {"test-supervisor-key": public_bytes}
        )
        self.repository.reconcile_recorded_supervisor_termination_receipt(
            attempt_id
        )
        return result



    def make_owner_principal(
            self, tenant="tenant-a", subject="subject-1", scopes=None):
        from datetime import datetime, timezone
        return RequestPrincipal(
            issuer="https://issuer.example.test/",
            subject=subject,
            tenant_id=tenant,
            scopes=frozenset(scopes or [
                "video.jobs:read", "video.jobs:create"
            ]),
            roles=frozenset(),
            authentication_method="bearer",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    def test_stale_capacity_refusal_cannot_fail_a_newer_stage_generation(self):
        job_id = self.create_job("capacity-stage")
        original = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        with self.repository._session.begin() as session:
            stage = session.get(StageRecord, original["id"])
            stage.status = StageState.PROCESSING.value
            stage.version += 1

        result = self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["TENANT_CAPACITY_POLICY_MISSING"],
            retryable=False,
            expected_stage_version=original["version"],
        )
        self.assertIsNone(result)
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.QUEUED.value)
        self.assertEqual(snapshot["stages"][0]["status"], StageState.PROCESSING.value)

    def test_capacity_refusal_fails_stage_job_and_workflow_atomically(self):
        job_id = self.create_job("capacity-stage")
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        result = self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["TENANT_CAPACITY_POLICY_MISSING"],
            retryable=False,
            expected_stage_version=stage["version"],
        )
        self.assertFalse(result)
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.FAILED.value)
        self.assertEqual(snapshot["workflow"]["status"], "FAILED")
        self.assertEqual(snapshot["stages"][0]["status"], StageState.FAILED.value)

    def test_capacity_deferral_persists_retry_eligibility_and_outbox_atomically(self):
        job_id = self.create_durable_capacity_job()
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        now = utcnow()
        self.assertTrue(self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True,
            expected_stage_version=stage["version"],
            retry_after_seconds=30,
            now=now,
        ))
        with self.repository._session() as session:
            persisted = session.get(StageRecord, stage["id"])
            wakeups = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalars().all()
        self.assertEqual(persisted.capacity_deferral_count, 1)
        self.assertEqual(
            persisted.capacity_retry_reason_codes,
            ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
        )
        self.assertEqual(
            persisted.capacity_deferral_stage_version, stage["version"]
        )
        self.assertEqual(
            persisted.capacity_retry_not_before,
            now + timedelta(seconds=30),
        )
        self.assertEqual(len(wakeups), 1)
        self.assertEqual(wakeups[0].state, "PENDING")
        self.assertEqual(
            wakeups[0].available_at, now + timedelta(seconds=30)
        )
        self.assertEqual(
            self.repository.get_ready_node_ids(job_id, now=now), []
        )
        with self.assertRaisesRegex(
                InvalidStateTransition, "capacity retry eligibility"):
            self.repository.claim_node_attempt(
                job_id, "capacity-stage", lease_owner="early-worker"
            )
        due = now + timedelta(seconds=31)
        self.assertEqual(
            self.repository.get_ready_node_ids(job_id, now=due),
            ["capacity-node"],
        )
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=due):
            self.repository.claim_node_attempt(
                job_id, "capacity-stage", lease_owner="eligible-worker"
            )
        with self.repository._session() as session:
            claimed = session.get(StageRecord, stage["id"])
        self.assertIsNone(claimed.capacity_retry_not_before)
        self.assertIsNone(claimed.capacity_deferral_stage_version)
        self.assertEqual(claimed.capacity_deferral_count, 1)

    def test_capacity_wakeup_reconciler_reissues_lost_published_message(self):
        job_id = self.create_durable_capacity_job()
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        now = utcnow()
        self.assertTrue(self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["POOL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True,
            expected_stage_version=stage["version"],
            retry_after_seconds=1,
            now=now - timedelta(seconds=120),
        ))
        with self.repository._session.begin() as session:
            first = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
            first.state = "PUBLISHED"
            first.published_at = now - timedelta(seconds=90)
            first.updated_at = now - timedelta(seconds=90)

        result = self.repository.reconcile_capacity_deferred_stages(
            limit=100,
            publish_loss_grace_seconds=60,
            now=now,
        )
        self.assertEqual(result["reconciled"], 1)
        with self.repository._session() as session:
            rows = session.execute(
                select(OutboxRecord)
                .where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
                .order_by(OutboxRecord.created_at, OutboxRecord.id)
            ).scalars().all()
            persisted = session.get(StageRecord, stage["id"])
        self.assertEqual(len(rows), 2)
        self.assertEqual([row.state for row in rows], ["PUBLISHED", "PENDING"])
        self.assertEqual(persisted.capacity_wakeup_sequence, 1)
        self.assertEqual(
            rows[1].available_at,
            now,
        )

    def test_capacity_wakeup_reconciler_waits_for_pending_or_recent_publish(self):
        job_id = self.create_durable_capacity_job()
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        now = utcnow()
        self.assertTrue(self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True,
            expected_stage_version=stage["version"],
            retry_after_seconds=1,
            now=now - timedelta(seconds=120),
        ))
        result = self.repository.reconcile_capacity_deferred_stages(
            now=now, publish_loss_grace_seconds=60
        )
        self.assertEqual(result["reconciled"], 0)
        with self.repository._session.begin() as session:
            row = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
            row.state = "PUBLISHED"
            row.published_at = now - timedelta(seconds=10)
        result = self.repository.reconcile_capacity_deferred_stages(
            now=now, publish_loss_grace_seconds=60
        )
        self.assertEqual(result["reconciled"], 0)

    def test_capacity_deferral_dry_run_does_not_spend_budget(self):
        job_id = self.create_job("capacity-stage")
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        arguments = {
            "job_id": job_id,
            "stage_key": "capacity-stage",
            "reason_codes": ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
            "retryable": True,
            "expected_stage_version": stage["version"],
        }
        self.assertTrue(
            self.repository.record_capacity_admission_outcome(
                **arguments, dry_run=True
            )
        )
        with self.repository._session() as session:
            self.assertEqual(
                session.query(WorkflowEventRecord).filter_by(
                    job_id=job_id,
                    event_type="ATTEMPT_CAPACITY_DEFERRED",
                ).count(),
                0,
            )

        self.assertTrue(
            self.repository.record_capacity_admission_outcome(
                **arguments, dry_run=False
            )
        )
        with self.repository._session() as session:
            self.assertEqual(
                session.query(WorkflowEventRecord).filter_by(
                    job_id=job_id,
                    event_type="ATTEMPT_CAPACITY_DEFERRED",
                ).count(),
                1,
            )

    def test_cancellation_racing_capacity_refusal_uses_outbox_first_lock_order(self):
        owner = self.make_owner_principal(
            tenant="capacity-cancel-race-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        job_id = self.create_owned_job(["capacity-stage"], owner)
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        with self.repository._session.begin() as session:
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == job_id
                )
            ).scalar_one()
            session.add(OutboxRecord(
                id=str(uuid4()),
                job_id=job_id,
                workflow_id=workflow.id,
                tenant_id=owner.tenant_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
                schema_version=1,
                plan_version="1",
                plan_fingerprint="a" * 64,
                dedupe_key="capacity-cancel-race-" + str(uuid4()),
                payload_json={"schema_version": 1},
                state="PENDING",
                attempts=0,
                available_at=utcnow(),
                created_at=utcnow(),
                updated_at=utcnow(),
            ))

        barrier = threading.Barrier(2)
        lock_order = {}

        def capture_locks(
                connection, cursor, statement, parameters, context,
                executemany):
            normalized = statement.lower()
            if "for update" not in normalized:
                return
            thread_id = threading.get_ident()
            order = lock_order.setdefault(thread_id, [])
            if "workflow_outbox" in normalized:
                order.append("outbox")
            elif "workflow_stages" in normalized:
                order.append("stage")

        def cancel():
            barrier.wait(timeout=5)
            return self.repository.request_job_cancellation(
                job_id, owner, reason="race acceptance"
            )

        def refuse():
            barrier.wait(timeout=5)
            return self.repository.record_capacity_admission_outcome(
                job_id,
                "capacity-stage",
                ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
                retryable=True,
                expected_stage_version=stage["version"],
            )

        event.listen(
            self.repository.engine, "before_cursor_execute", capture_locks
        )
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                cancelled = pool.submit(cancel)
                refused = pool.submit(refuse)
                cancel_result = cancelled.result(timeout=15)
                refusal_result = refused.result(timeout=15)
        finally:
            event.remove(
                self.repository.engine, "before_cursor_execute", capture_locks
            )

        self.assertTrue(cancel_result["requested"])
        self.assertIn(refusal_result, (True, None))
        self.assertTrue(lock_order)
        for order in lock_order.values():
            if "stage" in order:
                self.assertIn("outbox", order)
                self.assertLess(order.index("outbox"), order.index("stage"))
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertIn(
            snapshot["status"],
            (JobState.CANCEL_REQUESTED.value, JobState.CANCELLED.value),
        )
        self.assertEqual(
            snapshot["stages"][0]["status"], StageState.CANCELLED.value
        )

    def test_capacity_refusal_can_terminalize_retry_wait_stage(self):
        job_id = self.create_job("capacity-stage")
        attempt_id, _number, lease_token, _expiry = (
            self.repository.claim_attempt(
                job_id, "capacity-stage", lease_owner="capacity-retry-worker"
            )
        )
        self.assertTrue(self.repository.fail_attempt(
            job_id,
            "capacity-stage",
            attempt_id,
            retryable=True,
            error_code="TRANSIENT_TEST_FAILURE",
            error_message="exercise a real retryable Attempt before capacity refusal",
            lease_token=lease_token,
        ))
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        self.assertEqual(stage["status"], StageState.RETRY_WAIT.value)
        expected_version = stage["version"]

        result = self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["TENANT_CAPACITY_POLICY_MISSING"],
            retryable=False,
            expected_stage_version=expected_version,
        )
        self.assertFalse(result)
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.FAILED.value)
        self.assertEqual(snapshot["workflow"]["status"], "FAILED")
        self.assertEqual(snapshot["stages"][0]["status"], StageState.FAILED.value)

    def test_expired_capacity_stays_quarantined_until_signed_supervisor_receipt(self):
        tenant = "receipt-gate-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant, scopes=["video.jobs:create"]
        )
        job_id = self.create_owned_job(["active"], owner)
        worker_id = "receipt-gate-worker"
        attempt_id, _, lease_token, _ = self.repository.claim_attempt(
            job_id, "active", lease_owner=worker_id, lease_ttl_seconds=30
        )
        snapshot = self.repository.get_job_snapshot(job_id)
        stage = self.repository.get_stage_snapshot(job_id, "active")
        now = utcnow()
        expired_at = now - timedelta(minutes=5)
        pool_id = "receipt-gate-pool-" + str(uuid4())
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = expired_at
            session.add(CapacityPoolRecord(
                pool_id=pool_id, pool_kind="CPU", cpu_capacity_units=100,
                enabled=False, policy_version=1, created_at=now, updated_at=now,
            ))
            session.add(CapacityReservationRecord(
                id=str(uuid4()),
                job_id=job_id,
                workflow_id=snapshot["workflow"]["id"],
                stage_id=stage["id"],
                attempt_id=attempt_id,
                tenant_id=tenant,
                pool_id=pool_id,
                cpu_units=1,
                policy_version=1,
                lease_owner=worker_id,
                lease_token_hash=lease_hash,
                lease_expires_at=expired_at,
                termination_evidence_required=True,
                state="RESERVED",
                released_at=None,
                decision_json={"reason_codes": ["test"]},
                created_at=now,
                updated_at=now,
            ))

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=now):
            self.repository.mark_expired_capacity_reservations_for_reconciliation(
                limit=1000
            )
            # The shared PostgreSQL acceptance database may contain other
            # expired Attempts with valid receipts. Assert this fixture's
            # durable state below rather than a global batch count.
            self.repository.recover_expired_attempts(now=now, limit=1000)
            with self.repository._session() as session:
                attempt = session.get(AttemptRecord, attempt_id)
                reservation = session.query(CapacityReservationRecord).filter_by(
                    attempt_id=attempt_id
                ).one()
                self.assertEqual(attempt.state, AttemptState.RUNNING.value)
                self.assertIsNotNone(attempt.lease_token_hash)
                self.assertEqual(reservation.state, "RECONCILE_REQUIRED")
                self.assertIsNone(reservation.released_at)
                reconciliation_events = session.query(WorkflowEventRecord).filter_by(
                    attempt_id=attempt_id,
                    event_type="ATTEMPT_CAPACITY_RECONCILIATION_REQUIRED",
                ).all()
                self.assertEqual(len(reconciliation_events), 1)

            self.record_test_termination_receipt(
                job_id, "active", attempt_id, lease_token, worker_id,
                observed_at=now,
            )
            recovered = self.repository.recover_expired_attempts(
                now=now, limit=1000
            )
            self.assertGreaterEqual(recovered, 1)

        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(attempt.state, AttemptState.RETRYABLE.value)
            recovered_stage = session.get(StageRecord, stage["id"])
            self.assertEqual(recovered_stage.status, StageState.RETRY_WAIT.value)
            self.assertEqual(reservation.state, "EXPIRED")
            self.assertIsNotNone(reservation.released_at)


    def test_stored_supervisor_receipt_releases_reservation_only_after_lease_expiry(self):
        tenant = "receipt-delayed-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant, scopes=["video.jobs:create"]
        )
        job_id = self.create_owned_job(["active"], owner)
        worker_id = "receipt-delayed-worker"
        attempt_id, _, lease_token, _ = self.repository.claim_attempt(
            job_id, "active", lease_owner=worker_id, lease_ttl_seconds=30
        )
        snapshot = self.repository.get_job_snapshot(job_id)
        stage = self.repository.get_stage_snapshot(job_id, "active")
        now = utcnow()
        expiry = now + timedelta(seconds=30)
        pool_id = "receipt-delayed-pool-" + str(uuid4())
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = expiry
            session.add(CapacityPoolRecord(
                pool_id=pool_id, pool_kind="CPU", cpu_capacity_units=100,
                enabled=False, policy_version=1, created_at=now, updated_at=now,
            ))
            session.add(CapacityReservationRecord(
                id=str(uuid4()),
                job_id=job_id,
                workflow_id=snapshot["workflow"]["id"],
                stage_id=stage["id"],
                attempt_id=attempt_id,
                tenant_id=tenant,
                pool_id=pool_id,
                cpu_units=1,
                policy_version=1,
                lease_owner=worker_id,
                lease_token_hash=lease_hash,
                lease_expires_at=expiry,
                termination_evidence_required=True,
                state="RESERVED",
                released_at=None,
                decision_json={"reason_codes": ["test"]},
                created_at=now,
                updated_at=now,
            ))

        # A receipt can be durably stored before the lease expires, but it
        # cannot release capacity until the lease boundary has passed.
        self.record_test_termination_receipt(
            job_id, "active", attempt_id, lease_token, worker_id,
            observed_at=now,
        )
        with self.repository._session() as session:
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(reservation.state, "RESERVED")
            self.assertIsNone(reservation.released_at)

        expired_now = expiry + timedelta(seconds=1)
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=expired_now):
            self.assertGreaterEqual(
                self.repository.recover_expired_attempts(
                    now=expired_now, limit=1000
                ),
                1,
            )

        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(attempt.state, AttemptState.RETRYABLE.value)
            self.assertEqual(reservation.state, "EXPIRED")
            self.assertIsNotNone(reservation.released_at)

    def test_terminal_job_cancels_attempt_but_keeps_capacity_quarantined_without_evidence(self):
        tenant = "receipt-terminal-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant, scopes=["video.jobs:create"]
        )
        job_id = self.create_owned_job(["active"], owner)
        worker_id = "receipt-terminal-worker"
        attempt_id, _, lease_token, _ = self.repository.claim_attempt(
            job_id, "active", lease_owner=worker_id, lease_ttl_seconds=30
        )
        snapshot = self.repository.get_job_snapshot(job_id)
        stage = self.repository.get_stage_snapshot(job_id, "active")
        now = utcnow()
        expired_at = now - timedelta(minutes=5)
        pool_id = "receipt-terminal-pool-" + str(uuid4())
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = expired_at
            job = session.get(JobRecord, job_id)
            job.state = JobState.CANCELLED.value
            session.add(CapacityPoolRecord(
                pool_id=pool_id, pool_kind="CPU", cpu_capacity_units=100,
                enabled=False, policy_version=1, created_at=now, updated_at=now,
            ))
            session.add(CapacityReservationRecord(
                id=str(uuid4()),
                job_id=job_id,
                workflow_id=snapshot["workflow"]["id"],
                stage_id=stage["id"],
                attempt_id=attempt_id,
                tenant_id=tenant,
                pool_id=pool_id,
                cpu_units=1,
                policy_version=1,
                lease_owner=worker_id,
                lease_token_hash=lease_hash,
                lease_expires_at=expired_at,
                termination_evidence_required=True,
                state="RESERVED",
                released_at=None,
                decision_json={"reason_codes": ["test"]},
                created_at=now,
                updated_at=now,
            ))

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=now):
            self.repository.mark_expired_capacity_reservations_for_reconciliation(
                limit=1000
            )
            self.assertGreaterEqual(
                self.repository.recover_expired_attempts(now=now, limit=1000),
                1,
            )

        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            stage = session.get(StageRecord, stage["id"])
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
        self.assertEqual(attempt.state, AttemptState.CANCELLED.value)
        self.assertEqual(stage.status, StageState.CANCELLED.value)
        self.assertEqual(reservation.state, "RECONCILE_REQUIRED")
        self.assertIsNone(reservation.released_at)

    def test_operator_attested_termination_preserves_manual_recovery_fallback(self):
        tenant = "operator-reconcile-" + str(uuid4())
        operator = self.make_owner_principal(
            tenant=tenant,
            scopes=["video.jobs:create", "video.capacity.admin"],
        )
        job_id = self.create_owned_job(["active"], operator)
        worker_id = "operator-reconcile-worker"
        attempt_id, _, lease_token, _ = self.repository.claim_attempt(
            job_id, "active", lease_owner=worker_id, lease_ttl_seconds=30
        )
        snapshot = self.repository.get_job_snapshot(job_id)
        stage = self.repository.get_stage_snapshot(job_id, "active")
        now = utcnow()
        expired_at = now - timedelta(minutes=5)
        pool_id = "operator-reconcile-pool-" + str(uuid4())
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = expired_at
            session.add(CapacityPoolRecord(
                pool_id=pool_id, pool_kind="CPU", cpu_capacity_units=100,
                enabled=False, policy_version=1, created_at=now, updated_at=now,
            ))
            session.add(CapacityReservationRecord(
                id=str(uuid4()),
                job_id=job_id,
                workflow_id=snapshot["workflow"]["id"],
                stage_id=stage["id"],
                attempt_id=attempt_id,
                tenant_id=tenant,
                pool_id=pool_id,
                cpu_units=1,
                policy_version=1,
                lease_owner=worker_id,
                lease_token_hash=lease_hash,
                lease_expires_at=expired_at,
                termination_evidence_required=True,
                state="RESERVED",
                released_at=None,
                decision_json={"reason_codes": ["test"]},
                created_at=now,
                updated_at=now,
            ))

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=now):
            self.repository.mark_expired_capacity_reservations_for_reconciliation(
                limit=1000
            )
            lock_order = []

            def capture_reconciliation_locks(
                    connection, cursor, statement, parameters, context,
                    executemany):
                normalized = statement.upper()
                if "FOR UPDATE" in normalized:
                    if "FROM WORKFLOW_STAGES" in normalized:
                        lock_order.append("stage")
                    elif "FROM WORKFLOW_ATTEMPTS" in normalized:
                        lock_order.append("attempt")
                    elif "FROM WORKFLOW_JOBS" in normalized:
                        lock_order.append("job")
                    elif "FROM WORKFLOW_CAPACITY_RESERVATIONS" in normalized:
                        lock_order.append("reservation")
                    elif "FROM WORKFLOW_ATTEMPT_TERMINATION_RECEIPTS" in normalized:
                        lock_order.append("receipt")

            event.listen(
                self.repository.engine, "before_cursor_execute",
                capture_reconciliation_locks,
            )
            try:
                result = self.repository.reconcile_capacity_reservation(
                    attempt_id,
                    operator,
                    termination_evidence=(
                        "operator verified cgroup empty for attempt " + attempt_id
                    ),
                    reason="manual host-level process verification",
                )
            finally:
                event.remove(
                    self.repository.engine, "before_cursor_execute",
                    capture_reconciliation_locks,
                )
            self.assertEqual(
                lock_order[:5],
                ["stage", "attempt", "job", "reservation", "receipt"],
            )
            self.assertEqual(result["state"], "EXPIRED")
            recovered = self.repository.recover_expired_attempts(
                now=now, limit=1000
            )
            self.assertGreaterEqual(recovered, 1)

        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(attempt.state, AttemptState.RETRYABLE.value)
            self.assertEqual(reservation.state, "EXPIRED")
            decision = dict(reservation.decision_json or {})
            self.assertTrue(decision.get("termination_evidence_sha256"))
            self.assertEqual(decision.get("reconciled_by_issuer"), operator.issuer)
            self.assertEqual(decision.get("reconciled_by_subject"), operator.subject)


    def test_webhook_delivery_history_is_redacted_tenant_scoped_and_bounded(self):
        owner = self.make_owner_principal(
            tenant="webhook-history-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:read"],
        )
        job_id = str(uuid4())
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="webhook-history-" + job_id,
            request_hash="e" * 64,
            workflow_name="video.vod",
            stage_specs=[{
                "stage_key": "webhook-delivery",
                "operation": "video.webhook.deliver",
            }],
            owner_principal=owner,
        )
        attempt_id, _ = self.repository.start_attempt(
            job_id, "webhook-delivery", execution_backend="test"
        )
        delivery_id = "d" * 64
        self.repository.record_webhook_delivery_event(
            job_id, attempt_id, "WEBHOOK_DELIVERY_ATTEMPT_STARTED",
            {"delivery_id": delivery_id},
        )
        self.repository.record_webhook_delivery_event(
            job_id, attempt_id, "WEBHOOK_DELIVERY_ATTEMPT_SUCCEEDED",
            {"delivery_id": delivery_id, "http_status": 202},
        )

        latest = self.repository.list_webhook_delivery_history(
            job_id, owner, limit=1
        )
        self.assertEqual(len(latest), 1)
        self.assertEqual(
            latest[0]["event_type"], "WEBHOOK_DELIVERY_ATTEMPT_SUCCEEDED"
        )
        self.assertEqual(latest[0]["payload"], {
            "delivery_id": delivery_id, "http_status": 202,
        })
        with self.assertRaises(AuthorizationError):
            self.repository.list_webhook_delivery_history(
                job_id,
                self.make_owner_principal(
                    tenant="foreign-" + str(uuid4()),
                    scopes=["video.jobs:read"],
                ),
            )
        with self.assertRaises(ValueError):
            self.repository.record_webhook_delivery_event(
                job_id, attempt_id, "WEBHOOK_DELIVERY_ATTEMPT_STARTED",
                {"delivery_id": delivery_id, "destination": "https://private.invalid"},
            )
        with self.repository._session() as session:
            events = session.execute(
                select(WorkflowEventRecord).where(
                    WorkflowEventRecord.job_id == job_id,
                    WorkflowEventRecord.event_type.like("WEBHOOK_DELIVERY_%"),
                )
            ).scalars().all()
        self.assertEqual(len(events), 2)
        self.assertTrue(all(
            set(event.payload_json).issubset({
                "delivery_id", "http_status", "failure_code",
            }) for event in events
        ))

    def test_creative_asset_provenance_is_attempt_bound_and_append_only(self):
        tenant = "creative-provenance-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant,
            scopes=["video.projects:create", "video.projects:write",
                    "video.projects:read", "video.jobs:create", "video.jobs:read"],
        )
        project = self.repository.create_creative_project("Provenance", owner)

        # A same-tenant source Asset is included in the immutable ProjectRevision.
        parent_job_id = str(uuid4())
        self.repository.create_job(
            job_id=parent_job_id,
            idempotency_key="provenance-parent-" + parent_job_id,
            request_hash="1" * 64,
            owner_principal=owner,
        )
        parent_artifact_id = str(uuid4())
        with self.repository._session.begin() as session:
            session.add(ArtifactRecord(
                id=parent_artifact_id,
                job_id=parent_job_id,
                artifact_type="image",
                logical_name="source-frame.png",
                uri="s3://test-bucket/source-frame",
                media_type="image/png",
                size_bytes=1024,
                checksum_sha256="a" * 64,
                status="AVAILABLE",
                metadata_json={},
                created_at=utcnow(),
            ))
        parent_asset = self.repository.create_creative_asset(
            project["id"], parent_artifact_id, "Source frame", "image", owner,
            asset_id="source-frame",
        )
        revision = self.repository.create_creative_project_revision(
            project["id"],
            {
                "title": "Derived shot",
                "references": {"assets": [parent_asset["id"]]},
            },
            owner,
        )

        # The output Artifact is tied to a successful durable Attempt and plan.
        output_job_id = str(uuid4())
        plan = build_vod_execution_plan(output_job_id, {
            "video": {"bucket": "source", "key": "input.mp4"},
            "playlists": [{
                "bucket": "output", "key": "master.m3u8", "protocol": "hls",
            }],
        })
        self.repository.create_job(
            job_id=output_job_id,
            idempotency_key="provenance-output-" + output_job_id,
            request_hash="2" * 64,
            workflow_name="video.vod",
            execution_plan=plan,
            owner_principal=owner,
            project_id=project["id"],
            project_revision_id=revision["id"],
        )
        stage_key = plan["nodes"][0]["stage_key"]
        attempt_id, _, lease_token, _ = self.repository.claim_node_attempt(
            output_job_id, stage_key, lease_owner="provenance-test-worker"
        )
        self.assertTrue(self.repository.complete_node_attempt(
            output_job_id,
            stage_key,
            attempt_id,
            {"valid": True, "errors": []},
            lease_token=lease_token,
        ))
        with self.repository._session() as session:
            workflow = session.query(WorkflowRecord).filter_by(
                job_id=output_job_id
            ).one()
            stage = session.query(StageRecord).filter_by(
                workflow_id=workflow.id, stage_key=stage_key
            ).one()
            attempt = session.get(AttemptRecord, attempt_id)
            self.assertEqual(attempt.state, "SUCCEEDED")
            self.assertGreaterEqual(stage.operation_contract_version, 1)
        output_artifact_id = str(uuid4())
        with self.repository._session.begin() as session:
            session.add(ArtifactRecord(
                id=output_artifact_id,
                job_id=output_job_id,
                stage_id=stage.id,
                attempt_id=attempt_id,
                artifact_type="video",
                logical_name="derived-output.mp4",
                uri="s3://test-bucket/derived-output",
                media_type="video/mp4",
                size_bytes=8192,
                checksum_sha256="b" * 64,
                status="AVAILABLE",
                metadata_json={},
                created_at=utcnow(),
            ))
        output_asset = self.repository.create_creative_asset(
            project["id"], output_artifact_id, "Derived output", "video", owner
        )

        provenance = self.repository.create_creative_asset_provenance(
            output_asset["id"],
            revision["id"],
            "prompt-config-v3",
            [parent_asset["id"]],
            {
                "validator_id": "video-qc",
                "validator_version": "2.1",
                "status": "PASSED",
                "evidence_ids": ["qc-run-123"],
                "metrics": {"duration_seconds": 12.5, "passed": True},
            },
            owner,
        )
        snapshot = self.repository.get_job_snapshot(output_job_id)
        self.assertEqual(snapshot["project_id"], project["id"])
        self.assertEqual(snapshot["project_revision_id"], revision["id"])
        self.assertEqual(
            snapshot["stages"][0]["operation_contract_version"],
            stage.operation_contract_version,
        )
        with self.assertRaises(IdempotencyConflict):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="provenance-output-" + output_job_id,
                request_hash="2" * 64,
                workflow_name="video.vod",
                execution_plan=plan,
                owner_principal=owner,
                project_id=project["id"],
                project_revision_id=str(uuid4()),
            )
        second_revision = self.repository.create_creative_project_revision(
            project["id"],
            {"title": "Second valid pin", "references": {"assets": [parent_asset["id"]]}},
            owner,
        )
        pin_test_job_id = str(uuid4())
        self.repository.create_job(
            job_id=pin_test_job_id,
            idempotency_key="provenance-pin-trigger-" + pin_test_job_id,
            request_hash="3" * 64,
            workflow_name="video.vod",
            owner_principal=owner,
            project_id=project["id"],
            project_revision_id=revision["id"],
        )
        with self.assertRaisesRegex(DBAPIError, "Job ProjectRevision pin is immutable"):
            with self.repository._session.begin() as session:
                job_row = session.get(JobRecord, pin_test_job_id)
                job_row.project_revision_id = second_revision["id"]

        with self.assertRaises(DBAPIError):
            with self.repository._session.begin() as session:
                stage_row = session.get(StageRecord, stage.id)
                stage_row.operation_contract_version += 1

        self.assertEqual(provenance["asset_id"], output_asset["id"])
        self.assertEqual(provenance["project_revision_id"], revision["id"])
        self.assertEqual(provenance["attempt_id"], attempt_id)
        self.assertEqual(provenance["operation_id"], stage.operation)
        self.assertEqual(
            provenance["operation_contract_version"],
            stage.operation_contract_version,
        )
        self.assertEqual(
            provenance["parents"],
            [{
                "asset_id": parent_asset["id"],
                "content_sha256": "a" * 64,
            }],
        )
        fetched = self.repository.get_creative_asset_provenance(
            output_asset["id"], project["id"], owner
        )
        self.assertEqual(fetched["validation_evidence"]["status"], "PASSED")
        self.assertEqual(fetched["validation_evidence_sha256"],
                         provenance["validation_evidence_sha256"])
        with self.assertRaisesRegex(ValueError, "validation metrics must be finite numbers or booleans"):
            self.repository.create_creative_asset_provenance(
                output_asset["id"], revision["id"], "prompt-config-v3",
                [parent_asset["id"]],
                {
                    "validator_id": "video-qc",
                    "validator_version": "2.1",
                    "status": "PASSED",
                    "metrics": {"raw_log": "secret text must not be stored"},
                },
                owner,
            )
        with self.assertRaisesRegex(ValueError, "only passed validation evidence can be committed"):
            self.repository.create_creative_asset_provenance(
                output_asset["id"], revision["id"], "prompt-config-v3",
                [parent_asset["id"]],
                {
                    "validator_id": "video-qc",
                    "validator_version": "2.1",
                    "status": "FAILED",
                },
                owner,
            )
        with self.assertRaisesRegex(ValueError, "prompt_config_revision_id must be an opaque identifier"):
            self.repository.create_creative_asset_provenance(
                output_asset["id"], revision["id"], "prompt config raw text",
                [parent_asset["id"]],
                {
                    "validator_id": "video-qc",
                    "validator_version": "2.1",
                    "status": "PASSED",
                },
                owner,
            )

        with self.repository._session() as session:
            parent_key = session.execute(
                select(CreativeAssetProvenanceParentRecord.provenance_id).where(
                    CreativeAssetProvenanceParentRecord.provenance_id
                    == provenance["id"]
                )
            ).scalar_one()
        with self.assertRaises(DBAPIError):
            with self.repository._session.begin() as session:
                row = session.get(CreativeAssetProvenanceRecord, provenance["id"])
                row.prompt_config_revision_id = "tampered"
        with self.assertRaises(DBAPIError):
            with self.repository._session.begin() as session:
                row = session.get(
                    CreativeAssetProvenanceParentRecord,
                    (parent_key, parent_asset["id"]),
                )
                session.delete(row)
        with self.assertRaisesRegex(DBAPIError, "parent set is sealed"):
            with self.repository._session.begin() as session:
                session.execute(text(
                    "INSERT INTO workflow_creative_asset_provenance_parents "
                    "(provenance_id, project_id, tenant_id, parent_asset_id, "
                    "parent_content_sha256) VALUES (:provenance_id, :project_id, "
                    ":tenant_id, :parent_asset_id, :content_hash)"
                ), {
                    "provenance_id": provenance["id"],
                    "project_id": project["id"],
                    "tenant_id": tenant,
                    "parent_asset_id": parent_asset["id"],
                    "content_hash": "a" * 64,
                })

    def test_typed_project_entities_are_tenant_scoped_and_revision_pinned(self):
        tenant = "creative-entities-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant,
            scopes=["video.projects:create", "video.projects:write", "video.projects:read",
                    "video.jobs:create", "video.jobs:read"],
        )
        project = self.repository.create_creative_project(
            "Typed references", owner
        )
        project_id = project["id"]
        scene = self.repository.create_creative_scene(
            project_id, "Opening", owner, sort_order=1
        )
        shot = self.repository.create_creative_shot(
            project_id, scene["id"], "Wide shot", owner, sort_order=1
        )
        character = self.repository.create_creative_character(
            project_id, "Lead", owner, sort_order=1
        )

        job_id = str(uuid4())
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="creative-asset-" + job_id,
            request_hash="a" * 64,
            owner_principal=owner,
        )
        artifact_id = str(uuid4())
        with self.repository._session.begin() as session:
            session.add(ArtifactRecord(
                id=artifact_id,
                job_id=job_id,
                stage_id=None,
                attempt_id=None,
                artifact_type="image",
                logical_name="character-reference.png",
                uri="s3://test-bucket/opaque-artifact-key",
                media_type="image/png",
                size_bytes=4096,
                checksum_sha256="b" * 64,
                status="AVAILABLE",
                metadata_json={},
                created_at=utcnow(),
            ))
        asset = self.repository.create_creative_asset(
            project_id, artifact_id, "Character reference", "image", owner
        )

        revision = self.repository.create_creative_project_revision(
            project_id,
            {
                "title": "Opening scene",
                "references": {
                    "scenes": [scene["id"]],
                    "shots": [shot["id"]],
                    "characters": [character["id"]],
                    "assets": [asset["id"]],
                },
            },
            owner,
        )
        self.assertEqual(
            revision["content"]["references"]["shots"], [shot["id"]]
        )
        stored = self.repository.get_creative_project_revision(
            project_id, revision["revision_number"], owner
        )
        self.assertEqual(
            stored["content"]["references"]["assets"], [asset["id"]]
        )
        entities = self.repository.list_creative_project_entities(
            project_id, owner, limit=10
        )
        self.assertEqual([item["id"] for item in entities["scenes"]], [scene["id"]])
        with self.assertRaises(ValueError):
            self.repository.list_creative_project_entities(
                project_id, owner, limit=1001
            )
        self.assertEqual(entities["shots"][0]["scene_id"], scene["id"])
        self.assertEqual(entities["assets"][0]["content_sha256"], "b" * 64)

        renamed = self.repository.update_creative_project_entity(
            "scene", project_id, scene["id"], owner,
            name="Opening — renamed", sort_order=2,
        )
        self.assertEqual(renamed["id"], scene["id"])
        self.assertEqual(renamed["name"], "Opening — renamed")
        # The revision keeps its stable IDs even when presentation metadata changes.
        self.assertEqual(
            self.repository.get_creative_project_revision(
                project_id, revision["revision_number"], owner
            )["content"]["references"]["scenes"],
            [scene["id"]],
        )

        with self.assertRaises(DBAPIError):
            with self.repository._session.begin() as session:
                scene_row = session.get(CreativeSceneRecord, scene["id"])
                scene_row.id = str(uuid4())

        with self.repository._session() as session:
            reference_id = session.execute(
                select(CreativeProjectRevisionReferenceRecord.id).where(
                    CreativeProjectRevisionReferenceRecord.revision_id
                    == revision["id"]
                )
            ).scalars().first()
        with self.assertRaises(DBAPIError):
            with self.repository._session.begin() as session:
                reference = session.get(
                    CreativeProjectRevisionReferenceRecord, reference_id
                )
                session.delete(reference)

    def test_project_revision_rejects_cross_project_and_incomplete_shot_references(self):
        tenant = "creative-reference-boundary-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant,
            scopes=["video.projects:create", "video.projects:write", "video.projects:read"],
        )
        first = self.repository.create_creative_project("First", owner)
        second = self.repository.create_creative_project("Second", owner)
        foreign_scene = self.repository.create_creative_scene(
            second["id"], "Other project scene", owner
        )
        with self.assertRaises(AuthorizationError):
            self.repository.create_creative_project_revision(
                first["id"],
                {"references": {"scenes": [foreign_scene["id"]]}},
                owner,
            )

        scene = self.repository.create_creative_scene(first["id"], "Scene", owner)
        shot = self.repository.create_creative_shot(
            first["id"], scene["id"], "Shot", owner
        )
        with self.assertRaises(AuthorizationError):
            self.repository.create_creative_project_revision(
                first["id"],
                {"references": {"shots": [shot["id"]]}},
                owner,
            )
        with self.assertRaises(ValueError):
            self.repository.create_creative_project_revision(
                first["id"],
                {"references": {"scenes": [scene["id"], scene["id"]]}},
                owner,
            )

        empty_revision = self.repository.create_creative_project_revision(
            first["id"], {"title": "DB constraint target"}, owner
        )
        with self.assertRaises(DBAPIError):
            with self.repository._session.begin() as session:
                session.add(CreativeProjectRevisionReferenceRecord(
                    id=str(uuid4()),
                    revision_id=empty_revision["id"],
                    project_id=first["id"],
                    tenant_id=tenant,
                    scene_id=foreign_scene["id"],
                    created_at=utcnow(),
                ))

    def test_creative_asset_rejects_artifact_owned_by_another_tenant(self):
        owner = self.make_owner_principal(
            tenant="creative-asset-owner-" + str(uuid4()),
            scopes=["video.projects:create", "video.projects:write"],
        )
        foreign = self.make_owner_principal(
            tenant="creative-asset-foreign-" + str(uuid4()),
            scopes=["video.jobs:create"],
        )
        project = self.repository.create_creative_project("Asset project", owner)
        job_id = str(uuid4())
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="foreign-asset-" + job_id,
            request_hash="c" * 64,
            owner_principal=foreign,
        )
        artifact_id = str(uuid4())
        with self.repository._session.begin() as session:
            session.add(ArtifactRecord(
                id=artifact_id,
                job_id=job_id,
                artifact_type="image",
                logical_name="foreign.png",
                checksum_sha256="d" * 64,
                status="AVAILABLE",
                metadata_json={},
                created_at=utcnow(),
            ))
        with self.assertRaises(AuthorizationError):
            self.repository.create_creative_asset(
                project["id"], artifact_id, "Foreign asset", "image", owner
            )
        with self.assertRaises(DBAPIError):
            with self.repository._session.begin() as session:
                session.add(CreativeAssetRecord(
                    id=str(uuid4()),
                    project_id=project["id"],
                    tenant_id=owner.tenant_id,
                    artifact_id=artifact_id,
                    source_job_id=job_id,
                    name="Invalid cross-tenant asset",
                    asset_type="image",
                    content_sha256="d" * 64,
                    sort_order=0,
                    created_by_issuer=owner.issuer,
                    created_by_subject=owner.subject,
                    created_at=utcnow(),
                    updated_at=utcnow(),
                ))

    def test_creative_project_revisions_are_tenant_scoped_canonical_and_immutable(self):
        owner = self.make_owner_principal(
            tenant="creative-tenant-" + str(uuid4()),
            subject="creative-owner",
            scopes=["video.projects:create", "video.projects:write", "video.projects:read"],
        )
        project = self.repository.create_creative_project("  Feature Film  ", owner)
        self.assertEqual(project["name"], "Feature Film")
        first_content = {
            "title": "Feature Film",
            "scenes": [{"id": "scene-1", "shots": ["shot-1"]}],
            "creative_decisions": {"look": "natural"},
        }
        first = self.repository.create_creative_project_revision(project["id"], first_content, owner)
        reordered_content = {
            "creative_decisions": {"look": "natural"},
            "scenes": [{"shots": ["shot-1"], "id": "scene-1"}],
            "title": "Feature Film",
        }
        second = self.repository.create_creative_project_revision(project["id"], reordered_content, owner)
        self.assertEqual(first["revision_number"], 1)
        self.assertEqual(second["revision_number"], 2)
        self.assertEqual(first["content_sha256"], second["content_sha256"])
        project_snapshot = self.repository.get_creative_project(project["id"], owner)
        self.assertEqual(project_snapshot["latest_revision_number"], 2)
        projects = self.repository.list_creative_projects(owner, limit=10)
        self.assertIn(project["id"], [item["id"] for item in projects])
        revisions = self.repository.list_creative_project_revisions(
            project["id"], owner, limit=10
        )
        self.assertEqual(
            [item["revision_number"] for item in revisions], [2, 1]
        )
        with self.assertRaises(ValueError):
            self.repository.list_creative_projects(owner, limit=1001)
        loaded = self.repository.get_creative_project_revision(project["id"], 1, owner)
        self.assertEqual(loaded["content"], first_content)
        self.assertEqual(loaded["content_sha256"], first["content_sha256"])
        foreign = self.make_owner_principal(
            tenant="foreign-tenant-" + str(uuid4()), subject="foreign-owner",
            scopes=["video.projects:read", "video.projects:write"],
        )
        with self.assertRaises(AuthorizationError):
            self.repository.get_creative_project_revision(project["id"], 1, foreign)
        with self.assertRaises(AuthorizationError):
            self.repository.create_creative_project_revision(project["id"], {"title": "foreign"}, foreign)
        with self.assertRaises(DBAPIError):
            with self.repository._session.begin() as session:
                session.execute(
                    text("UPDATE workflow_creative_project_revisions SET content_sha256 = :digest WHERE id = :revision_id"),
                    {"digest": "0" * 64, "revision_id": first["id"]},
                )

    def test_creative_project_revision_rejects_non_json_and_missing_scope(self):
        owner = self.make_owner_principal(scopes=["video.projects:create", "video.projects:write"])
        project = self.repository.create_creative_project("Scoped", owner)
        with self.assertRaises(ValueError):
            self.repository.create_creative_project_revision(project["id"], {"invalid": float("nan")}, owner)
        for invalid_content in (
                {"scenes": {2: "B", 10: "A"}},
                {"scenes": [{"shots": {"nested": {1: "invalid"}}}]},
        ):
            with self.subTest(invalid_content=invalid_content):
                with self.assertRaisesRegex(ValueError, "keys must be strings"):
                    self.repository.create_creative_project_revision(
                        project["id"], invalid_content, owner
                    )
        without_scope = self.make_owner_principal(scopes=["video.projects:create"])
        with self.assertRaises(AuthorizationError):
            self.repository.create_creative_project_revision(project["id"], {"title": "No write"}, without_scope)
    def test_execution_plan_dependencies_are_normalized_and_same_workflow(self):
        job_id = str(uuid4())
        request = {
            "video": {"bucket": "source", "key": "input.mp4"},
            "playlists": [{
                "bucket": "output", "key": "master.m3u8", "protocol": "hls",
            }],
        }
        plan = build_vod_execution_plan(job_id, request)
        created = self.repository.create_job(
            job_id=job_id,
            idempotency_key="idem-plan-deps-{}".format(uuid4()),
            request_hash="b" * 64,
            workflow_name="video.vod",
            execution_plan=plan,
        )
        self.assertEqual(created, (job_id, True))

        with self.repository._session() as session:
            workflow = session.query(WorkflowRecord).filter_by(
                job_id=job_id
            ).one()
            stages = session.query(StageRecord).filter_by(
                workflow_id=workflow.id
            ).all()
            stage_by_key = {stage.stage_key: stage for stage in stages}
            edges = session.query(StageDependencyRecord).filter_by(
                workflow_id=workflow.id
            ).all()

        expected = {
            (node["stage_key"], dependency["stage_key"])
            for node in plan["nodes"]
            for dependency_node_id in node["depends_on"]
            for dependency in plan["nodes"]
            if dependency["node_id"] == dependency_node_id
        }
        actual = {
            (
                next(stage.stage_key for stage in stages if stage.id == edge.stage_id),
                next(
                    stage.stage_key for stage in stages
                    if stage.id == edge.depends_on_stage_id
                ),
            )
            for edge in edges
        }
        self.assertEqual(actual, expected)
        self.assertTrue(all(
            edge.workflow_id == workflow.id for edge in edges
        ))
        self.assertEqual(len(stage_by_key), len(plan["nodes"]))
        self.assertEqual(
            {(stage.stage_key, stage.operation) for stage in stages},
            {(node["stage_key"], node["operation"]) for node in plan["nodes"]},
        )

    def test_durable_node_completion_atomically_enqueues_continuation(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [
                {
                    "node_id": "check-input",
                    "operation": "video.input.check",
                    "stage_key": "check-input",
                    "depends_on": [],
                    "parameters": {},
                    "retry_policy": {
                        "max_attempts": 3,
                        "backoff": "exponential",
                        "initial_delay_seconds": 1,
                        "max_delay_seconds": 30,
                    },
                    "resource_profile": "control",
                },
                {
                    "node_id": "download-input",
                    "operation": "video.input.download",
                    "stage_key": "download-input",
                    "depends_on": ["check-input"],
                    "parameters": {},
                    "retry_policy": {
                        "max_attempts": 3,
                        "backoff": "exponential",
                        "initial_delay_seconds": 1,
                        "max_delay_seconds": 30,
                    },
                    "resource_profile": "probe",
                },
            ],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="durable-continuation-" + job_id,
            request_hash="d" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        attempt_id, _, token, _ = self.repository.claim_node_attempt(
            job_id, "check-input", lease_owner="workflow-worker"
        )
        self.assertTrue(self.repository.complete_node_attempt(
            job_id,
            "check-input",
            attempt_id,
            {"valid": True, "errors": []},
            lease_token=token,
        ))

        with self.repository._session() as session:
            rows = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id
                ).order_by(OutboxRecord.created_at, OutboxRecord.id)
            ).scalars().all()
            events = session.query(WorkflowEventRecord).filter_by(
                job_id=job_id,
                event_type="WORKFLOW_CONTINUATION_ENQUEUED",
            ).all()
        self.assertEqual(len(rows), 2)
        continuation = next(
            row for row in rows if row.dedupe_key.startswith("workflow.continue:")
        )
        self.assertEqual(continuation.state, "PENDING")
        self.assertEqual(continuation.event_type, "WORKFLOW_PLAN_DISPATCH")
        self.assertEqual(continuation.plan_fingerprint, execution_plan_sha256(plan))
        self.assertEqual(continuation.payload_json["job_id"], job_id)
        self.assertEqual(len(events), 1)

    def test_legacy_celery_completes_output_stages_without_faking_internal_nodes(self):
        job_id = str(uuid4())
        plan = build_vod_execution_plan(job_id, {
            "video": {"bucket": "source", "key": "input.mp4"},
            "playlists": [{
                "bucket": "output",
                "key": "master.m3u8",
                "protocol": "hls",
                "output_id": "p0",
            }],
        })
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="legacy-plan-{}".format(uuid4()),
            request_hash="c" * 64,
            workflow_name="video.vod",
            execution_plan=plan,
            execution_backend="legacy_celery",
        )
        output_node = next(
            node for node in plan["nodes"]
            if node["operation"] == "video.output.upload_directory"
        )
        output_key = output_node["stage_key"]
        attempt_id, _ = self.repository.start_attempt(
            job_id, output_key, execution_backend="celery",
            execution_ref="legacy-output-task",
        )
        self.repository.mark_validated(
            job_id, output_key, attempt_id,
            {"valid": True, "errors": []},
        )
        self.repository.start_publishing(job_id, output_key, attempt_id)
        self.repository.finish_stage(
            job_id, output_key, attempt_id, artifacts=[], metrics={},
        )

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], "FINISHED")
        self.assertEqual(snapshot["workflow"]["status"], "FINISHED")
        self.assertEqual(
            snapshot["workflow"]["execution_backend"], "legacy_celery"
        )
        self.assertEqual(
            next(stage for stage in snapshot["stages"]
                 if stage["key"] == output_key)["status"],
            "FINISHED",
        )
        internal = [
            stage for stage in snapshot["stages"]
            if stage["key"] != output_key
        ]
        self.assertTrue(internal)
        self.assertTrue(all(
            stage["status"] == "PENDING" and not stage["attempts"]
            for stage in internal
        ))

    def test_job_owner_is_persisted_and_authorized_by_tenant_and_subject(self):
        principal = self.make_owner_principal()
        job_id = str(uuid4())
        key = "idem-owned-{}".format(uuid4())
        created = self.repository.create_job(
            job_id, key, "a" * 64, owner_principal=principal
        )
        self.assertEqual(created, (job_id, True))
        with self.repository._session() as session:
            record = session.query(JobRecord).filter_by(id=job_id).one()
            self.assertEqual(record.owner_tenant_id, "tenant-a")
            self.assertEqual(record.owner_issuer, principal.issuer)
            self.assertEqual(record.owner_subject, "subject-1")

        self.assertTrue(self.repository.authorize_job_access(
            job_id, principal, "video.jobs:read"
        ))
        with self.assertRaises(AuthorizationError):
            self.repository.authorize_job_access(
                job_id, self.make_owner_principal(tenant="tenant-b"),
                "video.jobs:read",
            )
        with self.assertRaises(AuthorizationError):
            self.repository.authorize_job_access(
                job_id, self.make_owner_principal(subject="different-subject"),
                "video.jobs:read",
            )
        with self.assertRaises(AuthorizationError):
            self.repository.authorize_job_access(
                job_id, principal, "video.jobs:cancel"
            )

    def test_playback_session_access_requires_authenticated_job_owner(self):
        principal = self.make_owner_principal(scopes=[
            "video.jobs:create", "video.playback:write"
        ])
        job_id = str(uuid4())
        self.repository.create_job(
            job_id, "idem-playback-owner-" + job_id, "a" * 64,
            stage_specs=[{
                "stage_key": "p0",
                "operation": "video.package_and_publish",
            }],
            owner_principal=principal,
        )
        attempt_id, _ = self.repository.start_attempt(job_id, "p0")
        self.repository.mark_validated(
            job_id, "p0", attempt_id, {"valid": True, "errors": []}
        )
        self.repository.start_publishing(job_id, "p0", attempt_id)
        self.repository.finish_stage(
            job_id, "p0", attempt_id, artifacts=[{
                "artifact_type": "streaming_manifest",
                "logical_name": "master.m3u8",
                "uri": "s3://vod-output/auth/master.m3u8",
                "size_bytes": 12,
            }],
        )
        playback = self.repository.start_playback_session(job_id, "p0")
        session_id = playback["session_id"]

        self.assertTrue(self.repository.authorize_playback_session_access(
            session_id, principal, "video.playback:write"
        ))
        with self.assertRaises(AuthorizationError):
            self.repository.authorize_playback_session_access(
                session_id, self.make_owner_principal(
                    tenant="tenant-b",
                    scopes=["video.jobs:create", "video.playback:write"],
                ),
                "video.playback:write",
            )
        with self.assertRaises(AuthorizationError):
            self.repository.authorize_playback_session_access(
                session_id, self.make_owner_principal(
                    subject="other-subject",
                    scopes=["video.jobs:create", "video.playback:write"],
                ),
                "video.playback:write",
            )
        with self.assertRaises(AuthorizationError):
            self.repository.authorize_playback_session_access(
                session_id, self.make_owner_principal(), "video.playback:write"
            )
        with self.assertRaises(AuthorizationError):
            self.repository.authorize_playback_session_access(
                "missing-session", principal, "video.playback:write"
            )

    def test_running_node_failure_cannot_schedule_retry_after_job_failure(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "check-input",
                "operation": "video.input.check",
                "stage_key": "check-input",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "fixed",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 1,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="terminal-failure-" + job_id,
            request_hash="7" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        attempt_id, _, token, _ = self.repository.claim_node_attempt(
            job_id, "check-input", lease_owner="in-flight-worker"
        )
        with self.repository._session.begin() as session:
            job = session.get(JobRecord, job_id)
            job.state = JobState.FAILED.value

        self.assertFalse(self.repository.fail_attempt(
            job_id,
            "check-input",
            attempt_id,
            retryable=True,
            error_code="TRANSIENT",
            error_message="TimeoutError",
            lease_token=token,
            retry_after_seconds=30,
        ))
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            retry_rows = session.query(OutboxRecord).filter(
                OutboxRecord.job_id == job_id,
                OutboxRecord.dedupe_key.like("workflow.retry:%"),
            ).all()
        self.assertEqual(attempt.state, AttemptState.CANCELLED.value)
        self.assertEqual(retry_rows, [])

    def test_running_node_is_fenced_when_job_becomes_failed(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "check-input",
                "operation": "video.input.check",
                "stage_key": "check-input",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 2,
                    "backoff": "fixed",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 1,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="terminal-completion-" + job_id,
            request_hash="8" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        attempt_id, _, token, _ = self.repository.claim_node_attempt(
            job_id, "check-input", lease_owner="in-flight-worker"
        )
        with self.repository._session.begin() as session:
            job = session.get(JobRecord, job_id)
            job.state = JobState.FAILED.value

        self.assertFalse(self.repository.complete_node_attempt(
            job_id,
            "check-input",
            attempt_id,
            {"valid": True, "errors": []},
            lease_token=token,
        ))
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.FAILED.value)
        stage = next(item for item in snapshot["stages"] if item["key"] == "check-input")
        self.assertEqual(stage["status"], StageState.CANCELLED.value)
        self.assertEqual(stage["attempts"][-1]["status"], AttemptState.CANCELLED.value)

    def test_scheduler_does_not_advertise_lease_free_running_attempts(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "check-input",
                "operation": "video.input.check",
                "stage_key": "check-input",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 30,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="lease-free-running-" + job_id,
            request_hash="9" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        attempt_id, _, _, _ = self.repository.claim_node_attempt(
            job_id, "check-input", lease_owner="worker"
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_token_hash = None
            attempt.lease_expires_at = None
            attempt.lease_owner = None
            attempt.heartbeat_at = None

        self.assertEqual(self.repository.get_ready_node_ids(job_id), [])
        with self.assertRaises(StageAlreadyRunning):
            self.repository.claim_node_attempt(
                job_id, "check-input", lease_owner="replacement"
            )

    def test_expired_durable_attempts_are_discovered_for_scheduler_recovery(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "check-input",
                "operation": "video.input.check",
                "stage_key": "check-input",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 30,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="expired-scheduler-" + job_id,
            request_hash="8" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        attempt_id, _, _, _ = self.repository.claim_node_attempt(
            job_id, "check-input", lease_owner="crashed-worker"
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = utcnow() - timedelta(seconds=1)

        self.assertIn(
            job_id,
            self.repository.list_jobs_with_expired_attempts(limit=1000),
        )
        with self.assertRaisesRegex(ValueError, "limit must be between"):
            self.repository.list_jobs_with_expired_attempts(limit=0)

    def test_durable_retry_delay_is_enforced_and_has_due_outbox(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "check-input",
                "operation": "video.input.check",
                "stage_key": "check-input",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "fixed",
                    "initial_delay_seconds": 30,
                    "max_delay_seconds": 30,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="durable-retry-delay-" + job_id,
            request_hash="f" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        attempt_id, _, token, _ = self.repository.claim_node_attempt(
            job_id, "check-input", lease_owner="retry-worker"
        )
        self.assertTrue(self.repository.fail_attempt(
            job_id,
            "check-input",
            attempt_id,
            retryable=True,
            error_code="TRANSIENT_IO",
            error_message="TimeoutError",
            lease_token=token,
            retry_after_seconds=30,
        ))
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            retry_due = attempt.finished_at + timedelta(seconds=30)
            retry_rows = session.query(OutboxRecord).filter(
                OutboxRecord.job_id == job_id,
                OutboxRecord.dedupe_key.like("workflow.retry:%"),
            ).all()
        self.assertEqual(len(retry_rows), 1)
        database_retry_due = retry_rows[0].available_at
        if database_retry_due.tzinfo is None or database_retry_due.utcoffset() is None:
            database_retry_due = database_retry_due.replace(tzinfo=timezone.utc)
        if retry_due.tzinfo is None or retry_due.utcoffset() is None:
            retry_due = retry_due.replace(tzinfo=timezone.utc)
        self.assertEqual(database_retry_due, retry_due)

        self.assertEqual(
            self.repository.get_ready_node_ids(
                job_id, now=retry_due - timedelta(seconds=1)
            ),
            [],
        )
        self.assertEqual(
            self.repository.get_ready_node_ids(job_id, now=retry_due),
            ["check-input"],
        )
        with self.assertRaisesRegex(
                InvalidStateTransition, "retry delay has not elapsed"):
            self.repository.claim_node_attempt(
                job_id, "check-input", lease_owner="too-early-worker"
            )

        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.finished_at = utcnow() - timedelta(seconds=31)
        next_attempt_id, number, _, _ = self.repository.claim_node_attempt(
            job_id, "check-input", lease_owner="on-time-worker"
        )
        self.assertEqual(number, 2)
        self.assertNotEqual(next_attempt_id, attempt_id)

    def test_expired_durable_attempt_exhausts_persisted_retry_budget(self):
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "check-input",
                "operation": "video.input.check",
                "stage_key": "check-input",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 1,
                    "backoff": "fixed",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 1,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="lease-budget-" + job_id,
            request_hash="e" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        attempt_id, _, lease_token, _ = self.repository.claim_node_attempt(
            job_id, "check-input", lease_owner="worker-that-will-die"
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = utcnow() - timedelta(seconds=1)

        self.record_test_termination_receipt(
            job_id, "check-input", attempt_id, lease_token,
            "worker-that-will-die",
        )
        with self.assertRaises(InvalidStateTransition):
            self.repository.claim_node_attempt(
                job_id, "check-input", lease_owner="replacement-worker"
            )

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.FAILED.value)
        self.assertEqual(snapshot["workflow"]["status"], JobState.FAILED.value)
        stage = next(
            item for item in snapshot["stages"]
            if item["key"] == "check-input"
        )
        self.assertEqual(stage["status"], StageState.FAILED.value)
        self.assertEqual(stage["attempts"][-1]["status"], AttemptState.FAILED.value)
    def test_node_claim_rejects_terminal_jobs_without_creating_attempts(self):
        for terminal_state in (
                JobState.FAILED.value,
                JobState.FINISHED.value,
                JobState.CANCELLED.value):
            with self.subTest(job_state=terminal_state):
                job_id = self.create_job("terminal-node")
                with self.repository._session.begin() as session:
                    job = session.get(JobRecord, job_id)
                    job.state = terminal_state

                with self.assertRaisesRegex(
                        InvalidStateTransition, "terminal or missing Job"):
                    self.repository.claim_node_attempt(
                        job_id,
                        "terminal-node",
                        lease_owner="durable-worker",
                    )

                with self.repository._session() as session:
                    attempts = (
                        session.query(AttemptRecord)
                        .join(
                            StageRecord,
                            StageRecord.id == AttemptRecord.stage_id,
                        )
                        .join(
                            WorkflowRecord,
                            WorkflowRecord.id == StageRecord.workflow_id,
                        )
                        .filter(WorkflowRecord.job_id == job_id)
                        .count()
                    )
                self.assertEqual(attempts, 0)

    def test_attempt_lease_is_hashed_exclusive_and_renewable(self):
        job_id = self.create_job("p0")
        attempt_id, attempt_number, token, expires_at = (
            self.repository.claim_attempt(
                job_id,
                "p0",
                lease_owner="worker-a",
                lease_ttl_seconds=30,
                execution_ref="celery-task-1",
            )
        )

        self.assertEqual(attempt_number, 1)
        self.assertTrue(token)
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            self.assertEqual(attempt.lease_owner, "worker-a")
            self.assertNotEqual(attempt.lease_token_hash, token)
            self.assertEqual(attempt.heartbeat_at, attempt.started_at)
            self.assertGreater(attempt.lease_expires_at, attempt.started_at)

        with self.assertRaises(StageAlreadyRunning):
            self.repository.claim_attempt(
                job_id, "p0", lease_owner="worker-b"
            )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.renew_attempt_lease(
                job_id, "p0", attempt_id, "incorrect-token"
            )

        renewed_expiry = self.repository.renew_attempt_lease(
            job_id, "p0", attempt_id, token, lease_ttl_seconds=60
        )
        self.assertGreater(renewed_expiry, expires_at)

    def test_claim_leases_start_after_contended_job_lock_for_processing_and_publication(self):
        def hold_job_lock(job_id, release_delay=0.15):
            locked = threading.Event()
            release = threading.Event()
            errors = []

            def hold():
                try:
                    with self.repository._session.begin() as session:
                        session.execute(
                            select(JobRecord)
                            .where(JobRecord.id == job_id)
                            .with_for_update()
                        ).scalar_one()
                        locked.set()
                        release.wait(timeout=3)
                except Exception as exc:
                    errors.append(exc)

            holder = threading.Thread(target=hold)
            holder.start()
            self.assertTrue(locked.wait(timeout=2), "Job lock was not acquired")

            def release_after_ttl():
                threading.Event().wait(release_delay)
                release.set()

            releaser = threading.Thread(target=release_after_ttl)
            releaser.start()
            return holder, releaser, release, errors

        job_id = self.create_job("p0")
        holder, releaser, release, errors = hold_job_lock(job_id)
        try:
            processing_id, _, processing_token, processing_expiry = (
                self.repository.claim_attempt(
                    job_id, "p0", lease_owner="contended-processing",
                    lease_ttl_seconds=5.0,
                )
            )
        finally:
            release.set()
            holder.join(timeout=2)
            releaser.join(timeout=2)
        self.assertFalse(holder.is_alive())
        self.assertFalse(errors)
        self.assertGreater(processing_expiry, utcnow())
        self.repository.renew_attempt_lease(
            job_id, "p0", processing_id, processing_token,
            lease_ttl_seconds=30,
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )

        holder, releaser, release, errors = hold_job_lock(
            job_id, release_delay=0.75
        )
        try:
            publication_id, _, publication_token, publication_expiry = (
                self.repository.claim_publication_attempt(
                    job_id, "p0", lease_owner="contended-publication",
                    lease_ttl_seconds=0.5,
                    processing_attempt_id=processing_id,
                )
            )
        finally:
            release.set()
            holder.join(timeout=2)
            releaser.join(timeout=2)
        self.assertFalse(holder.is_alive())
        self.assertFalse(errors)
        self.assertGreater(publication_expiry, utcnow())
        self.repository.renew_attempt_lease(
            job_id, "p0", publication_id, publication_token,
            lease_ttl_seconds=30,
        )

    def test_expired_attempt_lease_is_recovered_and_old_worker_is_fenced(self):
        from unittest.mock import patch

        job_id = self.create_job("p0")
        old_id, old_number, old_token, expiry = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-old", lease_ttl_seconds=30
        )
        recovery_time = expiry + timedelta(seconds=1)

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=recovery_time):
            # This legacy Attempt has no capacity reservation requiring a
            # termination receipt. Lease expiry makes it retryable, while the
            # old token remains fenced from every subsequent write.
            self.repository.recover_expired_attempts(now=recovery_time)
            with self.repository._session() as session:
                recovered = session.get(AttemptRecord, old_id)
                self.assertEqual(recovered.state, AttemptState.RETRYABLE.value)
                self.assertIsNone(recovered.lease_token_hash)
            new_id, new_number, new_token, _ = self.repository.claim_attempt(
                job_id, "p0", lease_owner="worker-new", lease_ttl_seconds=60
            )

        self.assertEqual(old_number, 1)
        self.assertEqual(new_number, 2)
        self.assertNotEqual(old_id, new_id)
        with self.repository._session() as session:
            old_attempt = session.get(AttemptRecord, old_id)
            self.assertEqual(old_attempt.state, "RETRYABLE")
            self.assertEqual(old_attempt.error_code, "WORKER_LEASE_EXPIRED")

        with self.assertRaises(AttemptLeaseLost):
            self.repository.renew_attempt_lease(
                job_id, "p0", old_id, old_token
            )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.finish_stage(
                job_id, "p0", old_id, lease_token=old_token
            )

        with self.assertRaises(AttemptLeaseLost):
            self.repository.mark_validated(
                job_id, "p0", new_id,
                {"valid": True, "errors": []},
            )
        self.repository.mark_validated(
            job_id, "p0", new_id,
            {"valid": True, "errors": []},
            lease_token=new_token,
        )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.start_publishing(job_id, "p0", new_id)
        self.repository.start_publishing(
            job_id, "p0", new_id, lease_token=new_token
        )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.finish_stage(job_id, "p0", new_id)
        self.repository.finish_stage(
            job_id, "p0", new_id, lease_token=new_token
        )

    def test_expired_recovery_commits_when_retry_claim_is_rejected(self):
        from unittest.mock import patch

        job_id = str(uuid4())
        plan = build_vod_execution_plan(
            job_id,
            {
                "video": {"bucket": "source", "key": "input.mp4"},
                "playlists": [{
                    "bucket": "output",
                    "key": "master.m3u8",
                    "protocol": "hls",
                }],
            },
        )
        first_node = plan["nodes"][0]
        first_node["retry_policy"] = {
            "max_attempts": 3,
            "backoff": "fixed",
            "initial_delay_seconds": 60,
            "max_delay_seconds": 60,
        }
        owner = self.make_owner_principal(
            tenant="retry-recovery-" + str(uuid4())
        )
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="idem-recovery-{}".format(uuid4()),
            request_hash="c" * 64,
            workflow_name="video.vod",
            execution_plan=plan,
            owner_principal=owner,
            enqueue_dispatch=True,
            execution_backend="durable_vod_v1",
        )
        stage_key = first_node["stage_key"]
        attempt_id, _, lease_token, expiry = self.repository.claim_node_attempt(
            job_id, stage_key, lease_owner="worker-before-crash"
        )
        self.add_capacity_reservation_for_attempt(
            job_id, stage_key, attempt_id, lease_token,
            "worker-before-crash", expiry,
        )
        recovery_time = expiry + timedelta(seconds=1)

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=recovery_time):
            self.record_test_termination_receipt(
                job_id, stage_key, attempt_id, lease_token,
                "worker-before-crash", observed_at=recovery_time,
            )
            with self.assertRaisesRegex(
                    InvalidStateTransition, "retry delay has not elapsed"):
                self.repository.claim_node_attempt(
                    job_id, stage_key, lease_owner="worker-retry-too-early"
                )

        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.workflow_id == session.execute(
                        select(WorkflowRecord.id).where(
                            WorkflowRecord.job_id == job_id
                        )
                    ).scalar_one(),
                    StageRecord.stage_key == stage_key,
                )
            ).scalar_one()
            workflow_id = session.execute(
                select(WorkflowRecord.id).where(WorkflowRecord.job_id == job_id)
            ).scalar_one()
            outbox = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.event_type == "WORKFLOW_PLAN_DISPATCH",
                    OutboxRecord.dedupe_key == "workflow.retry:{}:{}".format(
                        workflow_id, attempt_id
                    ),
                )
            ).scalar_one()
            self.assertEqual(attempt.state, AttemptState.RETRYABLE.value)
            self.assertEqual(stage.status, StageState.RETRY_WAIT.value)
            self.assertEqual(
                outbox.available_at,
                attempt.finished_at + timedelta(seconds=60),
            )
            retry_not_before = outbox.available_at

        # Eligibility and the durable wake-up use the exact same timestamp.
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=retry_not_before + timedelta(seconds=1)):
            next_attempt = self.repository.claim_node_attempt(
                job_id, stage_key, lease_owner="worker-retry-after-delay"
            )
        self.assertEqual(next_attempt[1], 2)

    def test_expired_lease_recovery_is_bounded_and_resumable(self):
        from unittest.mock import patch

        job_ids = [self.create_job("p0"), self.create_job("p0")]
        attempts = []
        fixed_now = datetime(2000, 1, 1, tzinfo=timezone.utc)
        # Put these test leases before any unrelated stale rows that may remain
        # in the shared PostgreSQL CI database.
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=fixed_now):
            for index, job_id in enumerate(job_ids):
                attempt_id, _, token, expiry = self.repository.claim_attempt(
                    job_id,
                    "p0",
                    lease_owner="worker-{}".format(index),
                    lease_ttl_seconds=30,
                )
                attempts.append((
                    job_id, attempt_id, token, "worker-{}".format(index), expiry
                ))

        recovery_time = max(item[4] for item in attempts) + timedelta(seconds=1)
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=recovery_time):
            for job_id, attempt_id, token, worker_id, _expiry in attempts:
                self.record_test_termination_receipt(
                    job_id, "p0", attempt_id, token, worker_id,
                    observed_at=recovery_time,
                )
            self.assertEqual(
                self.repository.recover_expired_attempts(
                    now=recovery_time, limit=1
                ),
                1,
            )
            self.assertEqual(
                self.repository.recover_expired_attempts(
                    now=recovery_time, limit=1
                ),
                1,
            )
            self.assertEqual(
                self.repository.recover_expired_attempts(
                    now=recovery_time, limit=1
                ),
                0,
            )
        for job_id in job_ids:
            stage = self.repository.get_stage_snapshot(job_id, "p0")
            self.assertEqual(stage["status"], "RETRY_WAIT")
            self.assertEqual(stage["attempts"][0]["error_code"], "WORKER_LEASE_EXPIRED")

    def test_expired_attempt_lease_waits_for_termination_evidence_and_fences_old_worker(self):
        from unittest.mock import patch

        owner = self.make_owner_principal(
            tenant="termination-evidence-" + str(uuid4())
        )
        job_id = self.create_owned_job(["p0"], owner)
        old_id, old_number, old_token, expiry = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-old", lease_ttl_seconds=30
        )
        self.add_capacity_reservation_for_attempt(
            job_id, "p0", old_id, old_token, "worker-old", expiry
        )
        recovery_time = expiry + timedelta(seconds=1)

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=recovery_time):
            self.assertFalse(
                self.repository._recover_expired_attempt_for_stage(job_id, "p0")
            )
            with self.repository._session.begin() as session:
                enabled_pool_ids = session.query(CapacityPoolRecord.pool_id).filter(
                    CapacityPoolRecord.pool_kind == "CPU",
                    CapacityPoolRecord.enabled.is_(True),
                ).all()
                if enabled_pool_ids:
                    session.query(CapacityPoolRecord).filter(
                        CapacityPoolRecord.pool_id.in_([row[0] for row in enabled_pool_ids])
                    ).update(
                        {CapacityPoolRecord.enabled: False},
                        synchronize_session=False,
                    )
            try:
                with self.assertRaises(StageAlreadyRunning):
                    self.repository.claim_attempt(
                        job_id, "p0", lease_owner="worker-new", lease_ttl_seconds=60
                    )
            finally:
                if enabled_pool_ids:
                    with self.repository._session.begin() as session:
                        session.query(CapacityPoolRecord).filter(
                            CapacityPoolRecord.pool_id.in_([row[0] for row in enabled_pool_ids])
                        ).update(
                            {CapacityPoolRecord.enabled: True},
                            synchronize_session=False,
                        )
            with self.assertRaises(AttemptLeaseLost):
                self.repository.renew_attempt_lease(
                    job_id, "p0", old_id, old_token
                )
            with self.assertRaises(AttemptLeaseLost):
                self.repository.finish_stage(
                    job_id, "p0", old_id, lease_token=old_token
                )
            with self.assertRaises(AttemptLeaseLost):
                self.repository.mark_validated(
                    job_id, "p0", old_id,
                    {"valid": True, "errors": []},
                    lease_token=old_token,
                )
            with self.assertRaises(AttemptLeaseLost):
                self.repository.start_publishing(
                    job_id, "p0", old_id, lease_token=old_token
                )

        self.assertEqual(old_number, 1)
        with self.repository._session() as session:
            old_attempt = session.get(AttemptRecord, old_id)
            attempts = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.stage_id == old_attempt.stage_id
                )
            ).scalars().all()
            self.assertEqual(len(attempts), 1)
            self.assertEqual(old_attempt.state, AttemptState.RUNNING.value)
            self.assertEqual(
                old_attempt.lease_token_hash,
                hashlib.sha256(old_token.encode("utf-8")).hexdigest(),
            )
            self.assertIsNone(old_attempt.error_code)

    def test_expired_attempt_waits_for_termination_evidence_before_retry(self):
        from unittest.mock import patch

        job_id = str(uuid4())
        plan = build_vod_execution_plan(
            job_id,
            {
                "video": {"bucket": "source", "key": "input.mp4"},
                "playlists": [{
                    "bucket": "output",
                    "key": "master.m3u8",
                    "protocol": "hls",
                }],
            },
        )
        first_node = plan["nodes"][0]
        first_node["retry_policy"] = {
            "max_attempts": 3,
            "backoff": "fixed",
            "initial_delay_seconds": 60,
            "max_delay_seconds": 60,
        }
        owner = self.make_owner_principal(
            tenant="termination-evidence-retry-" + str(uuid4())
        )
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="idem-recovery-{}".format(uuid4()),
            request_hash="c" * 64,
            workflow_name="video.vod",
            execution_plan=plan,
            owner_principal=owner,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        stage_key = first_node["stage_key"]
        attempt_id, _, lease_token, expiry = self.repository.claim_node_attempt(
            job_id, stage_key, lease_owner="worker-before-crash"
        )
        self.add_capacity_reservation_for_attempt(
            job_id, stage_key, attempt_id, lease_token,
            "worker-before-crash", expiry,
        )
        recovery_time = expiry + timedelta(seconds=1)

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=recovery_time):
            self.assertFalse(
                self.repository._recover_expired_attempt_for_stage(
                    job_id, stage_key
                )
            )
            with self.assertRaises(StageAlreadyRunning):
                self.repository.claim_node_attempt(
                    job_id, stage_key, lease_owner="worker-retry-too-early"
                )

        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.workflow_id == session.execute(
                        select(WorkflowRecord.id).where(
                            WorkflowRecord.job_id == job_id
                        )
                    ).scalar_one(),
                    StageRecord.stage_key == stage_key,
                )
            ).scalar_one()
            retry_outboxes = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.dedupe_key.like("workflow.retry:%"),
                )
            ).scalars().all()
            self.assertEqual(attempt.state, AttemptState.RUNNING.value)
            self.assertEqual(
                attempt.lease_token_hash,
                hashlib.sha256(lease_token.encode("utf-8")).hexdigest(),
            )
            self.assertEqual(stage.status, StageState.PROCESSING.value)
            self.assertEqual(retry_outboxes, [])

    def test_expired_recovery_never_retries_or_rewrites_terminal_jobs(self):
        from unittest.mock import patch

        for terminal_state in (
                JobState.CANCELLED,
                JobState.FAILED,
                JobState.FINISHED):
            with self.subTest(job_state=terminal_state.value):
                job_id = self.create_job("p0")
                attempt_id, _, _, expiry = self.repository.claim_attempt(
                    job_id, "p0", lease_owner="worker-terminal-recovery"
                )
                with self.repository._session.begin() as session:
                    job = session.get(JobRecord, job_id)
                    job.state = terminal_state.value
                    job.version += 1

                recovery_time = expiry + timedelta(seconds=1)
                with patch(
                        "video_streaming.workflows.repository.utcnow",
                        return_value=recovery_time):
                    with self.assertRaises(InvalidStateTransition):
                        self.repository.claim_attempt(
                            job_id, "p0", lease_owner="claim-after-terminal"
                        )

                with self.repository._session() as session:
                    job = session.get(JobRecord, job_id)
                    attempt = session.get(AttemptRecord, attempt_id)
                    workflow = session.execute(
                        select(WorkflowRecord).where(
                            WorkflowRecord.job_id == job_id
                        )
                    ).scalar_one()
                    stage = session.execute(
                        select(StageRecord).where(
                            StageRecord.workflow_id == workflow.id
                        )
                    ).scalar_one()
                    retry_count = session.execute(
                        select(func.count()).select_from(OutboxRecord).where(
                            OutboxRecord.job_id == job_id,
                            OutboxRecord.event_type == "WORKFLOW_PLAN_DISPATCH",
                        )
                    ).scalar_one()
                    self.assertEqual(job.state, terminal_state.value)
                    self.assertEqual(attempt.state, AttemptState.CANCELLED.value)
                    self.assertEqual(stage.status, StageState.CANCELLED.value)
                    self.assertEqual(retry_count, 0)

    def test_expired_processing_attempt_invalidates_its_validation_report(self):
        from unittest.mock import patch

        job_id = self.create_job("p0")
        processing_id, _, processing_token, expiry = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-validation-interrupted"
        )
        self.repository.mark_validated(
            job_id,
            "p0",
            processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
            complete_attempt=False,
        )
        recovery_time = expiry + timedelta(seconds=1)

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=recovery_time):
            self.record_test_termination_receipt(
                job_id, "p0", processing_id, processing_token,
                "worker-validation-interrupted", observed_at=recovery_time,
            )
            replacement = self.repository.claim_attempt(
                job_id, "p0", lease_owner="worker-reprocessing"
            )

        with self.repository._session() as session:
            report = session.execute(
                select(ArtifactRecord).where(
                    ArtifactRecord.stage_id == session.execute(
                        select(StageRecord.id).join(
                            WorkflowRecord,
                            StageRecord.workflow_id == WorkflowRecord.id,
                        ).where(
                            WorkflowRecord.job_id == job_id,
                            StageRecord.stage_key == "p0",
                        )
                    ).scalar_one(),
                    ArtifactRecord.attempt_id == processing_id,
                    ArtifactRecord.logical_name == "validation-report",
                )
            ).scalar_one()
            old_attempt = session.get(AttemptRecord, processing_id)
            self.assertEqual(report.status, "INVALIDATED")
            self.assertEqual(old_attempt.state, AttemptState.RETRYABLE.value)
        self.assertNotEqual(replacement[0], processing_id)

    def test_expired_publication_attempt_preserves_successful_processing_report(self):
        from unittest.mock import patch

        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-processing-complete"
        )
        self.repository.complete_processing_attempt(
            job_id,
            "p0",
            processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )
        publication_id, _, publication_token, expiry = (
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="worker-publication-interrupted",
                processing_attempt_id=processing_id,
            )
        )
        self.repository.start_publishing(
            job_id, "p0", publication_id, lease_token=publication_token
        )
        recovery_time = expiry + timedelta(seconds=1)

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=recovery_time):
            self.record_test_termination_receipt(
                job_id, "p0", publication_id, publication_token,
                "worker-publication-interrupted", observed_at=recovery_time,
            )
            replacement = self.repository.claim_publication_attempt(
                job_id,
                "p0",
                lease_owner="worker-publication-retry",
                processing_attempt_id=processing_id,
            )

        with self.repository._session() as session:
            report = session.execute(
                select(ArtifactRecord).where(
                    ArtifactRecord.attempt_id == processing_id,
                    ArtifactRecord.logical_name == "validation-report",
                )
            ).scalar_one()
            expired_publication = session.get(AttemptRecord, publication_id)
            self.assertEqual(report.status, "AVAILABLE")
            self.assertEqual(
                expired_publication.state, AttemptState.RETRYABLE.value
            )
        self.assertNotEqual(replacement[0], publication_id)

    def test_age_based_recovery_never_expires_a_live_leased_attempt(self):
        job_id = self.create_job("p0")
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-live", lease_ttl_seconds=600
        )

        recovered = self.repository.recover_stale_attempts(
            older_than=utcnow() + timedelta(days=1)
        )
        self.assertEqual(recovered, 0)
        self.assertTrue(self.repository.renew_attempt_lease(
            job_id, "p0", attempt_id, token
        ))

    def test_concurrent_attempt_claims_have_one_winner(self):
        job_id = self.create_job("p0")
        barrier = threading.Barrier(2)
        outcomes = []
        lock = threading.Lock()

        def claim(worker_name):
            barrier.wait()
            try:
                result = self.repository.claim_attempt(
                    job_id,
                    "p0",
                    lease_owner=worker_name,
                    lease_ttl_seconds=60,
                    execution_ref="task-{}".format(worker_name),
                )
                outcome = ("claimed", result[0])
            except StageAlreadyRunning:
                outcome = ("busy", worker_name)
            with lock:
                outcomes.append(outcome)

        workers = [
            threading.Thread(target=claim, args=("worker-a",)),
            threading.Thread(target=claim, args=("worker-b",)),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(
            sorted(item[0] for item in outcomes),
            ["busy", "claimed"],
        )

    def test_legacy_unowned_job_remains_unowned_and_is_not_authorized(self):
        job_id = self.create_job()
        with self.repository._session() as session:
            record = session.query(JobRecord).filter_by(id=job_id).one()
            self.assertIsNone(record.owner_tenant_id)
            self.assertIsNone(record.owner_issuer)
            self.assertIsNone(record.owner_subject)

        with self.assertRaises(AuthorizationError):
            self.repository.authorize_job_access(
                job_id, self.make_owner_principal(), "video.jobs:read"
            )

    def test_idempotent_replay_of_owned_job_requires_principal(self):
        principal = self.make_owner_principal()
        job_id = str(uuid4())
        key = "idem-owner-anonymous-replay-{}".format(uuid4())
        self.repository.create_job(
            job_id, key, "c" * 64, owner_principal=principal
        )
        with self.assertRaises(AuthorizationError):
            self.repository.create_job(
                str(uuid4()), key, "c" * 64
            )

    def test_idempotent_replay_cannot_cross_owner_boundary(self):
        principal = self.make_owner_principal()
        job_id = str(uuid4())
        key = "idem-owner-replay-{}".format(uuid4())
        self.repository.create_job(
            job_id, key, "b" * 64, owner_principal=principal
        )
        with self.assertRaises(AuthorizationError):
            self.repository.create_job(
                str(uuid4()), key, "b" * 64,
                owner_principal=self.make_owner_principal(tenant="tenant-b"),
            )

    def test_idempotent_create_returns_same_durable_job(self):
        job_id = str(uuid4())
        key = "idem-{}".format(uuid4())
        specs = [{
            "stage_key": "p0",
            "operation": "video.package_and_publish",
        }]
        first = self.repository.create_job(
            job_id, key, "b" * 64, stage_specs=specs
        )
        replay = self.repository.create_job(
            str(uuid4()), key, "b" * 64, stage_specs=specs
        )
        self.assertEqual(first, (job_id, True))
        self.assertEqual(replay, (job_id, False))

        with self.assertRaises(IdempotencyConflict):
            self.repository.create_job(
                str(uuid4()), key, "c" * 64, stage_specs=specs
            )

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(len(snapshot["stages"]), 1)


    def build_plan(self, job_id, output_key="master.m3u8"):
        return build_vod_execution_plan(
            job_id,
            {
                "video": {"bucket": "input-media", "key": "source.mp4"},
                "playlists": [{
                    "bucket": "output-media",
                    "key": output_key,
                    "protocol": "hls",
                    "quality_names": ["360p"],
                    "use_watermark": False,
                    "dont_replace": False,
                    "create_bucket": False,
                }],
                "thumbnails": [],
            },
            workflow_version="vod-v1",
        )

    def test_execution_plan_is_persisted_atomically_with_workflow_and_stages(self):
        job_id = str(uuid4())
        plan = self.build_plan(job_id)
        returned_id, created = self.repository.create_job(
            job_id,
            "idem-plan-{}".format(uuid4()),
            "e" * 64,
            workflow_name="video.vod",
            execution_plan=plan,
            stage_specs=[{
                "stage_key": node["stage_key"],
                "operation": node["operation"],
                "input": {"webhook_url": "https://must-not-be-persisted.invalid"},
            } for node in plan["nodes"]],
        )

        self.assertEqual((returned_id, created), (job_id, True))
        persisted = self.repository.get_execution_plan(job_id)
        self.assertIsNotNone(persisted)
        self.assertEqual(persisted["plan"], plan)
        self.assertEqual(persisted["schema_version"], plan["schema_version"])
        self.assertEqual(persisted["workflow_version"], "vod-v1")
        self.assertEqual(persisted["fingerprint"], execution_plan_sha256(plan))

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["workflow"]["execution_plan_fingerprint"], persisted["fingerprint"])
        self.assertNotIn("execution_plan", snapshot["workflow"])
        self.assertEqual(
            [(stage["key"], stage["operation"]) for stage in snapshot["stages"]],
            [(node["stage_key"], node["operation"]) for node in plan["nodes"]],
        )
        self.assertTrue(all(not stage["input"] for stage in snapshot["stages"]))
        created_event = snapshot["events"][0]
        self.assertEqual(created_event["type"], "JOB_CREATED")
        self.assertEqual(created_event["payload"]["execution_plan_fingerprint"], persisted["fingerprint"])

    def test_idempotent_replay_rejects_a_different_execution_plan(self):
        job_id = str(uuid4())
        key = "idem-plan-conflict-{}".format(uuid4())
        self.repository.create_job(
            job_id, key, "f" * 64, execution_plan=self.build_plan(job_id)
        )

        with self.assertRaises(IdempotencyConflict):
            self.repository.create_job(
                job_id,
                key,
                "f" * 64,
                execution_plan=self.build_plan(job_id, "different/master.m3u8"),
            )

        persisted = self.repository.get_execution_plan(job_id)
        self.assertEqual(persisted["fingerprint"], execution_plan_sha256(self.build_plan(job_id)))



    def test_in_flight_job_rejects_workflow_version_upgrade(self):
        job_id = str(uuid4())
        key = "creative-version-pin-{}".format(uuid4())
        request_hash = "9" * 64
        accepted_plan = self.build_plan(job_id)
        accepted_plan["workflow_version"] = "creative-v1"

        self.repository.create_job(
            job_id,
            key,
            request_hash,
            execution_plan=accepted_plan,
        )

        upgraded_plan = dict(accepted_plan)
        upgraded_plan["workflow_version"] = "creative-v2"
        with self.assertRaises(IdempotencyConflict):
            self.repository.create_job(
                job_id,
                key,
                request_hash,
                execution_plan=upgraded_plan,
            )

        pinned = self.repository.get_execution_plan(job_id)
        self.assertEqual(pinned["workflow_version"], "creative-v1")
        self.assertEqual(pinned["plan"], accepted_plan)
        self.assertEqual(
            pinned["fingerprint"],
            execution_plan_sha256(accepted_plan),
        )

    def test_idempotent_plan_replay_rebinds_generated_job_id(self):
        original_job_id = str(uuid4())
        key = "idem-plan-generated-id-{}".format(uuid4())
        self.repository.create_job(
            original_job_id,
            key,
            "4" * 64,
            execution_plan=self.build_plan(original_job_id),
        )

        retry_job_id = str(uuid4())
        replay_id, created = self.repository.create_job(
            retry_job_id,
            key,
            "4" * 64,
            execution_plan=self.build_plan(retry_job_id),
        )

        self.assertEqual((replay_id, created), (original_job_id, False))
        self.assertEqual(
            self.repository.get_execution_plan(original_job_id)["fingerprint"],
            execution_plan_sha256(self.build_plan(original_job_id)),
        )

    def test_execution_plan_fingerprint_detects_persisted_mutation(self):
        job_id = str(uuid4())
        self.repository.create_job(
            job_id,
            "idem-plan-tamper-{}".format(uuid4()),
            "3" * 64,
            execution_plan=self.build_plan(job_id),
        )

        with self.repository._session.begin() as session:
            workflow = session.query(WorkflowRecord).filter_by(
                job_id=job_id
            ).one()
            mutated_plan = dict(workflow.execution_plan_json)
            mutated_plan["workflow_version"] = "tampered"
            workflow.execution_plan_json = mutated_plan

        with self.assertRaisesRegex(
                RuntimeError, "execution plan fingerprint mismatch"):
            self.repository.get_execution_plan(job_id)

        with self.assertRaisesRegex(
                RuntimeError, "execution plan fingerprint mismatch"):
            self.repository.get_job_snapshot(job_id)


    def test_execution_plan_denormalized_metadata_tampering_is_detected(self):
        job_id = str(uuid4())
        self.repository.create_job(
            job_id,
            "idem-plan-metadata-tamper-{}".format(uuid4()),
            "5" * 64,
            execution_plan=self.build_plan(job_id),
        )

        with self.repository._session.begin() as session:
            workflow = session.query(WorkflowRecord).filter_by(
                job_id=job_id
            ).one()
            workflow.workflow_version = "tampered"

        with self.assertRaisesRegex(
                RuntimeError, "execution plan metadata mismatch"):
            self.repository.get_execution_plan(job_id)

        with self.assertRaisesRegex(
                RuntimeError, "execution plan metadata mismatch"):
            self.repository.get_job_snapshot(job_id)

    def test_legacy_idempotent_replay_does_not_mutate_accepted_workflow(self):
        job_id = str(uuid4())
        key = "idem-legacy-plan-{}".format(uuid4())
        self.repository.create_job(job_id, key, "1" * 64)

        replay_id, created = self.repository.create_job(
            str(uuid4()),
            key,
            "1" * 64,
            execution_plan=self.build_plan(job_id),
        )

        self.assertEqual((replay_id, created), (job_id, False))
        self.assertIsNone(self.repository.get_execution_plan(job_id))

    def test_execution_plan_and_stage_projection_must_match(self):
        job_id = str(uuid4())
        plan = self.build_plan(job_id)
        with self.assertRaises(ValueError):
            self.repository.create_job(
                job_id,
                "idem-plan-stage-mismatch-{}".format(uuid4()),
                "2" * 64,
                execution_plan=plan,
                stage_specs=[{
                    "stage_key": "wrong-stage",
                    "operation": "video.hls.package",
                }],
            )
        self.assertIsNone(self.repository.get_job_snapshot(job_id))

    def test_state_machine_persists_validation_artifact_and_cost_metrics(self):
        job_id = self.create_job("p0")
        attempt_id, attempt_number = self.repository.start_attempt(
            job_id, "p0", execution_backend="test-worker", execution_ref="task-1"
        )
        with self.assertRaises(StageAlreadyRunning):
            self.repository.start_attempt(
                job_id, "p0",
                execution_backend="test-worker",
                execution_ref="duplicate-task",
            )

        report = {
            "protocol": "hls",
            "valid": True,
            "renditions": ["variant_360p.m3u8"],
            "segments": 3,
            "errors": [],
        }
        self.repository.mark_validated(job_id, "p0", attempt_id, report)
        self.repository.start_publishing(job_id, "p0", attempt_id)
        self.repository.finish_stage(
            job_id,
            "p0",
            attempt_id,
            artifacts=[{
                "artifact_type": "streaming_manifest",
                "logical_name": "master-playlist",
                "uri": "s3://video-output/jobs/{}/master.m3u8".format(job_id),
                "media_type": "application/vnd.apple.mpegurl",
                "size_bytes": 512,
            }],
            metrics={
                "cpu_seconds": 4.0,
                "duration_ms": 5000,
                "peak_memory_bytes": 256 * 1024 * 1024,
                "input_bytes": 1024,
                "output_bytes": 2048,
            },
            pricing={
                "model_id": "test-pricing-v1",
                "currency": "USD",
                "cpu_per_second": 0.001,
                "memory_gb_second": 0.0001,
                "storage_gb": 0.02,
            },
        )

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], "FINISHED")
        stage = snapshot["stages"][0]
        self.assertEqual(stage["status"], StageState.FINISHED.value)
        self.assertEqual(stage["attempts"][0]["backend"], "test-worker")
        self.assertGreater(stage["attempts"][0]["duration_ms"], 0)
        self.assertEqual(stage["attempts"][0]["cpu_seconds"], 4.0)
        self.assertEqual(stage["attempts"][0]["input_bytes"], 1024)
        self.assertEqual(stage["attempts"][0]["output_bytes"], 2048)
        self.assertGreater(stage["attempts"][0]["estimated_cost"], 0)
        reports = [
            artifact for artifact in stage["artifacts"]
            if artifact["type"] == "validation_report"
        ]
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["metadata"], report)
        event_types = [event["type"] for event in snapshot["events"]]
        self.assertEqual(
            event_types,
            [
                "JOB_CREATED",
                "STAGE_ATTEMPT_STARTED",
                "STAGE_VALIDATED",
                "STAGE_PUBLISHING",
                "STAGE_FINISHED",
                "JOB_FINISHED",
            ],
        )

    def test_forbidden_transition_cannot_skip_validation(self):
        job_id = self.create_job("p0")
        attempt_id, _ = self.repository.start_attempt(job_id, "p0")
        with self.assertRaises(InvalidStateTransition):
            self.repository.start_publishing(job_id, "p0", attempt_id)

    def test_retry_creates_a_new_attempt_and_recovery_survives_worker_loss(self):
        job_id = self.create_job("p0")
        first_id, first_number = self.repository.start_attempt(job_id, "p0")
        self.repository.fail_attempt(
            job_id, "p0", first_id, retryable=True,
            error_code="TRANSIENT_UPLOAD_FAILURE",
        )
        second_id, second_number = self.repository.start_attempt(job_id, "p0")
        self.assertNotEqual(first_id, second_id)
        self.assertEqual(second_number, first_number + 1)

        recovered = self.repository.recover_stale_attempts(
            utcnow() + timedelta(seconds=1)
        )
        # The PostgreSQL CI database is shared by tests in this process; other
        # tests can intentionally leave a running attempt to test transitions.
        # Assert recovery for this job, not a global count across all test jobs.
        self.assertGreaterEqual(recovered, 1)
        recovered_stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(recovered_stage["status"], "RETRY_WAIT")
        third_id, third_number = self.repository.start_attempt(job_id, "p0")
        self.assertNotEqual(second_id, third_id)
        self.assertEqual(third_number, second_number + 1)

        snapshot = self.repository.get_job_snapshot(job_id)
        event_types = [event["type"] for event in snapshot["events"]]
        self.assertIn("ATTEMPT_RETRYABLE", event_types)
        self.assertIn("ATTEMPT_RECOVERED", event_types)
        self.assertEqual(
            event_types.count("STAGE_ATTEMPT_STARTED"), 3
        )

    def test_playback_qoe_events_are_idempotent_and_correlate_with_stage_cost(self):
        job_id = self.create_job("p0")
        attempt_id, _ = self.repository.start_attempt(job_id, "p0")
        self.repository.mark_validated(
            job_id, "p0", attempt_id,
            {"valid": True, "errors": []},
        )
        self.repository.start_publishing(job_id, "p0", attempt_id)
        self.repository.finish_stage(
            job_id,
            "p0",
            attempt_id,
            artifacts=[{
                "artifact_type": "streaming_manifest",
                "logical_name": "master.m3u8",
                "uri": "s3://vod-output/qoe/master.m3u8",
                "media_type": "application/vnd.apple.mpegurl",
                "size_bytes": 128,
            }],
            metrics={
                "cpu_seconds": 3.0,
                "duration_ms": 4200,
                "peak_memory_bytes": 128 * 1024 * 1024,
                "input_bytes": 4096,
                "output_bytes": 8192,
                "artifact_count": 1,
            },
            pricing={
                "model_id": "relative-resource-index-v1",
                "currency": "RUNIT",
                "cpu_per_second": 1.0,
                "memory_gb_second": 0.25,
                "storage_gb": 0.01,
            },
        )

        session = self.repository.start_playback_session(
            job_id, "p0", client_version="player-test/1.0"
        )
        self.assertTrue(session["session_id"])
        self.assertTrue(session["session_token"])
        snapshot = self.repository.get_job_snapshot(job_id)
        manifest_artifact = next(
            artifact
            for artifact in snapshot["stages"][0]["artifacts"]
            if artifact["type"] == "streaming_manifest"
        )
        self.assertEqual(
            session["manifest_artifact_id"], manifest_artifact["id"]
        )

        with self.assertRaises(PermissionError):
            self.repository.record_playback_event(
                session["session_id"],
                "incorrect-session-token",
                "bad-token-event",
                "PLAYBACK_STARTED",
                startup_ms=700,
            )
        with self.assertRaises(ValueError):
            self.repository.record_playback_event(
                session["session_id"],
                session["session_token"],
                "buffer-end-without-start",
                "BUFFERING_ENDED",
            )

        started = self.repository.record_playback_event(
            session["session_id"],
            session["session_token"],
            "player-event-1",
            "PLAYBACK_STARTED",
            startup_ms=700,
            client_version="player-test/1.0",
        )
        self.assertFalse(started["duplicate"])
        replayed = self.repository.record_playback_event(
            session["session_id"],
            session["session_token"],
            "player-event-1",
            "PLAYBACK_STARTED",
            startup_ms=700,
            client_version="player-test/1.0",
        )
        self.assertTrue(replayed["duplicate"])
        with self.assertRaises(ValueError):
            self.repository.record_playback_event(
                session["session_id"],
                session["session_token"],
                "player-event-1",
                "PLAYBACK_STARTED",
                startup_ms=701,
                client_version="player-test/1.0",
            )
        with self.assertRaises(ValueError):
            self.repository.record_playback_event(
                session["session_id"],
                session["session_token"],
                "player-event-1",
                "DECODER_ERROR",
                error_code="TEST_ERROR",
            )

        self.repository.record_playback_event(
            session["session_id"],
            session["session_token"],
            "player-event-2",
            "BUFFERING_STARTED",
        )
        buffering = self.repository.record_playback_event(
            session["session_id"],
            session["session_token"],
            "player-event-3",
            "BUFFERING_ENDED",
        )
        self.assertEqual(buffering["rebuffer_count"], 1)

        decoder = self.repository.record_playback_event(
            session["session_id"],
            session["session_token"],
            "player-event-4",
            "DECODER_ERROR",
            error_code="DECODE_H264_REFERENCE",
            decoder="test-decoder",
        )
        self.assertEqual(decoder["decoder_error_count"], 1)

        ended = self.repository.record_playback_event(
            session["session_id"],
            session["session_token"],
            "player-event-5",
            "PLAYBACK_ENDED",
        )
        self.assertEqual(ended["status"], "ENDED")
        self.assertTrue(
            self.repository.record_playback_event(
                session["session_id"],
                session["session_token"],
                "player-event-5",
                "PLAYBACK_ENDED",
            )["duplicate"]
        )

        report = self.repository.get_playback_qoe_report(job_id, "p0")
        self.assertEqual(report["session_count"], 1)
        self.assertEqual(report["playback_started_count"], 1)
        self.assertEqual(report["average_startup_ms"], 700)
        self.assertEqual(report["rebuffer_count"], 1)
        self.assertGreaterEqual(report["total_buffering_ms"], 0)
        self.assertEqual(report["decoder_error_count"], 1)
        self.assertEqual(report["total_cpu_seconds"], 3.0)
        self.assertGreater(report["total_estimated_cost"], 0)
        self.assertEqual(report["cost_currency"], "RUNIT")
        self.assertEqual(
            report["pricing_model_id"], "relative-resource-index-v1"
        )


    def test_active_buffering_interval_is_included_in_live_qoe_report(self):
        from datetime import timedelta
        from unittest.mock import patch

        job_id = self.create_job("p0")
        attempt_id, _ = self.repository.start_attempt(job_id, "p0")
        self.repository.mark_validated(
            job_id, "p0", attempt_id, {"valid": True, "errors": []}
        )
        self.repository.start_publishing(job_id, "p0", attempt_id)
        self.repository.finish_stage(
            job_id, "p0", attempt_id,
            artifacts=[{
                "artifact_type": "streaming_manifest",
                "logical_name": "master.m3u8",
                "uri": "s3://vod-output/live-qoe/master.m3u8",
                "media_type": "application/vnd.apple.mpegurl",
                "size_bytes": 128,
            }],
        )
        playback = self.repository.start_playback_session(job_id, "p0")
        base = utcnow() + timedelta(seconds=5)

        with patch("video_streaming.workflows.repository.utcnow",
                   return_value=base):
            self.repository.record_playback_event(
                playback["session_id"], playback["session_token"],
                "live-start", "PLAYBACK_STARTED", startup_ms=400,
            )
        with patch("video_streaming.workflows.repository.utcnow",
                   return_value=base + timedelta(seconds=10)):
            self.repository.record_playback_event(
                playback["session_id"], playback["session_token"],
                "live-buffer-start", "BUFFERING_STARTED",
            )
        with patch("video_streaming.workflows.repository.utcnow",
                   return_value=base + timedelta(seconds=15)):
            report = self.repository.get_playback_qoe_report(job_id, "p0")

        self.assertEqual(report["total_buffering_ms"], 5000)
        self.assertEqual(report["rebuffer_count"], 1)
        self.assertAlmostEqual(
            report["buffering_ratio_percent"], 100.0 / 3.0, places=2
        )

    def test_cost_total_is_unknown_when_any_attempt_is_unpriced(self):
        job_id = self.create_job("p0")
        first_attempt, _ = self.repository.start_attempt(job_id, "p0")
        self.repository.fail_attempt(
            job_id, "p0", first_attempt, retryable=True,
            error_code="WORKER_LOST",
            metrics={"cpu_seconds": 2.0},
        )
        second_attempt, _ = self.repository.start_attempt(job_id, "p0")
        self.repository.mark_validated(
            job_id, "p0", second_attempt, {"valid": True, "errors": []}
        )
        self.repository.start_publishing(job_id, "p0", second_attempt)
        self.repository.finish_stage(
            job_id, "p0", second_attempt,
            artifacts=[{
                "artifact_type": "streaming_manifest",
                "logical_name": "master.m3u8",
                "uri": "s3://vod-output/partial-cost/master.m3u8",
                "media_type": "application/vnd.apple.mpegurl",
                "size_bytes": 128,
            }],
            metrics={"cpu_seconds": 3.0, "duration_ms": 4000},
            pricing={
                "model_id": "test-price-v1",
                "currency": "USD",
                "cpu_per_second": 0.01,
                "memory_gb_second": 0.0,
                "storage_gb": 0.0,
            },
        )

        report = self.repository.get_playback_qoe_report(job_id, "p0")
        self.assertFalse(report["cost_estimate_complete"])
        self.assertEqual(report["priced_attempt_count"], 1)
        self.assertEqual(report["total_attempt_count"], 2)
        self.assertIsNone(report["total_estimated_cost"])
        self.assertIsNone(report["cost_currency"])
        self.assertIsNone(report["pricing_model_id"])

    def test_versioned_price_card_snapshot_and_component_breakdown_are_persisted(self):
        job_id = self.create_job("p0")
        attempt_id, _ = self.repository.start_attempt(job_id, "p0")
        self.repository.mark_validated(
            job_id, "p0", attempt_id, {"valid": True, "errors": []}
        )
        self.repository.start_publishing(job_id, "p0", attempt_id)
        pricing = {
            "model_id": "infra-us-east",
            "model_version": "2026-11-01",
            "currency": "USD",
            "cpu_per_second": 0.01,
            "memory_gb_second": 0.02,
            "storage_gb": 0.03,
        }
        self.repository.finish_stage(
            job_id,
            "p0",
            attempt_id,
            artifacts=[{
                "artifact_type": "streaming_manifest",
                "logical_name": "master.m3u8",
                "uri": "s3://vod-output/versioned-cost/master.m3u8",
                "size_bytes": 1024,
            }],
            metrics={
                "cpu_seconds": 4.0,
                "peak_memory_bytes": 512 * 1024 * 1024,
                "memory_duration_ms": 2000,
                "input_bytes": 4096,
                "output_bytes": 1024 * 1024 * 1024,
            },
            pricing=pricing,
        )

        stage = self.repository.get_stage_snapshot(job_id, "p0")
        attempt = stage["attempts"][0]
        snapshot = attempt["pricing_snapshot"]
        accounting = attempt["cost_accounting"]

        self.assertEqual(snapshot["model_id"], "infra-us-east")
        self.assertEqual(snapshot["model_version"], "2026-11-01")
        self.assertEqual(snapshot["currency"], "USD")
        self.assertEqual(snapshot["rates"], {
            "cpu_per_second": 0.01,
            "memory_gb_second": 0.02,
            "storage_gb": 0.03,
        })
        self.assertEqual(attempt["pricing_model_version"], "2026-11-01")
        self.assertTrue(accounting["coverage"]["complete"])
        self.assertEqual(
            accounting["coverage"]["missing_dimensions"], []
        )
        self.assertEqual(
            set(accounting["components"]),
            {"cpu_compute", "memory", "storage"},
        )
        self.assertAlmostEqual(
            accounting["components"]["memory"]["quantity"], 1.0, places=6
        )
        self.assertAlmostEqual(
            accounting["components"]["memory"]["amount"], 0.02, places=6
        )
        self.assertGreater(attempt["estimated_cost"], 0)
        self.assertIn("network_egress", snapshot["excluded_dimensions"])
        self.assertIn("provider_invoice_reconciliation",
                      snapshot["excluded_dimensions"])

        report = self.repository.get_playback_qoe_report(job_id, "p0")
        self.assertTrue(report["cost_estimate_complete"])
        self.assertEqual(report["pricing_model_id"], "infra-us-east")
        self.assertEqual(report["cost_coverage"]["pricing_model_versions"],
                         ["2026-11-01"])

    def test_failed_attempt_retains_partial_spend_and_missing_metric_coverage(self):
        job_id = self.create_job("p0")
        attempt_id, _ = self.repository.start_attempt(job_id, "p0")
        pricing = {
            "model_id": "worker-cost",
            "model_version": "2026-11-18",
            "currency": "USD",
            "cpu_per_second": 0.02,
            "memory_gb_second": 0.01,
            "storage_gb": 0.04,
        }
        self.repository.fail_attempt(
            job_id,
            "p0",
            attempt_id,
            retryable=True,
            error_code="ENCODER_FAILED",
            metrics={"cpu_seconds": 2.5, "input_bytes": 5000},
            pricing=pricing,
        )

        stage = self.repository.get_stage_snapshot(job_id, "p0")
        attempt = stage["attempts"][0]
        coverage = attempt["cost_accounting"]["coverage"]
        self.assertEqual(attempt["status"], "RETRYABLE")
        self.assertGreater(attempt["estimated_cost"], 0)
        self.assertFalse(coverage["complete"])
        self.assertEqual(coverage["measured_dimensions"], ["cpu_compute"])
        self.assertEqual(
            set(coverage["missing_dimensions"]), {"memory", "storage"}
        )

        report = self.repository.get_playback_qoe_report(job_id, "p0")
        self.assertFalse(report["cost_estimate_complete"])
        self.assertIsNone(report["total_estimated_cost"])
        self.assertGreater(report["partial_estimated_cost"], 0)
        self.assertEqual(
            report["cost_coverage"]["missing_dimensions_by_attempt"],
            {"memory": 1, "storage": 1},
        )

    def test_cancelled_attempt_accounts_for_measured_compute(self):
        job_id = self.create_job("p0")
        attempt_id, _ = self.repository.start_attempt(job_id, "p0")
        self.repository.cancel_attempt(
            job_id,
            "p0",
            attempt_id,
            reason="USER_CANCELLED",
            metrics={"cpu_seconds": 1.25},
            pricing={
                "model_id": "cpu-only",
                "model_version": "v2",
                "currency": "USD",
                "cpu_per_second": 0.1,
                "memory_gb_second": 0,
                "storage_gb": 0,
            },
        )

        stage = self.repository.get_stage_snapshot(job_id, "p0")
        attempt = stage["attempts"][0]
        self.assertEqual(attempt["status"], "CANCELLED")
        self.assertAlmostEqual(attempt["estimated_cost"], 0.125, places=6)
        self.assertTrue(attempt["cost_accounting"]["coverage"]["complete"])
        self.assertEqual(
            attempt["cost_accounting"]["coverage"]["not_priced_dimensions"],
            ["memory_gb_second", "storage_gb"],
        )

    def test_mixed_price_card_versions_never_produce_complete_total(self):
        job_id = self.create_job("p0")
        first_attempt, _ = self.repository.start_attempt(job_id, "p0")
        self.repository.fail_attempt(
            job_id,
            "p0",
            first_attempt,
            retryable=True,
            metrics={"cpu_seconds": 1.0},
            pricing={
                "model_id": "infra",
                "model_version": "v1",
                "currency": "USD",
                "cpu_per_second": 0.01,
                "memory_gb_second": 0,
                "storage_gb": 0,
            },
        )
        second_attempt, _ = self.repository.start_attempt(job_id, "p0")
        self.repository.mark_validated(
            job_id, "p0", second_attempt, {"valid": True, "errors": []}
        )
        self.repository.start_publishing(job_id, "p0", second_attempt)
        self.repository.finish_stage(
            job_id,
            "p0",
            second_attempt,
            metrics={"cpu_seconds": 2.0},
            pricing={
                "model_id": "infra",
                "model_version": "v2",
                "currency": "USD",
                "cpu_per_second": 0.01,
                "memory_gb_second": 0,
                "storage_gb": 0,
            },
        )

        report = self.repository.get_playback_qoe_report(job_id, "p0")
        self.assertFalse(report["cost_estimate_complete"])
        self.assertIsNone(report["total_estimated_cost"])
        self.assertEqual(
            report["cost_coverage"]["pricing_model_versions"], ["v1", "v2"]
        )

    def test_worker_loss_records_price_version_but_never_fabricates_usage(self):
        job_id = self.create_job("p0")
        attempt_id, _ = self.repository.start_attempt(job_id, "p0")

        recovered = self.repository.recover_stale_attempts(
            utcnow() + timedelta(seconds=1),
            pricing={
                "model_id": "worker-infra",
                "model_version": "2026-11-18",
                "currency": "USD",
                "cpu_per_second": 0.01,
                "memory_gb_second": 0.02,
                "storage_gb": 0.03,
            },
        )

        # The PostgreSQL test database may contain other intentionally stale
        # attempts from earlier tests in this same process. Assert the target
        # job is included without depending on unrelated recovery counts.
        self.assertGreaterEqual(recovered, 1)
        attempt = self.repository.get_stage_snapshot(job_id, "p0")["attempts"][0]
        self.assertEqual(attempt["id"], attempt_id)
        self.assertEqual(attempt["status"], "RETRYABLE")
        self.assertEqual(attempt["error_code"], "WORKER_LOST")
        self.assertEqual(attempt["pricing_model_version"], "2026-11-18")
        self.assertIsNone(attempt["estimated_cost"])
        coverage = attempt["cost_accounting"]["coverage"]
        self.assertFalse(coverage["complete"])
        self.assertEqual(
            set(coverage["missing_dimensions"]),
            {"cpu_compute", "memory", "storage"},
        )

        report = self.repository.get_playback_qoe_report(job_id, "p0")
        self.assertFalse(report["cost_estimate_complete"])
        self.assertIsNone(report["total_estimated_cost"])
        self.assertEqual(report["cost_coverage"]["priced_attempt_count"], 0)
        self.assertEqual(report["cost_coverage"]["total_attempt_count"], 1)

    def test_playback_session_requires_a_published_manifest(self):
        job_id = self.create_job("p0")
        with self.assertRaises(ValueError):
            self.repository.start_playback_session(job_id, "p0")

    def test_concurrent_idempotency_key_creates_only_one_job(self):
        candidate_ids = [str(uuid4()), str(uuid4())]
        key = "idem-concurrent-{}".format(uuid4())
        request_hash = "d" * 64
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def submit(candidate_id):
            try:
                barrier.wait(timeout=5)
                result = self.repository.create_job(
                    candidate_id, key, request_hash,
                    stage_specs=[{
                        "stage_key": "p0",
                        "operation": "video.package_and_publish",
                    }],
                )
                results.append(result)
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=submit, args=(candidate_ids[0],)),
            threading.Thread(target=submit, args=(candidate_ids[1],)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertFalse(errors, errors)
        self.assertEqual(len(results), 2)
        # Either racing request may win the initial insert; both callers must
        # receive that same durable identity regardless of scheduling order.
        returned_ids = {item[0] for item in results}
        self.assertEqual(len(returned_ids), 1)
        durable_job_id = returned_ids.pop()
        self.assertIn(durable_job_id, candidate_ids)
        self.assertEqual(sum(1 for _, created in results if created), 1)
        self.assertEqual(
            len(self.repository.get_job_snapshot(durable_job_id)["stages"]),
            1,
        )


    def test_concurrent_plan_bound_job_replays_preserve_one_selection(self):
        run_id = str(uuid4())
        tenant_id = "tenant-plan-concurrent-" + run_id
        owner = RequestPrincipal(
            issuer="https://issuer.example.test/",
            subject="plan-output-v3-concurrency",
            tenant_id=tenant_id,
            scopes=frozenset({"video.jobs:create", "video.jobs:read"}),
            roles=frozenset(),
            authentication_method="bearer",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        source_digest = hashlib.sha256(
            ("source-ref:" + run_id).encode("utf-8")
        ).hexdigest()
        request_key = "plan-request-" + run_id
        request_hash = hashlib.sha256(
            (tenant_id + source_digest + request_key).encode("utf-8")
        ).hexdigest()
        saved = self.repository.persist_plan_outputs_v3(
            tenant_id=tenant_id,
            source_ref_sha256=source_digest,
            request_key=request_key,
            request_hash=request_hash,
            document=_plan_outputs_v3_concurrency_fixture(),
        )
        selection = {
            "plan_outputs_v3_id": saved["id"],
            "plan_id": saved["document"]["plans"][0]["plan_id"],
            "plan_digest": saved["plan_digest"],
        }
        idempotency_key = "job-plan-concurrent-" + run_id
        candidate_ids = [str(uuid4()), str(uuid4())]
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def submit(candidate_id):
            plan = {
                "schema_version": 1,
                "workflow_name": "video.vod",
                "workflow_version": "plan-outputs-v3-concurrency",
                "job_id": candidate_id,
                "nodes": [{
                    "node_id": "check-input",
                    "operation": "video.input.check",
                    "stage_key": "check-input",
                    "depends_on": [],
                    "parameters": {},
                    "retry_policy": {
                        "max_attempts": 2,
                        "backoff": "exponential",
                        "initial_delay_seconds": 1,
                        "max_delay_seconds": 10,
                    },
                    "resource_profile": "probe",
                }],
            }
            try:
                barrier.wait(timeout=10)
                results.append(self.repository.create_job(
                    job_id=candidate_id,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    workflow_name="video.vod",
                    execution_plan=plan,
                    owner_principal=owner,
                    plan_outputs_v3_id=selection["plan_outputs_v3_id"],
                    selected_plan_id=selection["plan_id"],
                    selected_plan_digest=selection["plan_digest"],
                ))
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=submit, args=(candidate_ids[0],)),
            threading.Thread(target=submit, args=(candidate_ids[1],)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)

        self.assertFalse(errors, errors)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(len(results), 2)
        returned_ids = {item[0] for item in results}
        self.assertEqual(len(returned_ids), 1)
        durable_job_id = returned_ids.pop()
        self.assertIn(durable_job_id, candidate_ids)
        self.assertEqual(sum(1 for _job_id, created in results if created), 1)
        snapshot = self.repository.get_job_snapshot(durable_job_id)
        self.assertEqual(snapshot["metadata"]["plan_selection"], selection)
        self.assertEqual(snapshot["workflow"]["plan_selection"], selection)

    def test_processing_completion_closes_lease_but_keeps_stage_validated(self):
        job_id = self.create_job("p0")
        attempt_id, number, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-processing-complete"
        )
        report = {"valid": True, "errors": []}

        self.assertTrue(self.repository.complete_processing_attempt(
            job_id,
            "p0",
            attempt_id,
            report,
            lease_token=token,
            metrics={"cpu_seconds": 0.25, "input_bytes": 4096},
        ))

        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "VALIDATED")
        self.assertEqual(stage["attempts"][0]["number"], number)
        self.assertEqual(stage["attempts"][0]["status"], AttemptState.SUCCEEDED.value)
        self.assertEqual(len(stage["artifacts"]), 1)
        self.assertEqual(stage["artifacts"][0]["metadata"], report)

        with self.repository._session() as session:
            record = session.get(AttemptRecord, attempt_id)
            self.assertIsNone(record.lease_owner)
            self.assertIsNone(record.lease_token_hash)
            self.assertIsNone(record.lease_expires_at)
            self.assertIsNone(record.heartbeat_at)

        with self.assertRaises(AttemptLeaseLost):
            self.repository.renew_attempt_lease(
                job_id, "p0", attempt_id, token
            )

    def test_publication_claim_uses_a_new_attempt_and_new_token(self):
        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )

        stage_version_before_claim = self.repository.get_stage_snapshot(
            job_id, "p0"
        )["version"]
        with self.assertRaises(InvalidStateTransition):
            self.repository.claim_publication_attempt(
                job_id,
                "p0",
                lease_owner="worker-wrong-processing-proof",
                processing_attempt_id="not-the-processing-attempt",
            )

        publication_id, number, publication_token, _ = (
            self.repository.claim_publication_attempt(
                job_id,
                "p0",
                lease_owner="worker-publisher",
                processing_attempt_id=processing_id,
            )
        )
        self.assertNotEqual(processing_id, publication_id)
        self.assertNotEqual(processing_token, publication_token)
        self.assertEqual(number, 2)
        self.assertGreater(
            self.repository.get_stage_snapshot(job_id, "p0")["version"],
            stage_version_before_claim,
        )

        self.repository.start_publishing(
            job_id, "p0", publication_id, lease_token=publication_token
        )
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "PUBLISHING")
        self.assertEqual(
            [item["status"] for item in stage["attempts"]],
            ["SUCCEEDED", "RUNNING"],
        )

        with self.assertRaises(AttemptLeaseLost):
            self.repository.start_publishing(
                job_id, "p0", publication_id, lease_token=processing_token
            )

    def test_publication_claim_requires_a_persisted_valid_report(self):
        job_id = self.create_job("p0")
        with self.assertRaises(InvalidStateTransition):
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="worker-without-report"
            )

        processing_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-processing"
        )
        with self.assertRaises(InvalidStateTransition):
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="worker-too-early"
            )

        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=token,
        )
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        stage["artifacts"][0]["metadata"]["valid"] = False
        # The detached snapshot is not authoritative; the stored proof remains valid.
        publication = self.repository.claim_publication_attempt(
            job_id, "p0", lease_owner="worker-valid-proof"
        )
        self.assertEqual(publication[1], 2)

    def test_publication_retry_reuses_validation_proof_without_reprocessing(self):
        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
            metrics={"cpu_seconds": 1.0},
        )

        first_publish_id, _, first_token, _ = (
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="publisher-first"
            )
        )
        self.repository.start_publishing(
            job_id, "p0", first_publish_id, lease_token=first_token
        )
        self.assertTrue(self.repository.fail_attempt(
            job_id, "p0", first_publish_id,
            retryable=True,
            error_code="UPLOAD_TIMEOUT",
            lease_token=first_token,
        ))

        with self.assertRaises(InvalidStateTransition):
            self.repository.claim_attempt(
                job_id, "p0", lease_owner="wrong-processing-retry"
            )

        second_publish_id, second_number, second_token, _ = (
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="publisher-retry"
            )
        )
        self.assertNotEqual(first_publish_id, second_publish_id)
        self.assertEqual(second_number, 3)
        self.repository.start_publishing(
            job_id, "p0", second_publish_id, lease_token=second_token
        )
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "PUBLISHING")
        self.assertEqual(len([
            artifact for artifact in stage["artifacts"]
            if artifact["logical_name"] == "validation-report"
        ]), 1)

    def test_concurrent_publication_claim_has_exactly_one_database_winner(self):
        job_id = self.create_job("p0")
        processing_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=token,
        )

        barrier = threading.Barrier(2)
        results = []
        errors = []

        def claim(owner):
            try:
                barrier.wait(timeout=5)
                results.append(self.repository.claim_publication_attempt(
                    job_id, "p0", lease_owner=owner
                ))
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=claim, args=("publisher-a",)),
            threading.Thread(target=claim, args=("publisher-b",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], StageAlreadyRunning)
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "VALIDATED")
        self.assertEqual(len(stage["attempts"]), 2)



    def test_processing_completion_rejects_wrong_or_expired_lease(self):
        from unittest.mock import patch

        job_id = self.create_job("p0")
        attempt_id, _, token, expires_at = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-completion-fence"
        )
        report = {"valid": True, "errors": []}

        with self.assertRaises(AttemptLeaseLost):
            self.repository.complete_processing_attempt(
                job_id, "p0", attempt_id, report,
                lease_token="not-the-owner-token",
            )

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=expires_at):
            with self.assertRaises(AttemptLeaseLost):
                self.repository.complete_processing_attempt(
                    job_id, "p0", attempt_id, report,
                    lease_token=token,
                )

        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "PROCESSING")
        self.assertEqual(stage["attempts"][0]["status"], "RUNNING")
        self.assertEqual(stage["artifacts"], [])

    def test_processing_completion_rejects_invalid_validation_report(self):
        job_id = self.create_job("p0")
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-invalid-completion-report"
        )
        for report in (
                {"valid": False, "errors": []},
                {"valid": True, "errors": [{"code": "BROKEN"}]},
                {"valid": True},
                None):
            with self.subTest(report=report):
                with self.assertRaises(ValueError):
                    self.repository.complete_processing_attempt(
                        job_id, "p0", attempt_id, report,
                        lease_token=token,
                    )

        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "PROCESSING")
        self.assertEqual(stage["attempts"][0]["status"], "RUNNING")
        self.assertEqual(stage["artifacts"], [])

    def test_publication_claim_event_never_contains_raw_token(self):
        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )
        publication_id, _, publication_token, _ = (
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="worker-event-redaction"
            )
        )

        with self.repository._session() as session:
            event = session.query(WorkflowEventRecord).filter_by(
                attempt_id=publication_id,
                event_type="STAGE_PUBLICATION_ATTEMPT_CLAIMED",
            ).one()

        assert_canary_absent(
            self, publication_token, repr(event.payload_json), "workflow event payload"
        )
        self.assertNotIn("lease_token", event.payload_json)
        self.assertEqual(
            event.payload_json["lease_owner"], "worker-event-redaction"
        )



    def test_expired_publication_lease_recovers_and_fences_stale_publisher(self):
        from unittest.mock import patch

        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )
        first_id, _, first_token, first_expiry = (
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="publisher-stale"
            )
        )
        self.repository.start_publishing(
            job_id, "p0", first_id, lease_token=first_token
        )

        second_id = None
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=first_expiry):
            self.record_test_termination_receipt(
                job_id, "p0", first_id, first_token,
                "publisher-stale", observed_at=first_expiry,
            )
            second_id, second_number, second_token, _ = (
                self.repository.claim_publication_attempt(
                    job_id, "p0", lease_owner="publisher-recovery"
                )
            )

        self.assertNotEqual(first_id, second_id)
        self.assertEqual(second_number, 3)
        with self.assertRaises(AttemptLeaseLost):
            self.repository.finish_stage(
                job_id, "p0", first_id,
                artifacts=[],
                lease_token=first_token,
            )

        self.repository.start_publishing(
            job_id, "p0", second_id, lease_token=second_token
        )
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "PUBLISHING")
        self.assertEqual(
            [item["status"] for item in stage["attempts"]],
            ["SUCCEEDED", "RETRYABLE", "RUNNING"],
        )



    def test_publication_claim_rejects_legacy_nonterminal_processing_attempt(self):
        job_id = self.create_job("p0")
        processing_id, _ = self.repository.start_attempt(
            job_id, "p0", execution_ref="legacy-processing-task"
        )
        self.repository.mark_validated(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
        )

        with self.assertRaises(StageAlreadyRunning):
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="publisher-before-terminal"
            )

        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "VALIDATED")
        self.assertEqual(stage["attempts"][0]["status"], "RUNNING")



    def test_processing_completion_is_idempotent_for_existing_validation_artifact(self):
        job_id = self.create_job("p0")
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-idempotent-validation"
        )
        report = {"valid": True, "errors": []}
        self.assertTrue(self.repository.mark_validated(
            job_id, "p0", attempt_id, report, lease_token=token
        ))

        self.assertFalse(self.repository.complete_processing_attempt(
            job_id, "p0", attempt_id, report,
            lease_token=token,
            metrics={"cpu_seconds": 0.5},
        ))
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "VALIDATED")
        self.assertEqual(stage["attempts"][0]["status"], "SUCCEEDED")
        self.assertEqual(len(stage["artifacts"]), 1)

        with self.repository._session() as session:
            events = session.query(WorkflowEventRecord).filter_by(
                attempt_id=attempt_id,
                event_type="STAGE_PROCESSING_ATTEMPT_COMPLETED",
            ).all()
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0].payload_json["idempotent_validation_replay"])



    def test_output_only_revoke_preserves_job_and_sibling_output(self):
        owner = self.make_owner_principal(
            tenant="output-revoke-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:read"],
        )
        job_id = self.create_owned_job(
            ["output-a", "output-b"], owner,
            operation="video.output.upload_file",
        )
        output_attempt, _, output_token, _ = self.repository.claim_attempt(
            job_id, "output-a", lease_owner="output-revoke-worker"
        )
        sibling_attempt, _, sibling_token, _ = self.repository.claim_attempt(
            job_id, "output-b", lease_owner="sibling-output-worker"
        )

        self.assertTrue(self.repository.cancel_attempt(
            job_id,
            "output-a",
            output_attempt,
            reason="OUTPUT_REVOKED",
            lease_token=output_token,
            output_only=True,
        ))
        # Repeated output revoke is an idempotent no-op after the lease closes.
        self.assertFalse(self.repository.cancel_attempt(
            job_id,
            "output-a",
            output_attempt,
            reason="OUTPUT_REVOKED",
            lease_token=output_token,
            output_only=True,
        ))

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.RUNNING.value)
        stages = {stage["key"]: stage for stage in snapshot["stages"]}
        self.assertEqual(stages["output-a"]["status"], StageState.CANCELLED.value)
        self.assertEqual(stages["output-b"]["status"], StageState.PROCESSING.value)
        self.assertEqual(
            stages["output-a"]["attempts"][-1]["status"],
            AttemptState.CANCELLED.value,
        )
        self.assertEqual(
            stages["output-b"]["attempts"][-1]["status"],
            AttemptState.RUNNING.value,
        )
        self.assertFalse(any(
            event["type"] == "JOB_CANCELLATION_REQUESTED"
            for event in snapshot["events"]
        ))
        self.assertIsNotNone(sibling_token)
        self.repository.complete_processing_attempt(
            job_id,
            "output-b",
            sibling_attempt,
            {"valid": True, "errors": []},
            lease_token=sibling_token,
        )
        sibling_publication, _, sibling_publication_token, _ = (
            self.repository.claim_publication_attempt(
                job_id,
                "output-b",
                lease_owner="sibling-publisher",
                processing_attempt_id=sibling_attempt,
                package_output_key="vod/output-b/master.m3u8",
                package_output_bucket="vod-output",
            )
        )
        self.repository.start_publishing(
            job_id,
            "output-b",
            sibling_publication,
            lease_token=sibling_publication_token,
        )
        self.assertTrue(self.repository.finish_stage(
            job_id,
            "output-b",
            sibling_publication,
            artifacts=[{
                "artifact_type": "streaming_manifest",
                "logical_name": "master",
                "uri": "s3://vod-output/vod/output-b/master.m3u8",
                "media_type": "application/vnd.apple.mpegurl",
                "size_bytes": 1024,
                "checksum_sha256": "a" * 64,
            }],
            lease_token=sibling_publication_token,
        ))
        completed = self.repository.get_job_snapshot(job_id)
        self.assertEqual(completed["status"], JobState.FINISHED.value)
        completed_stages = {
            stage["key"]: stage for stage in completed["stages"]
        }
        self.assertEqual(
            completed_stages["output-a"]["status"],
            StageState.CANCELLED.value,
        )
        self.assertEqual(
            completed_stages["output-b"]["status"],
            StageState.FINISHED.value,
        )

    def test_output_only_revoke_preserves_job_outbox_continuations(self):
        owner = self.make_owner_principal(
            tenant="output-revoke-outbox-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:read"],
        )
        job_id = self.create_owned_job(
            ["output-a", "output-b"], owner,
            operation="video.output.upload_file",
        )
        workflow_id = self.repository.get_job_snapshot(job_id)["workflow"]["id"]
        pending_id = str(uuid4())
        processing_id = str(uuid4())
        with self.repository._session.begin() as session:
            session.add(OutboxRecord(
                id=pending_id,
                job_id=job_id,
                workflow_id=workflow_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
                schema_version=1,
                plan_version="1",
                plan_fingerprint="e" * 64,
                dedupe_key="output-revoke-pending-" + pending_id,
                payload_json={"schema_version": 1},
                state="PENDING",
                attempts=0,
            ))
            session.add(OutboxRecord(
                id=processing_id,
                job_id=job_id,
                workflow_id=workflow_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
                schema_version=1,
                plan_version="1",
                plan_fingerprint="e" * 64,
                dedupe_key="output-revoke-processing-" + processing_id,
                payload_json={"schema_version": 1},
                state="PROCESSING",
                attempts=1,
                locked_by="relay-worker",
                lock_token_hash="f" * 64,
                lease_expires_at=utcnow() + timedelta(seconds=60),
            ))

        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "output-a", lease_owner="output-revoke-worker"
        )
        self.assertTrue(self.repository.cancel_attempt(
            job_id,
            "output-a",
            attempt_id,
            reason="OUTPUT_REVOKED",
            lease_token=token,
            output_only=True,
        ))

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.RUNNING.value)
        with self.repository._session() as session:
            pending = session.get(OutboxRecord, pending_id)
            processing = session.get(OutboxRecord, processing_id)
            self.assertEqual(pending.state, "PENDING")
            self.assertIsNone(pending.last_error)
            self.assertEqual(processing.state, "PROCESSING")
            self.assertEqual(processing.locked_by, "relay-worker")
            self.assertEqual(processing.lock_token_hash, "f" * 64)
            self.assertIsNotNone(processing.lease_expires_at)

    def test_cancel_attempt_is_lease_fenced_and_clears_lease_tuple(self):
        job_id = self.create_job("p0")
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="cancel-worker"
        )

        with self.assertRaises(AttemptLeaseLost):
            self.repository.cancel_attempt(
                job_id, "p0", attempt_id, lease_token="wrong-token"
            )

        self.assertTrue(self.repository.cancel_attempt(
            job_id, "p0", attempt_id, lease_token=token
        ))
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            self.assertEqual(attempt.state, AttemptState.CANCELLED.value)
            self.assertIsNone(attempt.lease_owner)
            self.assertIsNone(attempt.lease_token_hash)
            self.assertIsNone(attempt.lease_expires_at)
            self.assertIsNone(attempt.heartbeat_at)

    def test_failed_attempt_clears_lease_tuple_for_safe_reclamation(self):
        job_id = self.create_job("p0")
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="failed-worker"
        )
        self.assertTrue(self.repository.fail_attempt(
            job_id, "p0", attempt_id,
            retryable=False,
            error_code="SYNTHETIC_FAILURE",
            error_message="test",
            lease_token=token,
        ))
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.finished_at = utcnow() - timedelta(days=2)
            self.assertIsNone(attempt.lease_owner)
            self.assertIsNone(attempt.lease_token_hash)
            self.assertIsNone(attempt.lease_expires_at)
            self.assertIsNone(attempt.heartbeat_at)

    def test_available_artifact_blocks_attempt_prefix_reclamation(self):
        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )
        attempt_id, _, token, _ = self.repository.claim_publication_attempt(
            job_id, "p0",
            lease_owner="failed-with-object",
            processing_attempt_id=processing_id,
            package_output_key="vod/master.m3u8",
            package_output_bucket="vod-output",
        )
        self.repository.fail_attempt(
            job_id, "p0", attempt_id,
            retryable=False,
            error_code="SYNTHETIC_FAILURE",
            error_message="test",
            lease_token=token,
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.finished_at = utcnow() - timedelta(days=2)
            session.add(ArtifactRecord(
                id=str(uuid4()),
                job_id=job_id,
                stage_id=attempt.stage_id,
                attempt_id=attempt_id,
                artifact_type="streaming_manifest",
                logical_name="master.m3u8",
                uri="s3://vod-output/vod/.attempts/{}/master.m3u8".format(
                    attempt_id
                ),
                status="AVAILABLE",
                metadata_json={},
            ))

        self.assertFalse(self.repository.is_attempt_reclaimable(
            attempt_id,
            "vod-output",
            "vod/.attempts/{}".format(attempt_id),
            minimum_age_seconds=86400,
        ))

    def test_recovered_publication_attempt_is_reclaimable_only_after_replacement(self):
        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )
        old_id, _, old_token, expiry = self.repository.claim_publication_attempt(
            job_id, "p0", lease_owner="publisher-crashed",
            processing_attempt_id=processing_id,
            package_output_key="vod/master.m3u8",
            package_output_bucket="vod-output",
        )
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=expiry):
            self.record_test_termination_receipt(
                job_id, "p0", old_id, old_token,
                "publisher-crashed", observed_at=expiry,
            )
            self.repository.recover_expired_attempts(now=expiry)
        with self.repository._session.begin() as session:
            old_attempt = session.get(AttemptRecord, old_id)
            old_attempt.finished_at = utcnow() - timedelta(days=2)

        prefix = "vod/.attempts/{}".format(old_id)
        self.assertFalse(self.repository.is_attempt_reclaimable(
            old_id, "vod-output", prefix, minimum_age_seconds=86400
        ))

        new_id, _, _, _ = self.repository.claim_publication_attempt(
            job_id, "p0", lease_owner="replacement-publisher",
            processing_attempt_id=processing_id,
        )
        self.assertNotEqual(old_id, new_id)
        self.assertTrue(self.repository.is_attempt_reclaimable(
            old_id, "vod-output", prefix, minimum_age_seconds=86400
        ))

    def test_publication_cancellation_wins_before_artifact_pointer_commit(self):
        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )
        publication_id, _, publication_token, _ = (
            self.repository.claim_publication_attempt(
                job_id, "p0",
                lease_owner="publisher-cancel-race",
                processing_attempt_id=processing_id,
                package_output_key="vod/master.m3u8",
                package_output_bucket="vod-output",
            )
        )
        self.repository.start_publishing(
            job_id, "p0", publication_id, lease_token=publication_token
        )
        self.repository.cancel_attempt(
            job_id,
            "p0",
            publication_id,
            reason="CANCELLED_BEFORE_PACKAGE_ARTIFACT_COMMIT",
            lease_token=publication_token,
        )

        with self.assertRaises(AttemptLeaseLost):
            self.repository.finish_stage(
                job_id,
                "p0",
                publication_id,
                artifacts=[{
                    "artifact_type": "streaming_manifest",
                    "logical_name": "master",
                    "uri": "s3://vod-output/vod/.attempts/{}/master.m3u8".format(
                        publication_id
                    ),
                }],
                lease_token=publication_token,
            )

        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "CANCELLED")
        self.assertFalse(any(
            item["type"] == "streaming_manifest"
            and item["status"] == "AVAILABLE"
            for item in stage["artifacts"]
        ))
        self.assertEqual(
            stage["attempts"][-1]["status"],
            "CANCELLED",
        )

    def test_output_revoke_wins_manifest_last_publication_race(self):
        owner = self.make_owner_principal(
            tenant="output-revoke-race-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:read"],
        )
        job_id = self.create_owned_job(["revoked", "sibling"], owner)
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "revoked", lease_owner="revoked-processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "revoked", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )
        sibling_id, _, sibling_token, _ = self.repository.claim_attempt(
            job_id, "sibling", lease_owner="sibling-worker"
        )
        publication_id, _, publication_token, _ = (
            self.repository.claim_publication_attempt(
                job_id,
                "revoked",
                lease_owner="revoked-publisher",
                processing_attempt_id=processing_id,
                package_output_key="vod/revoked/master.m3u8",
                package_output_bucket="vod-output",
            )
        )
        self.repository.start_publishing(
            job_id, "revoked", publication_id,
            lease_token=publication_token,
        )

        self.assertTrue(self.repository.cancel_attempt(
            job_id,
            "revoked",
            publication_id,
            reason="OUTPUT_REVOKED_BEFORE_MANIFEST_COMMIT",
            lease_token=publication_token,
            output_only=True,
        ))
        with self.assertRaises(AttemptLeaseLost):
            self.repository.finish_stage(
                job_id,
                "revoked",
                publication_id,
                artifacts=[{
                    "artifact_type": "streaming_manifest",
                    "logical_name": "master",
                    "uri": (
                        "s3://vod-output/vod/.attempts/{}/master.m3u8"
                        .format(publication_id)
                    ),
                }],
                lease_token=publication_token,
            )

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.RUNNING.value)
        stages = {stage["key"]: stage for stage in snapshot["stages"]}
        self.assertEqual(stages["revoked"]["status"], StageState.CANCELLED.value)
        self.assertFalse(any(
            item["type"] == "streaming_manifest"
            and item["status"] == "AVAILABLE"
            for item in stages["revoked"]["artifacts"]
        ))
        self.assertEqual(stages["sibling"]["status"], StageState.PROCESSING.value)
        self.assertEqual(
            stages["sibling"]["attempts"][-1]["status"],
            AttemptState.RUNNING.value,
        )
        self.assertIsNotNone(sibling_id)
        self.assertIsNotNone(sibling_token)

    def test_crash_after_package_upload_retries_with_a_new_namespace(self):
        from unittest.mock import patch

        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )

        old_id, _, old_token, old_expiry = (
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="publisher-before-db-commit",
                processing_attempt_id=processing_id,
                package_output_key="vod/master.m3u8",
                package_output_bucket="vod-output",
            )
        )
        old_key = attempt_scoped_object_key(
            "vod/master.m3u8", old_id
        )
        self.repository.start_publishing(
            job_id, "p0", old_id, lease_token=old_token
        )

        # Model a worker crash after remote upload/readback but before the
        # Artifact-pointer transaction commits. The receipt is the proof that
        # allows recovery to invalidate the old publication lease.
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=old_expiry):
            self.record_test_termination_receipt(
                job_id, "p0", old_id, old_token,
                "publisher-before-db-commit", observed_at=old_expiry,
            )
            self.repository.recover_expired_attempts(now=old_expiry)
        with self.repository._session.begin() as session:
            old_attempt = session.get(AttemptRecord, old_id)
            old_attempt.finished_at = utcnow() - timedelta(days=2)

        new_id, _, new_token, _ = self.repository.claim_publication_attempt(
            job_id, "p0", lease_owner="replacement-after-crash",
            processing_attempt_id=processing_id,
            package_output_key="vod/master.m3u8",
            package_output_bucket="vod-output",
        )
        new_key = attempt_scoped_object_key(
            "vod/master.m3u8", new_id
        )
        self.assertNotEqual(old_key, new_key)

        with self.assertRaises(AttemptLeaseLost):
            self.repository.finish_stage(
                job_id, "p0", old_id,
                artifacts=[{
                    "artifact_type": "streaming_manifest",
                    "logical_name": "master",
                    "uri": "s3://vod-output/{}".format(old_key),
                }],
                lease_token=old_token,
            )

        self.repository.start_publishing(
            job_id, "p0", new_id, lease_token=new_token
        )
        self.repository.finish_stage(
            job_id, "p0", new_id,
            artifacts=[{
                "artifact_type": "streaming_manifest",
                "logical_name": "master",
                "uri": "s3://vod-output/{}".format(new_key),
            }],
            lease_token=new_token,
        )
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        available_manifests = [
            item["uri"] for item in stage["artifacts"]
            if item["type"] == "streaming_manifest"
            and item["status"] == "AVAILABLE"
        ]
        self.assertEqual(
            available_manifests, ["s3://vod-output/{}".format(new_key)]
        )
        self.assertTrue(self.repository.is_attempt_reclaimable(
            old_id,
            "vod-output",
            "vod/.attempts/{}".format(old_id),
            minimum_age_seconds=86400,
        ))

    def test_package_namespace_survives_failure_and_is_listed_for_janitor(self):
        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )
        publication_id, _, publication_token, _ = (
            self.repository.claim_publication_attempt(
                job_id, "p0",
                lease_owner="package-publisher",
                processing_attempt_id=processing_id,
                package_output_key="vod/master.m3u8",
                package_output_bucket="vod-output",
            )
        )
        self.repository.fail_attempt(
            job_id, "p0", publication_id,
            retryable=False,
            error_code="PACKAGE_UPLOAD_FAILED",
            error_message="synthetic failure",
            metrics={"output_bytes": 12},
            lease_token=publication_token,
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, publication_id)
            attempt.finished_at = utcnow() - timedelta(days=10)
            self.assertEqual(
                attempt.metrics_json["package_publication"]["prefix"],
                "vod/.attempts/{}".format(publication_id),
            )
            self.assertEqual(attempt.metrics_json["output_bytes"], 12)

        candidates = self.repository.list_reclaimable_package_attempts(
            minimum_age_seconds=86400,
            limit=10,
        )
        candidate = next(
            item for item in candidates
            if item["attempt_id"] == publication_id
        )
        self.assertEqual(candidate["bucket"], "vod-output")
        self.assertEqual(
            candidate["inventory_key"],
            "vod/.attempts/{}/.master.m3u8.artifacts.json".format(
                publication_id
            ),
        )

        self.assertTrue(self.repository.mark_package_attempt_cleaned(
            publication_id,
            "vod-output",
            "vod/.attempts/{}".format(publication_id),
        ))
        with self.repository._session() as session:
            cleaned_attempt = session.get(AttemptRecord, publication_id)
            self.assertTrue(
                cleaned_attempt.metrics_json["package_publication"][
                    "cleanup_completed_at"
                ]
            )
        self.assertNotIn(
            publication_id,
            [
                item["attempt_id"]
                for item in self.repository.list_reclaimable_package_attempts(
                    minimum_age_seconds=86400,
                    limit=100,
                )
            ],
        )

        # A cleaned old row must not consume the SQL work limit and starve
        # the next eligible Attempt.
        next_job_id = self.create_job("p0")
        next_processing_id, _, next_processing_token, _ = (
            self.repository.claim_attempt(
                next_job_id, "p0", lease_owner="processing-next"
            )
        )
        self.repository.complete_processing_attempt(
            next_job_id, "p0", next_processing_id,
            {"valid": True, "errors": []},
            lease_token=next_processing_token,
        )
        next_publication_id, _, next_publication_token, _ = (
            self.repository.claim_publication_attempt(
                next_job_id, "p0",
                lease_owner="package-publisher-next",
                processing_attempt_id=next_processing_id,
                package_output_key="vod/next.m3u8",
                package_output_bucket="vod-output",
            )
        )
        self.repository.fail_attempt(
            next_job_id, "p0", next_publication_id,
            retryable=False,
            error_code="PACKAGE_UPLOAD_FAILED",
            error_message="synthetic failure",
            lease_token=next_publication_token,
        )
        with self.repository._session.begin() as session:
            next_attempt = session.get(AttemptRecord, next_publication_id)
            next_attempt.finished_at = utcnow() - timedelta(days=9)

        limited = self.repository.list_reclaimable_package_attempts(
            minimum_age_seconds=86400,
            limit=1,
            # This test shares its PostgreSQL database with the full suite.
            # Scope the limit assertion to its two own candidates so older
            # eligible fixtures from previous tests cannot starve the query.
            attempt_ids=[publication_id, next_publication_id],
        )
        self.assertEqual(
            [item["attempt_id"] for item in limited],
            [next_publication_id],
        )

    def test_single_file_publication_namespace_is_registered_for_janitor(self):
        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
            metrics={
                "cpu_seconds": 0.1,
                "peak_memory_bytes": 1024,
                "memory_duration_ms": 100,
                "output_bytes": 0,
            },
            pricing={
                "model_id": "test-model",
                "model_version": "1",
                "currency": "RUNIT",
                "cpu_per_second": 1,
                "memory_gb_second": 0.25,
                "storage_gb": 0.01,
            },
        )
        publication_id, _, publication_token, _ = (
            self.repository.claim_publication_attempt(
                job_id, "p0",
                lease_owner="file-publisher",
                processing_attempt_id=processing_id,
                package_output_key="vod/thumbnail.jpg",
                package_output_bucket="vod-output",
                package_output_kind="single_file",
            )
        )
        namespace = self.repository.get_attempt_publication_namespace(
            publication_id
        )
        self.assertEqual(namespace["kind"], "single_file")
        self.assertEqual(namespace["bucket"], "vod-output")
        self.assertEqual(
            namespace["object_key"],
            "vod/.attempts/{}/thumbnail.jpg".format(publication_id),
        )
        self.assertNotIn("inventory_key", namespace)

        self.repository.fail_attempt(
            job_id, "p0", publication_id,
            retryable=False,
            error_code="FILE_PUBLICATION_FAILED",
            error_message="synthetic failure",
            metrics={
                "cpu_seconds": 0.01,
                "peak_memory_bytes": 1024,
                "memory_duration_ms": 10,
                "output_bytes": 0,
            },
            pricing={
                "model_id": "test-model",
                "model_version": "1",
                "currency": "RUNIT",
                "cpu_per_second": 1,
                "memory_gb_second": 0.25,
                "storage_gb": 0.01,
            },
            lease_token=publication_token,
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, publication_id)
            attempt.finished_at = utcnow() - timedelta(days=2)

        candidates = self.repository.list_reclaimable_package_attempts(
            minimum_age_seconds=86400, limit=100
        )
        candidate = next(
            item for item in candidates
            if item["attempt_id"] == publication_id
        )
        self.assertEqual(candidate["kind"], "single_file")
        self.assertEqual(
            candidate["object_key"],
            namespace["object_key"],
        )
        self.assertIsNone(candidate["inventory_key"])
    def test_missing_local_package_invalidates_validation_and_allows_reprocessing(self):
        job_id = self.create_job("p0")
        processing_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="playlist-worker"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=token,
            metrics={
                "local_package": {
                    "directory": "/missing/package",
                    "manifest_path": "/missing/package/master.m3u8",
                    "expected_renditions": ["master_144p.m3u8"],
                    "package_type": "hls",
                },
            },
        )
        self.assertEqual(
            self.repository.get_attempt_local_package(processing_id)[
                "directory"
            ],
            "/missing/package",
        )

        validation_snapshot = self.repository.get_stage_snapshot(
            job_id, "p0"
        )["artifacts"][0]["metadata"]
        self.assertNotIn("local_output_directory", validation_snapshot)
        self.assertNotIn("manifest_path", validation_snapshot)

        self.assertTrue(
            self.repository.requeue_processing_after_local_package_loss(
                job_id,
                "p0",
                processing_id,
                reason="VALIDATED_LOCAL_PACKAGE_MISSING_ON_TASK_REPLAY",
            )
        )
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "RETRY_WAIT")
        validation = next(
            item for item in stage["artifacts"]
            if item["type"] == "validation_report"
        )
        self.assertEqual(validation["status"], "UNAVAILABLE")
        self.assertEqual(
            validation["metadata"]["invalidated_reason"],
            "VALIDATED_LOCAL_PACKAGE_MISSING_ON_TASK_REPLAY",
        )

        replacement_id, _, replacement_token, _ = (
            self.repository.claim_attempt(
                job_id, "p0", lease_owner="playlist-reprocessor"
            )
        )
        self.assertNotEqual(processing_id, replacement_id)
        self.assertTrue(replacement_token)

    def test_claim_refreshes_previously_loaded_job_under_final_lock(self):
        job_id = self.create_job("p0")
        updated = {"value": False}

        def mark_job_failed_before_locked_read(
                connection, cursor, statement, parameters, context, executemany):
            normalized = statement.upper()
            if (
                    not updated["value"]
                    and "FROM WORKFLOW_JOBS" in normalized
                    and "FOR UPDATE" in normalized):
                # require_dependencies has already loaded this Job in the
                # claiming Session. Commit a concurrent terminal transition
                # immediately before the final row-locking SELECT.
                with self.repository.engine.begin() as updater:
                    updater.execute(
                        text(
                            "UPDATE workflow_jobs SET state = 'FAILED' "
                            "WHERE id = :job_id"
                        ),
                        {"job_id": job_id},
                    )
                updated["value"] = True

        event.listen(
            self.repository.engine,
            "before_cursor_execute",
            mark_job_failed_before_locked_read,
        )
        try:
            with self.assertRaisesRegex(
                    InvalidStateTransition, "terminal or missing Job"):
                self.repository.claim_node_attempt(
                    job_id, "p0", lease_owner="claim-after-concurrent-failure"
                )
        finally:
            event.remove(
                self.repository.engine,
                "before_cursor_execute",
                mark_job_failed_before_locked_read,
            )

        self.assertTrue(updated["value"], "final Job lock query was not observed")
        with self.repository._session() as session:
            job = session.get(JobRecord, job_id)
            self.assertEqual(job.state, JobState.FAILED.value)
            self.assertEqual(
                session.execute(
                    select(func.count()).select_from(AttemptRecord).join(
                        StageRecord, AttemptRecord.stage_id == StageRecord.id
                    ).join(
                        WorkflowRecord,
                        StageRecord.workflow_id == WorkflowRecord.id,
                    ).where(WorkflowRecord.job_id == job_id)
                ).scalar_one(),
                0,
            )

    def test_lost_package_recovery_rejects_terminal_jobs_and_rolls_back(self):
        for terminal_state in (
                JobState.CANCELLED, JobState.FAILED, JobState.FINISHED):
            with self.subTest(job_state=terminal_state.value):
                job_id = self.create_job("p0")
                processing_id, _, token, _ = self.repository.claim_attempt(
                    job_id, "p0", lease_owner="terminal-package-worker"
                )
                self.repository.complete_processing_attempt(
                    job_id, "p0", processing_id,
                    {"valid": True, "errors": []},
                    lease_token=token,
                    metrics={
                        "local_package": {
                            "directory": "/missing/package",
                            "manifest_path": "/missing/package/master.m3u8",
                            "expected_renditions": ["master_144p.m3u8"],
                            "package_type": "hls",
                        },
                    },
                )
                with self.repository._session.begin() as session:
                    job = session.get(JobRecord, job_id)
                    workflow = session.execute(
                        select(WorkflowRecord).where(
                            WorkflowRecord.job_id == job_id
                        )
                    ).scalar_one()
                    job.state = terminal_state.value
                    workflow.state = terminal_state.value

                with self.assertRaisesRegex(
                        InvalidStateTransition, "terminal Job"):
                    self.repository.requeue_processing_after_local_package_loss(
                        job_id,
                        "p0",
                        processing_id,
                        reason="terminal-state-recovery-regression",
                    )

                snapshot = self.repository.get_job_snapshot(job_id)
                self.assertEqual(snapshot["status"], terminal_state.value)
                self.assertEqual(
                    snapshot["workflow"]["status"], terminal_state.value
                )
                stage = snapshot["stages"][0]
                self.assertEqual(stage["status"], "VALIDATED")
                validation = next(
                    item for item in stage["artifacts"]
                    if item["type"] == "validation_report"
                )
                self.assertEqual(validation["status"], "AVAILABLE")
                self.assertNotIn(
                    "invalidated_reason", validation["metadata"]
                )

    def test_expired_publication_claim_recovers_before_publishing_transition(self):
        from unittest.mock import patch

        job_id = self.create_job("p0")
        processing_id, _, processing_token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-processing"
        )
        self.repository.complete_processing_attempt(
            job_id, "p0", processing_id,
            {"valid": True, "errors": []},
            lease_token=processing_token,
        )
        first_id, _, first_token, first_expiry = (
            self.repository.claim_publication_attempt(
                job_id, "p0", lease_owner="publisher-crashed-before-start"
            )
        )

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=first_expiry):
            self.record_test_termination_receipt(
                job_id, "p0", first_id, first_token,
                "publisher-crashed-before-start", observed_at=first_expiry,
            )
            second_id, number, second_token, _ = (
                self.repository.claim_publication_attempt(
                    job_id, "p0", lease_owner="publisher-after-expiry"
                )
            )

        self.assertNotEqual(first_id, second_id)
        self.assertEqual(number, 3)
        with self.assertRaises(AttemptLeaseLost):
            self.repository.start_publishing(
                job_id, "p0", first_id, lease_token=first_token
            )
        self.repository.start_publishing(
            job_id, "p0", second_id, lease_token=second_token
        )
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "PUBLISHING")
        self.assertEqual(
            [attempt["status"] for attempt in stage["attempts"]],
            ["SUCCEEDED", "RETRYABLE", "RUNNING"],
        )


    def test_lease_ttl_rejects_invalid_values(self):
        invalid_values = (
            True, False, 0, -1, 86401,
            float("nan"), float("inf"), float("-inf"),
            None, "not-a-number",
        )
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.repository._validated_lease_ttl(value)

    def test_lease_ttl_accepts_documented_boundaries(self):
        self.assertEqual(self.repository._validated_lease_ttl(0.001), 0.001)
        self.assertEqual(self.repository._validated_lease_ttl(86400), 86400.0)

    def test_lease_owner_rejects_blank_and_oversized_values_before_claim(self):
        for owner in ("", "   ", "x" * 256):
            with self.subTest(owner_length=len(owner)):
                with self.assertRaises(ValueError):
                    self.repository.claim_attempt(
                        "missing-job",
                        "missing-stage",
                        lease_owner=owner,
                    )

    def test_lease_cannot_be_renewed_at_exact_expiry_boundary(self):
        from unittest.mock import patch

        job_id = self.create_job("p0")
        attempt_id, _, token, expires_at = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-boundary", lease_ttl_seconds=30
        )

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=expires_at):
            with self.assertRaises(AttemptLeaseLost):
                self.repository.renew_attempt_lease(
                    job_id, "p0", attempt_id, token
                )

    def test_expired_lease_sweep_does_not_retry_without_termination_evidence(self):
        from unittest.mock import patch

        owners = [
            self.make_owner_principal(tenant="lease-sweep-" + str(uuid4()))
            for _ in range(2)
        ]
        job_ids = [self.create_owned_job(["p0"], owner) for owner in owners]
        attempts = []
        fixed_now = datetime(2000, 1, 1, tzinfo=timezone.utc)
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=fixed_now):
            for index, job_id in enumerate(job_ids):
                attempt_id, _, token, expiry = self.repository.claim_attempt(
                    job_id,
                    "p0",
                    lease_owner="worker-{}".format(index),
                    lease_ttl_seconds=30,
                )
                attempts.append((job_id, attempt_id, token, expiry, index))
        for job_id, attempt_id, token, expiry, index in attempts:
            self.add_capacity_reservation_for_attempt(
                job_id,
                "p0",
                attempt_id,
                token,
                "worker-{}".format(index),
                expiry,
            )
        expiries = [item[3] for item in attempts]

        recovery_time = max(expiries) + timedelta(seconds=1)
        for _ in range(3):
            self.assertEqual(
                self.repository.recover_expired_attempts(
                    now=recovery_time, limit=1
                ),
                0,
            )
        for job_id in job_ids:
            stage = self.repository.get_stage_snapshot(job_id, "p0")
            self.assertEqual(stage["status"], StageState.PROCESSING.value)
            self.assertEqual(
                stage["attempts"][0]["status"], AttemptState.RUNNING.value
            )
            self.assertIsNone(stage["attempts"][0]["error_code"])

    def test_cancel_only_expired_lease_recovery_does_not_retry_active_jobs(self):
        owner = self.make_owner_principal(
            tenant="cancel-only-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        cancelled_job = self.create_owned_job(["cancelled-stage"], owner)
        active_job = self.create_owned_job(["active-stage"], owner)
        _cancel_attempt, _, _cancel_token, cancel_expiry = (
            self.repository.claim_attempt(
                cancelled_job,
                "cancelled-stage",
                lease_owner="cancel-only-cancelled",
                lease_ttl_seconds=30,
            )
        )
        _, _, _, active_expiry = self.repository.claim_attempt(
            active_job,
            "active-stage",
            lease_owner="cancel-only-active",
            lease_ttl_seconds=30,
        )
        self.repository.request_job_cancellation(
            cancelled_job, owner, reason="cancel-only recovery test"
        )

        recovered = self.repository.recover_expired_attempts(
            now=max(cancel_expiry, active_expiry) + timedelta(seconds=1),
            cancel_only=True,
        )
        self.assertEqual(recovered, 1)
        self.assertEqual(
            self.repository.get_job_snapshot(cancelled_job)["status"],
            JobState.CANCELLED.value,
        )
        self.assertEqual(
            self.repository.get_job_snapshot(active_job)["status"],
            JobState.RUNNING.value,
        )
        active_stage = self.repository.get_stage_snapshot(
            active_job, "active-stage"
        )
        self.assertEqual(
            active_stage["attempts"][0]["status"], AttemptState.RUNNING.value
        )

    def test_expired_lease_recovery_rejects_invalid_limits_and_naive_time(self):
        for limit in (True, False, 0, -1, 1001, 1.0):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    self.repository.recover_expired_attempts(limit=limit)

        with self.assertRaises(ValueError):
            self.repository.recover_expired_attempts(
                now=utcnow().replace(tzinfo=None)
            )

    def test_claim_event_never_persists_the_raw_lease_token(self):
        job_id = self.create_job("p0")
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-event-audit"
        )

        with self.repository._session() as session:
            event = session.query(WorkflowEventRecord).filter_by(
                attempt_id=attempt_id,
                event_type="STAGE_ATTEMPT_CLAIMED",
            ).one()

        serialized_payload = repr(event.payload_json)
        assert_canary_absent(self, token, serialized_payload, "workflow event payload")
        self.assertNotIn("lease_token", event.payload_json)
        self.assertEqual(
            event.payload_json["lease_owner"], "worker-event-audit"
        )



    def test_fail_attempt_requires_the_current_lease_token(self):
        job_id = self.create_job("p0")
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-failure-fence"
        )

        with self.assertRaises(AttemptLeaseLost):
            self.repository.fail_attempt(
                job_id, "p0", attempt_id,
                retryable=True,
                error_code="TEST_FAILURE",
            )

        self.assertTrue(self.repository.fail_attempt(
            job_id, "p0", attempt_id,
            retryable=True,
            error_code="TEST_FAILURE",
            lease_token=token,
        ))
        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "RETRY_WAIT")
        self.assertEqual(stage["attempts"][0]["status"], "RETRYABLE")

    def test_expired_worker_cannot_fail_attempt_even_with_original_token(self):
        from unittest.mock import patch

        job_id = self.create_job("p0")
        attempt_id, _, token, expires_at = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-expired-failure"
        )

        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=expires_at):
            with self.assertRaises(AttemptLeaseLost):
                self.repository.fail_attempt(
                    job_id, "p0", attempt_id,
                    retryable=False,
                    error_code="STALE_WORKER",
                    lease_token=token,
                )

        stage = self.repository.get_stage_snapshot(job_id, "p0")
        self.assertEqual(stage["status"], "PROCESSING")
        self.assertEqual(stage["attempts"][0]["status"], "RUNNING")

    def test_stage_snapshot_never_exposes_lease_token_or_digest(self):
        job_id = self.create_job("p0")
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "p0", lease_owner="worker-snapshot-boundary"
        )

        snapshot = self.repository.get_stage_snapshot(job_id, "p0")
        serialized_snapshot = repr(snapshot)
        assert_canary_absent(self, token, serialized_snapshot, "stage snapshot")
        self.assertNotIn("lease_token_hash", serialized_snapshot)
        self.assertEqual(snapshot["attempts"][0]["id"], attempt_id)



    def test_tenant_quota_fails_closed_without_policy_and_zero_disables_admission(self):
        principal = self.make_owner_principal(tenant="quota-missing")
        with self.assertRaises(TenantQuotaPolicyMissing):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="quota-missing-" + str(uuid4()),
                request_hash="q" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            )

        self.repository.provision_tenant_job_quota_policy(
            "quota-zero", 0,
            self.make_owner_principal(
                tenant="quota-operator", scopes=["video.tenant.quota.admin"]
            ),
            "Suspend tenant pending abuse investigation",
        )
        with self.assertRaises(TenantQuotaExceeded):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="quota-zero-" + str(uuid4()),
                request_hash="z" * 64,
                owner_principal=self.make_owner_principal(tenant="quota-zero"),
                quota_enforcement_enabled=True,
            )

    def test_tenant_quota_counts_nonterminal_jobs_and_releases_on_terminal_state(self):
        tenant = "quota-lifecycle-" + str(uuid4())
        principal = self.make_owner_principal(tenant=tenant)
        self.repository.provision_tenant_job_quota_policy(
            tenant, 1,
            self.make_owner_principal(
                tenant="quota-operator", scopes=["video.tenant.quota.admin"]
            ),
            "Initial tenant quota provisioning"
        )
        idempotency_key = "quota-first-" + str(uuid4())
        job_id = str(uuid4())
        self.assertEqual(
            self.repository.create_job(
                job_id=job_id,
                idempotency_key=idempotency_key,
                request_hash="a" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            ),
            (job_id, True),
        )

        # Replays do not consume another slot, even at the quota boundary.
        self.assertEqual(
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key=idempotency_key,
                request_hash="a" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            ),
            (job_id, False),
        )
        with self.assertRaises(TenantQuotaExceeded):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="quota-second-" + str(uuid4()),
                request_hash="b" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            )

        # A pending cancellation still owns its active quota slot until
        # the worker acknowledges cancellation and the Job is terminal.
        with self.repository._session.begin() as session:
            job = session.get(JobRecord, job_id)
            job.state = JobState.CANCEL_REQUESTED.value

        with self.assertRaises(TenantQuotaExceeded):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="quota-during-cancel-" + str(uuid4()),
                request_hash="d" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            )

        with self.repository._session.begin() as session:
            job = session.get(JobRecord, job_id)
            job.state = JobState.CANCELLED.value

        second_id = str(uuid4())
        self.assertEqual(
            self.repository.create_job(
                job_id=second_id,
                idempotency_key="quota-after-terminal-" + str(uuid4()),
                request_hash="c" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            ),
            (second_id, True),
        )

    def test_tenant_submission_rate_limit_counts_terminal_jobs_but_not_replays(self):
        tenant = "submission-rate-" + str(uuid4())
        principal = self.make_owner_principal(tenant=tenant)
        operator = self.make_owner_principal(
            tenant="quota-operator", scopes=["video.tenant.quota.admin"]
        )
        self.repository.provision_tenant_job_quota_policy(
            tenant, 10, operator, "One submission per rolling minute",
            max_submissions_per_minute=1,
        )

        first_job_id = str(uuid4())
        idempotency_key = "rate-limit-first-" + str(uuid4())
        first_request_hash = "1" * 64
        self.assertEqual(
            self.repository.create_job(
                job_id=first_job_id,
                idempotency_key=idempotency_key,
                request_hash=first_request_hash,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            ),
            (first_job_id, True),
        )

        # A retry returns the original job and consumes no second rate slot.
        self.assertEqual(
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key=idempotency_key,
                request_hash=first_request_hash,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            ),
            (first_job_id, False),
        )

        # Terminal completion releases the active-job quota, but the accepted
        # submission remains in the rolling 60-second rate window.
        with self.repository._session.begin() as session:
            session.get(JobRecord, first_job_id).state = JobState.FINISHED.value
        with self.assertRaisesRegex(TenantQuotaExceeded, "rate limit"):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="rate-limit-second-" + str(uuid4()),
                request_hash="2" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            )

    def test_submission_rate_limits_are_isolated_per_tenant(self):
        tenant_a = "submission-rate-a-" + str(uuid4())
        tenant_b = "submission-rate-b-" + str(uuid4())
        operator = self.make_owner_principal(
            tenant="quota-operator", scopes=["video.tenant.quota.admin"]
        )
        principal_a = self.make_owner_principal(tenant=tenant_a)
        principal_b = self.make_owner_principal(tenant=tenant_b)
        for tenant in (tenant_a, tenant_b):
            self.repository.provision_tenant_job_quota_policy(
                tenant, 10, operator, "Tenant-isolated submission rate",
                max_submissions_per_minute=1,
            )

        self.repository.create_job(
            job_id=str(uuid4()),
            idempotency_key="rate-a-" + str(uuid4()),
            request_hash="a" * 64,
            owner_principal=principal_a,
            quota_enforcement_enabled=True,
        )
        tenant_b_job = str(uuid4())
        self.assertEqual(
            self.repository.create_job(
                job_id=tenant_b_job,
                idempotency_key="rate-b-" + str(uuid4()),
                request_hash="b" * 64,
                owner_principal=principal_b,
                quota_enforcement_enabled=True,
            ),
            (tenant_b_job, True),
        )
        with self.assertRaises(TenantQuotaExceeded):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="rate-a-over-" + str(uuid4()),
                request_hash="c" * 64,
                owner_principal=principal_a,
                quota_enforcement_enabled=True,
            )

    def test_tenant_quota_policy_read_is_scoped_to_authenticated_tenant(self):
        tenant = "quota-policy-read-" + str(uuid4())
        operator = self.make_owner_principal(
            tenant="quota-operator", scopes=["video.tenant.quota.admin"]
        )
        principal = self.make_owner_principal(
            tenant=tenant, scopes=["video.jobs:read"]
        )
        self.repository.provision_tenant_job_quota_policy(
            tenant, 7, operator, "Capability disclosure policy",
            max_submissions_per_minute=19,
        )
        policy = self.repository.get_tenant_job_quota_policy(tenant, principal)
        self.assertEqual(policy["max_active_jobs"], 7)
        self.assertEqual(policy["max_submissions_per_minute"], 19)
        with self.assertRaises(AuthorizationError):
            self.repository.get_tenant_job_quota_policy(
                tenant, self.make_owner_principal(
                    tenant="different-tenant", scopes=["video.jobs:read"]
                )
            )

    def test_quota_enforcement_requires_an_authenticated_owner(self):
        with self.assertRaisesRegex(ValueError, "authenticated Job owner"):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="quota-owner-required-" + str(uuid4()),
                request_hash="o" * 64,
                quota_enforcement_enabled=True,
            )

    def test_tenant_quota_reservations_are_isolated_between_tenants(self):
        tenant_a = "quota-isolation-a-" + str(uuid4())
        tenant_b = "quota-isolation-b-" + str(uuid4())
        principal_a = self.make_owner_principal(tenant=tenant_a)
        principal_b = self.make_owner_principal(tenant=tenant_b)
        operator = self.make_owner_principal(
            tenant="quota-operator", scopes=["video.tenant.quota.admin"]
        )
        self.repository.provision_tenant_job_quota_policy(
            tenant_a, 1, operator, "Tenant A admission test"
        )
        self.repository.provision_tenant_job_quota_policy(
            tenant_b, 1, operator, "Tenant B admission test"
        )

        self.repository.create_job(
            job_id=str(uuid4()),
            idempotency_key="quota-isolation-a-" + str(uuid4()),
            request_hash="a" * 64,
            owner_principal=principal_a,
            quota_enforcement_enabled=True,
        )
        tenant_b_job = str(uuid4())
        self.assertEqual(
            self.repository.create_job(
                job_id=tenant_b_job,
                idempotency_key="quota-isolation-b-" + str(uuid4()),
                request_hash="b" * 64,
                owner_principal=principal_b,
                quota_enforcement_enabled=True,
            ),
            (tenant_b_job, True),
        )
        with self.assertRaises(TenantQuotaExceeded):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="quota-isolation-a-over-" + str(uuid4()),
                request_hash="c" * 64,
                owner_principal=principal_a,
                quota_enforcement_enabled=True,
            )

    def test_concurrent_quota_idempotent_replays_reserve_one_slot(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        tenant = "quota-replay-race-" + str(uuid4())
        principal = self.make_owner_principal(tenant=tenant)
        self.repository.provision_tenant_job_quota_policy(
            tenant, 1,
            self.make_owner_principal(
                tenant="quota-operator", scopes=["video.tenant.quota.admin"]
            ),
            "Concurrent idempotent replay test setup",
        )
        barrier = Barrier(2)
        idempotency_key = "quota-replay-" + str(uuid4())

        def submit(_index):
            barrier.wait(timeout=10)
            return self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key=idempotency_key,
                request_hash="r" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, (1, 2)))
        self.assertEqual(len({result[0] for result in results}), 1)
        self.assertEqual(sum(bool(result[1]) for result in results), 1)
        self.assertEqual(sum(not result[1] for result in results), 1)

    def test_failed_job_insert_rolls_back_its_quota_reservation(self):
        tenant = "quota-rollback-" + str(uuid4())
        principal = self.make_owner_principal(tenant=tenant)
        self.repository.provision_tenant_job_quota_policy(
            tenant, 2,
            self.make_owner_principal(
                tenant="quota-operator", scopes=["video.tenant.quota.admin"]
            ),
            "Quota transaction rollback test setup",
        )
        existing_job_id = str(uuid4())
        self.repository.create_job(
            job_id=existing_job_id,
            idempotency_key="quota-rollback-first-" + str(uuid4()),
            request_hash="f" * 64,
            owner_principal=principal,
            quota_enforcement_enabled=True,
        )

        # A duplicate primary key fails after the quota check. The failed
        # transaction must not leave a second active reservation behind.
        with self.assertRaises(IntegrityError):
            self.repository.create_job(
                job_id=existing_job_id,
                idempotency_key="quota-rollback-failed-" + str(uuid4()),
                request_hash="g" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            )

        second_job_id = str(uuid4())
        self.assertEqual(
            self.repository.create_job(
                job_id=second_job_id,
                idempotency_key="quota-rollback-after-" + str(uuid4()),
                request_hash="h" * 64,
                owner_principal=principal,
                quota_enforcement_enabled=True,
            ),
            (second_job_id, True),
        )
        with self.repository._session() as session:
            active = session.execute(
                select(func.count()).select_from(JobRecord).where(
                    JobRecord.owner_tenant_id == tenant,
                    JobRecord.state.in_([
                        JobState.QUEUED.value,
                        JobState.RUNNING.value,
                        JobState.CANCEL_REQUESTED.value,
                    ]),
                )
            ).scalar_one()
        self.assertEqual(active, 2)

    def test_concurrent_tenant_admissions_cannot_exceed_policy(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        tenant = "quota-race-" + str(uuid4())
        principal = self.make_owner_principal(tenant=tenant)
        self.repository.provision_tenant_job_quota_policy(
            tenant, 1,
            self.make_owner_principal(
                tenant="quota-operator", scopes=["video.tenant.quota.admin"]
            ),
            "Concurrency admission test setup",
        )
        barrier = Barrier(2)

        def submit(index):
            barrier.wait(timeout=10)
            try:
                return self.repository.create_job(
                    job_id=str(uuid4()),
                    idempotency_key="quota-race-{}-{}".format(tenant, index),
                    request_hash=str(index) * 64,
                    owner_principal=principal,
                    quota_enforcement_enabled=True,
                )
            except TenantQuotaExceeded:
                return "rejected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, (1, 2)))
        self.assertEqual(sum(result != "rejected" for result in results), 1)
        self.assertEqual(results.count("rejected"), 1)
        with self.repository._session() as session:
            active = session.execute(
                select(func.count()).select_from(JobRecord).where(
                    JobRecord.owner_tenant_id == tenant,
                    JobRecord.state.in_([
                        JobState.QUEUED.value, JobState.RUNNING.value,
                    ]),
                )
            ).scalar_one()
        self.assertEqual(active, 1)

    def create_owned_job(
            self, stage_keys, principal, execution_backend=None,
            operation="video.package_and_publish", enqueue_dispatch=False):
        job_id = str(uuid4())
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="cancel-" + str(uuid4()),
            request_hash="d" * 64,
            workflow_name="video.vod",
            execution_backend=execution_backend,
            stage_specs=[
                {
                    "stage_key": key,
                    "operation": operation,
                    "input": {"protocol": "hls"},
                }
                for key in stage_keys
            ],
            owner_principal=principal,
            enqueue_dispatch=enqueue_dispatch,
        )
        return job_id

    @unittest.skipUnless(
        os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
        "cursor lock wait requires PostgreSQL",
    )
    @unittest.skipUnless(
        os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
        "large tenant-head discovery requires PostgreSQL",
    )
    def test_large_tenant_backlog_cannot_hide_multiple_quiet_tenant_heads(self):
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
            session.query(WorkflowTenantDispatchCursorRecord).delete(
                synchronize_session=False
            )
        now = utcnow()
        run_id = str(uuid4())
        backlog_tenant = "a-backlog-" + run_id
        quiet_tenants = [
            "b-quiet-" + run_id,
            "c-quiet-" + run_id,
        ]
        job_tenants = {}
        records = []
        tenant_counts = [(backlog_tenant, 5001)] + [
            (tenant_id, 1) for tenant_id in quiet_tenants
        ]
        created_sequence = 0
        for tenant_id, count in tenant_counts:
            for index in range(count):
                job_id = str(uuid4())
                workflow_id = str(uuid4())
                outbox_id = str(uuid4())
                job_tenants[job_id] = tenant_id
                records.extend([
                    JobRecord(
                        id=job_id,
                        idempotency_key="fair-head-" + job_id,
                        request_hash="a" * 64,
                        reference_id="fair-head-test",
                        owner_tenant_id=tenant_id,
                        owner_issuer="https://issuer.example",
                        owner_subject="fair-head-test",
                        state=JobState.QUEUED.value,
                    ),
                    WorkflowRecord(
                        id=workflow_id,
                        job_id=job_id,
                        name="video.vod",
                        state="QUEUED",
                        execution_backend="durable_vod_v1",
                    ),
                    OutboxRecord(
                        id=outbox_id,
                        job_id=job_id,
                        workflow_id=workflow_id,
                        tenant_id=tenant_id,
                        event_type="WORKFLOW_PLAN_DISPATCH",
                        schema_version=1,
                        plan_version="1",
                        plan_fingerprint="f" * 64,
                        dedupe_key="fair-head-" + outbox_id,
                        payload_json={"schema_version": 1},
                        state="PENDING",
                        attempts=0,
                        available_at=now - timedelta(seconds=1),
                        created_at=now + timedelta(microseconds=created_sequence),
                        updated_at=now,
                    ),
                ])
                created_sequence += 1
        with self.repository._session.begin() as session:
            session.add_all(
                record for record in records if isinstance(record, JobRecord)
            )
            session.flush()
            session.add_all(
                record for record in records if isinstance(record, WorkflowRecord)
            )
            session.flush()
            session.add_all(
                record for record in records if isinstance(record, OutboxRecord)
            )
            session.flush()

        # Backfill all three tenant heads independently of the 5,001-row
        # backlog. The relay should service the two quiet heads in the next
        # two limit=1 polls rather than scanning the heavy tenant's backlog.
        self.repository.backfill_tenant_dispatch_cursors()
        outbox_selects = []
        cursor_locks = []

        def observe_queries(
                connection, cursor, statement, parameters, context, executemany):
            normalized = statement.upper()
            if "SELECT" in normalized and "WORKFLOW_OUTBOX" in normalized:
                outbox_selects.append(normalized)
            if (
                "WORKFLOW_TENANT_DISPATCH_CURSORS" in normalized
                and "FOR UPDATE" in normalized
            ):
                cursor_locks.append(normalized)

        event.listen(self.repository.engine, "before_cursor_execute", observe_queries)
        try:
            first = self.repository.claim_outbox_batch(
                "fair-head-relay-a", limit=1, now=now
            )
        finally:
            event.remove(
                self.repository.engine, "before_cursor_execute", observe_queries
            )
        second = self.repository.claim_outbox_batch(
            "fair-head-relay-b", limit=1, now=now
        )
        third = self.repository.claim_outbox_batch(
            "fair-head-relay-c", limit=1, now=now
        )
        self.assertEqual([len(first), len(second), len(third)], [1, 1, 1])
        self.assertEqual(
            [
                job_tenants[first[0]["job_id"]],
                job_tenants[second[0]["job_id"]],
                job_tenants[third[0]["job_id"]],
            ],
            [backlog_tenant] + quiet_tenants,
        )
        # Bounded active-cursor discovery, global exhausted-tenant discovery,
        # one bounded retirement query, at most one head query per active
        # tenant, and one Outbox claim query.
        self.assertLessEqual(len(outbox_selects), len(tenant_counts) + 4)
        self.assertEqual(len(cursor_locks), 1)

    @unittest.skipUnless(
        os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
        "bounded tenant cursor rotation requires PostgreSQL",
    )
    def test_tenant_outside_256_cursor_window_enters_after_one_full_batch(self):
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
            session.query(WorkflowTenantDispatchCursorRecord).delete(
                synchronize_session=False
            )
        now = utcnow()
        run_id = str(uuid4())
        tenants = ["window-{0:03d}-{1}".format(i, run_id) for i in range(258)]
        job_tenants = {}
        jobs = []
        workflows = []
        outbox_rows = []
        cursors = []
        for index, tenant in enumerate(tenants):
            job_id = str(uuid4())
            workflow_id = str(uuid4())
            outbox_id = str(uuid4())
            job_tenants[job_id] = tenant
            jobs.append(JobRecord(
                id=job_id, idempotency_key="window-" + job_id,
                request_hash="b" * 64, reference_id="cursor-window-test",
                owner_tenant_id=tenant, owner_issuer="https://issuer.example",
                owner_subject="cursor-window-test", state=JobState.QUEUED.value,
            ))
            workflows.append(WorkflowRecord(
                id=workflow_id, job_id=job_id, name="video.vod",
                state="QUEUED", execution_backend="durable_vod_v1",
            ))
            exhausted_outside_window = index == 256
            outbox_rows.append(OutboxRecord(
                id=outbox_id, job_id=job_id, workflow_id=workflow_id,
                event_type="WORKFLOW_PLAN_DISPATCH", schema_version=1,
                plan_version="1", plan_fingerprint="e" * 64,
                dedupe_key="window-" + outbox_id,
                payload_json={"schema_version": 1},
                state="PROCESSING" if exhausted_outside_window else "PENDING",
                attempts=20 if exhausted_outside_window else 0,
                locked_by="stale-relay" if exhausted_outside_window else None,
                lock_token_hash=("a" * 64) if exhausted_outside_window else None,
                lease_expires_at=(
                    now - timedelta(seconds=1) if exhausted_outside_window else None
                ),
                available_at=now - timedelta(seconds=1),
                created_at=now, updated_at=now,
            ))
            if index < 256:
                # Keep every initially selected tenant eligible after its first
                # claim; otherwise the 257th tenant would win by exclusion,
                # even if cursor advancement were broken.
                second_outbox_id = str(uuid4())
                outbox_rows.append(OutboxRecord(
                    id=second_outbox_id, job_id=job_id,
                    workflow_id=workflow_id,
                    event_type="WORKFLOW_PLAN_DISPATCH", schema_version=1,
                    plan_version="1", plan_fingerprint="e" * 64,
                    dedupe_key="window-second-" + second_outbox_id,
                    payload_json={"schema_version": 1}, state="PENDING",
                    attempts=0, available_at=now - timedelta(seconds=1),
                    created_at=now, updated_at=now,
                ))
            cursors.append(WorkflowTenantDispatchCursorRecord(
                tenant_id=tenant,
                last_claimed_at=(
                    now - timedelta(minutes=2)
                    if index < 256 else now - timedelta(minutes=1)
                ),
                updated_at=now,
            ))
        with self.repository._session.begin() as session:
            session.add_all(jobs)
            session.flush()
            session.add_all(workflows)
            session.flush()
            session.add_all(outbox_rows)
            session.add_all(cursors)
            session.flush()

        # The 257th cursor is outside the first 256 by recency and owns an
        # expired exhausted lease. The global retirement prepass must dead-letter
        # it without making it a delivery candidate. The 258th pending tenant
        # then rotates into the delivery window after the full first batch.
        first_batch = self.repository.claim_outbox_batch(
            "cursor-window-relay", limit=256, now=now
        )
        self.assertEqual(len(first_batch), 256)
        exhausted_tenant = tenants[256]
        with self.repository._session() as session:
            exhausted = session.query(OutboxRecord).filter_by(
                tenant_id=exhausted_tenant
            ).one()
            self.assertEqual(exhausted.state, "DEAD")
            self.assertEqual(exhausted.last_error, "lease_expired_retry_limit")
        next_batch = self.repository.claim_outbox_batch(
            "cursor-window-relay-next", limit=1, now=now
        )
        self.assertEqual(len(next_batch), 1)
        self.assertEqual(job_tenants[next_batch[0]["job_id"]], tenants[257])


    @unittest.skipUnless(
        os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
        "concurrent tenant cursor claims require PostgreSQL",
    )
    def test_concurrent_relays_rotate_across_tenants(self):
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
        now = datetime(2000, 1, 1, tzinfo=timezone.utc)
        run_id = str(uuid4())
        tenants = ["concurrent-a-" + run_id, "concurrent-b-" + run_id]
        job_tenants = {}
        with self.repository._session.begin() as session:
            for tenant in tenants:
                owner = self.make_owner_principal(
                    tenant=tenant, scopes=["video.jobs:create"]
                )
                job_id = self.create_owned_job(["concurrent"], owner)
                job_tenants[job_id] = tenant
                snapshot = self.repository.get_job_snapshot(job_id)
                for row_index in range(2):
                    outbox_id = str(uuid4())
                    session.add(OutboxRecord(
                        id=outbox_id,
                        job_id=job_id,
                        workflow_id=snapshot["workflow"]["id"],
                        event_type="WORKFLOW_PLAN_DISPATCH",
                        schema_version=1,
                        plan_version="1",
                        plan_fingerprint="a" * 64,
                        dedupe_key="concurrent-tenant-{}-{}".format(
                            tenant, row_index
                        ),
                        payload_json={"schema_version": 1},
                        state="PENDING",
                        attempts=0,
                        available_at=now - timedelta(seconds=1),
                        created_at=now,
                        updated_at=now,
                    ))
        # These fixtures insert Outbox rows directly rather than using the
        # production enqueue transaction, so backfill their cursor membership.
        self.repository.backfill_tenant_dispatch_cursors()
        barrier = threading.Barrier(2)
        def claim(relay_name):
            barrier.wait(timeout=5)
            return self.repository.claim_outbox_batch(
                relay_name, limit=1, now=now
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(claim, "concurrent-relay-a")
            second = executor.submit(claim, "concurrent-relay-b")
            first_batch = first.result(timeout=10)
            second_batch = second.result(timeout=10)

        self.assertEqual(len(first_batch), 1)
        self.assertEqual(len(second_batch), 1)
        self.assertNotEqual(first_batch[0]["id"], second_batch[0]["id"])
        observed_tenants = {
            job_tenants[first_batch[0]["job_id"]],
            job_tenants[second_batch[0]["job_id"]],
        }
        self.assertEqual(observed_tenants, set(tenants))

    def test_outbox_lease_starts_after_tenant_cursor_lock_wait(self):
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
        tenant = "cursor-lock-wait-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant, scopes=["video.jobs:create"]
        )
        job_id = self.create_owned_job(["cursor-lock"], owner)
        snapshot = self.repository.get_job_snapshot(job_id)
        now = utcnow()
        outbox_id = str(uuid4())
        with self.repository._session.begin() as session:
            cursor = session.get(WorkflowTenantDispatchCursorRecord, tenant)
            if cursor is None:
                session.add(WorkflowTenantDispatchCursorRecord(
                    tenant_id=tenant, last_claimed_at=None, updated_at=now,
                ))
            else:
                cursor.last_claimed_at = None
                cursor.updated_at = now
            session.add(OutboxRecord(
                id=outbox_id, job_id=job_id,
                workflow_id=snapshot["workflow"]["id"],
                event_type="WORKFLOW_PLAN_DISPATCH", schema_version=1,
                plan_version="1", plan_fingerprint="f" * 64,
                dedupe_key="cursor-lock-wait-" + outbox_id,
                payload_json={"schema_version": 1}, state="PENDING",
                attempts=0, available_at=now - timedelta(seconds=1),
                created_at=now, updated_at=now,
            ))
        lock_session = self.repository._session()
        lock_transaction = lock_session.begin()
        lock_session.query(WorkflowTenantDispatchCursorRecord).filter_by(
            tenant_id=tenant
        ).with_for_update().one()
        waiting_on_cursor = threading.Event()

        def observe_cursor_lock(
                connection, cursor, statement, parameters, context, executemany):
            normalized = statement.upper()
            if (
                "WORKFLOW_TENANT_DISPATCH_CURSORS" in normalized
                and "FOR UPDATE" in normalized
            ):
                waiting_on_cursor.set()

        event.listen(self.repository.engine, "before_cursor_execute", observe_cursor_lock)
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    self.repository.claim_outbox_batch,
                    "cursor-lock-wait-relay", lease_ttl_seconds=5, limit=1,
                )
                try:
                    self.assertTrue(
                        waiting_on_cursor.wait(timeout=5),
                        "relay did not reach the tenant cursor lock",
                    )
                    time.sleep(6.2)
                    released_at = utcnow()
                    lock_transaction.commit()
                    lock_session.close()
                    claimed = future.result(timeout=5)
                finally:
                    if lock_transaction.is_active:
                        lock_transaction.rollback()
                    lock_session.close()
        finally:
            event.remove(
                self.repository.engine, "before_cursor_execute",
                observe_cursor_lock,
            )
        self.assertEqual(len(claimed), 1)
        lease_expires_at = datetime.fromisoformat(
            claimed[0]["lease_expires_at"]
        )
        self.assertGreater(lease_expires_at, released_at)
        self.assertGreater(lease_expires_at, utcnow())
        with self.repository._session() as session:
            cursor = session.get(WorkflowTenantDispatchCursorRecord, tenant)
            self.assertGreaterEqual(cursor.last_claimed_at, released_at)

    def test_outbox_tenant_cursor_timestamp_never_moves_backwards(self):
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
        base = datetime(2000, 1, 1, tzinfo=timezone.utc)
        run_id = str(uuid4())
        owner = self.make_owner_principal(
            tenant="cursor-monotonic-" + run_id,
            scopes=["video.jobs:create"],
        )
        jobs = [
            self.create_owned_job(["cursor"], owner),
            self.create_owned_job(["cursor"], owner),
        ]
        with self.repository._session.begin() as session:
            for index, job_id in enumerate(jobs):
                snapshot = self.repository.get_job_snapshot(job_id)
                outbox_id = str(uuid4())
                session.add(OutboxRecord(
                    id=outbox_id,
                    job_id=job_id,
                    workflow_id=snapshot["workflow"]["id"],
                    event_type="WORKFLOW_PLAN_DISPATCH",
                    schema_version=1,
                    plan_version="1",
                    plan_fingerprint="e" * 64,
                    dedupe_key="cursor-monotonic-" + outbox_id,
                    payload_json={"schema_version": 1},
                    state="PENDING",
                    attempts=0,
                    available_at=base - timedelta(seconds=1),
                    created_at=base + timedelta(microseconds=index),
                    updated_at=base,
                ))
        self.repository.backfill_tenant_dispatch_cursors()
        first = self.repository.claim_outbox_batch(
            "cursor-monotonic-relay", limit=1, now=base
        )
        self.assertEqual(len(first), 1)
        with self.repository._session() as session:
            cursor = session.get(
                WorkflowTenantDispatchCursorRecord, owner.tenant_id
            )
            first_timestamp = cursor.last_claimed_at
        older = self.repository.claim_outbox_batch(
            "cursor-monotonic-relay", limit=1,
            now=base - timedelta(seconds=1),
        )
        self.assertEqual(len(older), 1)
        with self.repository._session() as session:
            cursor = session.get(
                WorkflowTenantDispatchCursorRecord, owner.tenant_id
            )
            self.assertEqual(cursor.last_claimed_at, first_timestamp)

    def test_outbox_claims_round_robin_across_tenants_in_postgres(self):
        # Isolate this claim from earlier fixtures in the shared PostgreSQL
        # test database; only rows deliberately backdated to this instant are due.
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
        now = datetime(2000, 1, 1, tzinfo=timezone.utc)
        # Keep the 3/2/1 burst shape over many claim cycles so fairness
        # is measured across sustained relay batches, not only one snapshot.
        run_id = str(uuid4())
        tenants = [
            "fair-tenant-a-" + run_id,
            "fair-tenant-b-" + run_id,
            "fair-tenant-c-" + run_id,
        ]
        tenant_counts = {tenant_id: 20 for tenant_id in tenants}
        job_tenants = {}
        for tenant_id, count in tenant_counts.items():
            owner = self.make_owner_principal(
                tenant=tenant_id,
                scopes=["video.jobs:create"],
            )
            for _ in range(count):
                job_id = self.create_owned_job(
                    ["pending"], owner
                )
                job_tenants[job_id] = tenant_id
                snapshot = self.repository.get_job_snapshot(job_id)
                outbox_id = str(uuid4())
                with self.repository._session.begin() as session:
                    session.add(OutboxRecord(
                        id=outbox_id,
                        job_id=job_id,
                        workflow_id=snapshot["workflow"]["id"],
                        event_type="WORKFLOW_PLAN_DISPATCH",
                        schema_version=1,
                        plan_version="1",
                        plan_fingerprint="a" * 64,
                        dedupe_key="fair-outbox-" + outbox_id,
                        payload_json={"schema_version": 1},
                        state="PENDING",
                        attempts=0,
                        available_at=now - timedelta(seconds=1),
                        created_at=now,
                        updated_at=now,
                    ))

        self.repository.backfill_tenant_dispatch_cursors()
        claimed = []
        for index in range(60):
            batch = self.repository.claim_outbox_batch(
                "fairness-relay",
                limit=1,
                now=now + timedelta(microseconds=index),
            )
            self.assertEqual(len(batch), 1)
            claimed.extend(batch)
        observed = [job_tenants[item["job_id"]] for item in claimed]
        expected = tenants * 20
        self.assertEqual(observed, expected)
        self.assertEqual(len(observed), sum(tenant_counts.values()))

    def test_outbox_claim_continues_after_expired_claim_is_dead_lettered(self):
        # The integration database is shared by test methods. Remove only
        # ephemeral Outbox rows so this claim sees exactly this fixture's work.
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
        now = datetime(2000, 1, 1, tzinfo=timezone.utc)
        run_id = str(uuid4())
        dead_owner = self.make_owner_principal(
            tenant="00-dead-letter-" + run_id,
            scopes=["video.jobs:create"],
        )
        pending_owner = self.make_owner_principal(
            tenant="01-pending-" + run_id,
            scopes=["video.jobs:create"],
        )
        dead_job = self.create_owned_job(["dead-letter"], dead_owner)
        pending_job = self.create_owned_job(["pending"], pending_owner)
        dead_snapshot = self.repository.get_job_snapshot(dead_job)
        pending_snapshot = self.repository.get_job_snapshot(pending_job)
        dead_id = str(uuid4())
        pending_id = str(uuid4())
        with self.repository._session.begin() as session:
            session.add(OutboxRecord(
                id=dead_id,
                job_id=dead_job,
                workflow_id=dead_snapshot["workflow"]["id"],
                event_type="WORKFLOW_PLAN_DISPATCH",
                schema_version=1,
                plan_version="1",
                plan_fingerprint="b" * 64,
                dedupe_key="dead-letter-" + dead_id,
                payload_json={"schema_version": 1},
                state="PROCESSING",
                attempts=1,
                available_at=now - timedelta(seconds=2),
                created_at=now - timedelta(seconds=2),
                updated_at=now - timedelta(seconds=2),
                locked_by="crashed-relay",
                lock_token_hash="c" * 64,
                lease_expires_at=now - timedelta(seconds=1),
            ))
            session.add(OutboxRecord(
                id=pending_id,
                job_id=pending_job,
                workflow_id=pending_snapshot["workflow"]["id"],
                event_type="WORKFLOW_PLAN_DISPATCH",
                schema_version=1,
                plan_version="1",
                plan_fingerprint="d" * 64,
                dedupe_key="pending-after-dead-letter-" + pending_id,
                payload_json={"schema_version": 1},
                state="PENDING",
                attempts=0,
                available_at=now - timedelta(seconds=1),
                created_at=now - timedelta(seconds=1),
                updated_at=now - timedelta(seconds=1),
            ))

        self.repository.backfill_tenant_dispatch_cursors()
        claimed = self.repository.claim_outbox_batch(
            "replacement-relay", limit=1, max_attempts=1, now=now
        )
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["id"], pending_id)
        with self.repository._session() as session:
            dead = session.get(OutboxRecord, dead_id)
            pending = session.get(OutboxRecord, pending_id)
            self.assertEqual(dead.state, "DEAD")
            self.assertEqual(pending.state, "PROCESSING")
            self.assertEqual(pending.attempts, 1)

    def test_job_cancellation_authorizes_owner_before_mutating_state(self):
        owner = self.make_owner_principal(
            tenant="cancel-owner-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        job_id = self.create_owned_job(["pending"], owner)
        foreign = self.make_owner_principal(
            tenant="cancel-foreign-" + str(uuid4()),
            scopes=["video.jobs:cancel"],
        )

        with self.assertRaises(AuthorizationError):
            self.repository.request_job_cancellation(
                job_id, foreign, reason="unauthorized"
            )

        self.assertEqual(
            self.repository.get_job_snapshot(job_id)["status"],
            JobState.QUEUED.value,
        )

    def test_job_cancellation_suppresses_pending_stages_and_outbox(self):
        owner = self.make_owner_principal(
            tenant="cancel-pending-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        job_id = self.create_owned_job(["pending-a", "pending-b"], owner)
        snapshot = self.repository.get_job_snapshot(job_id)
        workflow_id = snapshot["workflow"]["id"]
        outbox_id = str(uuid4())
        with self.repository._session.begin() as session:
            session.add(OutboxRecord(
                id=outbox_id,
                job_id=job_id,
                workflow_id=workflow_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
                schema_version=1,
                plan_version="1",
                plan_fingerprint="e" * 64,
                dedupe_key="cancel-outbox-" + outbox_id,
                payload_json={"schema_version": 1},
                state="PENDING",
                attempts=0,
            ))
            processing_id = str(uuid4())
            session.add(OutboxRecord(
                id=processing_id,
                job_id=job_id,
                workflow_id=workflow_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
                schema_version=1,
                plan_version="1",
                plan_fingerprint="e" * 64,
                dedupe_key="cancel-processing-" + processing_id,
                payload_json={"schema_version": 1},
                state="PROCESSING",
                attempts=1,
                locked_by="relay-worker",
                lock_token_hash="f" * 64,
                lease_expires_at=utcnow() + timedelta(seconds=60),
            ))

        result = self.repository.request_job_cancellation(
            job_id, owner, reason="operator requested"
        )
        self.assertTrue(result["requested"])
        self.assertEqual(result["status"], JobState.CANCELLED.value)
        cancelled = self.repository.get_job_snapshot(job_id)
        self.assertEqual(cancelled["status"], JobState.CANCELLED.value)
        self.assertEqual(
            {stage["status"] for stage in cancelled["stages"]},
            {StageState.CANCELLED.value},
        )
        self.assertEqual(
            [event["type"] for event in cancelled["events"]].count(
                "JOB_CANCELLATION_REQUESTED"
            ),
            1,
        )
        self.assertEqual(
            [event["type"] for event in cancelled["events"]].count(
                "JOB_CANCELLED"
            ),
            1,
        )
        with self.repository._session() as session:
            outbox = session.get(OutboxRecord, outbox_id)
            self.assertEqual(outbox.state, "CANCELLED")
            self.assertEqual(outbox.last_error, "job_cancel_requested")
            self.assertIsNone(outbox.lock_token_hash)
            self.assertIsNone(outbox.lease_expires_at)
            processing = session.get(OutboxRecord, processing_id)
            self.assertEqual(processing.state, "CANCELLED")
            self.assertEqual(processing.last_error, "job_cancel_requested")
            self.assertIsNone(processing.locked_by)
            self.assertIsNone(processing.lock_token_hash)
            self.assertIsNone(processing.lease_expires_at)

        repeated = self.repository.request_job_cancellation(
            job_id, owner, reason="duplicate request"
        )
        self.assertFalse(repeated["requested"])
        self.assertEqual(repeated["status"], JobState.CANCELLED.value)

    def test_active_attempt_must_acknowledge_before_job_is_terminal(self):
        owner = self.make_owner_principal(
            tenant="cancel-active-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        job_id = self.create_owned_job(["active", "pending"], owner)
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "active", lease_owner="cancel-active-worker"
        )

        result = self.repository.request_job_cancellation(
            job_id, owner, reason="operator requested"
        )
        self.assertEqual(result["status"], "CANCEL_REQUESTED")
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], "CANCEL_REQUESTED")
        stages = {stage["key"]: stage for stage in snapshot["stages"]}
        self.assertEqual(stages["active"]["status"], StageState.PROCESSING.value)
        self.assertEqual(stages["pending"]["status"], StageState.CANCELLED.value)
        self.assertEqual(
            stages["active"]["attempts"][-1]["status"], AttemptState.RUNNING.value
        )
        with self.assertRaises(InvalidStateTransition):
            self.repository.claim_attempt(
                job_id, "pending", lease_owner="late-dispatch"
            )

        self.assertTrue(self.repository.cancel_attempt(
            job_id, "active", attempt_id,
            reason="worker stopped process tree",
            lease_token=token,
        ))
        terminal = self.repository.get_job_snapshot(job_id)
        self.assertEqual(terminal["status"], JobState.CANCELLED.value)
        stages = {stage["key"]: stage for stage in terminal["stages"]}
        self.assertEqual(stages["active"]["status"], StageState.CANCELLED.value)
        self.assertEqual(
            stages["active"]["attempts"][-1]["status"],
            AttemptState.CANCELLED.value,
        )
        self.assertTrue(any(
            event["type"] == "JOB_CANCELLED"
            for event in terminal["events"]
        ))

    def test_retryable_failure_after_cancellation_is_acknowledgement_not_retry(self):
        owner = self.make_owner_principal(
            tenant="cancel-retry-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        job_id = self.create_owned_job(["active"], owner)
        attempt_id, _, token, _ = self.repository.claim_attempt(
            job_id, "active", lease_owner="cancel-retry-worker"
        )
        self.repository.request_job_cancellation(
            job_id, owner, reason="operator requested"
        )

        self.assertFalse(self.repository.fail_attempt(
            job_id, "active", attempt_id,
            retryable=True,
            error_code="WORKER_INTERRUPTED",
            error_message="worker stopped during cancellation",
            lease_token=token,
        ))
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.CANCELLED.value)
        self.assertEqual(
            snapshot["stages"][0]["attempts"][-1]["status"],
            AttemptState.CANCELLED.value,
        )
        self.assertEqual(snapshot["stages"][0]["status"], StageState.CANCELLED.value)

    def test_expired_active_attempt_acknowledges_cancellation_without_retry(self):
        owner = self.make_owner_principal(
            tenant="cancel-expired-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        job_id = self.create_owned_job(["active"], owner)
        attempt_id, _, _token, _ = self.repository.claim_attempt(
            job_id, "active", lease_owner="cancel-expired-worker"
        )
        self.repository.request_job_cancellation(
            job_id, owner, reason="operator requested"
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = utcnow() - timedelta(seconds=1)

        recovered = self.repository.recover_expired_attempts(
            now=utcnow() + timedelta(seconds=1), limit=1000
        )
        # The sweep may also recover unrelated expired leases left by other
        # integration fixtures; the Job/Stage/Attempt assertions below prove
        # that this cancellation was actually finalized.
        self.assertGreaterEqual(recovered, 1)
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.CANCELLED.value)
        self.assertEqual(
            snapshot["stages"][0]["attempts"][-1]["status"],
            AttemptState.CANCELLED.value,
        )
        self.assertEqual(snapshot["stages"][0]["status"], StageState.CANCELLED.value)

    def test_start_attempt_cannot_replay_or_reopen_cancel_requested_job(self):
        owner = self.make_owner_principal(
            tenant="cancel-start-attempt-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        job_id = self.create_owned_job(["active"], owner)
        attempt_id, _number, _token, _expiry = self.repository.claim_attempt(
            job_id,
            "active",
            execution_ref="cancel-start-attempt-worker",
            lease_owner="cancel-start-attempt-worker",
        )
        self.repository.request_job_cancellation(
            job_id, owner, reason="operator requested"
        )

        with self.assertRaises(InvalidStateTransition):
            self.repository.start_attempt(
                job_id,
                "active",
                execution_ref="cancel-start-attempt-worker",
            )

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.CANCEL_REQUESTED.value)
        self.assertEqual(
            snapshot["stages"][0]["attempts"][-1]["id"], attempt_id
        )
        self.assertEqual(
            snapshot["stages"][0]["attempts"][-1]["status"],
            AttemptState.RUNNING.value,
        )

    def test_stale_recovery_acknowledges_cancel_requested_job_without_retry(self):
        owner = self.make_owner_principal(
            tenant="cancel-stale-recovery-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        job_id = self.create_owned_job(["active"], owner)
        attempt_id, _number = self.repository.start_attempt(
            job_id, "active", execution_ref="stale-cancelled-worker"
        )
        self.repository.request_job_cancellation(
            job_id, owner, reason="operator requested"
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.started_at = utcnow() - timedelta(minutes=5)

        recovered = self.repository.recover_stale_attempts(
            older_than=utcnow() - timedelta(minutes=1),
            limit=1000,
        )
        self.assertGreaterEqual(recovered, 1)
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.CANCELLED.value)
        self.assertEqual(
            snapshot["stages"][0]["attempts"][-1]["status"],
            AttemptState.CANCELLED.value,
        )
        self.assertEqual(
            snapshot["stages"][0]["status"], StageState.CANCELLED.value
        )

    def test_claim_racing_with_cancellation_cannot_start_after_request(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        owner = self.make_owner_principal(
            tenant="cancel-race-" + str(uuid4()),
            scopes=["video.jobs:create", "video.jobs:cancel"],
        )
        job_id = self.create_owned_job(["race"], owner)
        barrier = Barrier(2)

        def claim():
            barrier.wait(timeout=10)
            try:
                return self.repository.claim_attempt(
                    job_id, "race", lease_owner="racing-worker"
                )
            except InvalidStateTransition:
                return None

        def cancel():
            barrier.wait(timeout=10)
            return self.repository.request_job_cancellation(
                job_id, owner, reason="racing cancellation"
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            claim_future = pool.submit(claim)
            cancel_future = pool.submit(cancel)
            claimed = claim_future.result(timeout=30)
            cancellation = cancel_future.result(timeout=30)

        self.assertTrue(cancellation["requested"])
        if claimed is not None:
            attempt_id, _number, token, _expiry = claimed
            snapshot = self.repository.get_job_snapshot(job_id)
            self.assertEqual(snapshot["status"], "CANCEL_REQUESTED")
            self.repository.cancel_attempt(
                job_id, "race", attempt_id,
                reason="worker observed cancellation",
                lease_token=token,
            )
        self.assertEqual(
            self.repository.get_job_snapshot(job_id)["status"],
            JobState.CANCELLED.value,
        )






    def test_outbox_telemetry_uses_postgres_timeout_and_records_lease_loss(self):
        job_id = str(uuid4())
        plan = build_vod_execution_plan(job_id, {
            "video": {"bucket": "source", "key": "telemetry-input.mp4"},
            "playlists": [{
                "bucket": "output",
                "key": "telemetry-master.m3u8",
                "protocol": "hls",
            }],
        })
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="outbox-telemetry-" + job_id,
            request_hash="c" * 64,
            workflow_name="video.vod",
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        with self.repository._session() as session:
            outbox_id = session.execute(
                select(OutboxRecord.id).where(OutboxRecord.job_id == job_id)
            ).scalar_one()

        now = utcnow() + timedelta(seconds=1)
        before = self.repository.get_outbox_telemetry(
            now=now, statement_timeout_ms=2000
        )
        self.assertGreaterEqual(before["states"]["pending"], 1)
        self.assertIsNotNone(before["oldest_pending_age_seconds"])

        self.assertTrue(self.repository.record_outbox_lease_lost(
            outbox_id, "publish_ack_claim_lost"
        ))
        after = self.repository.get_outbox_telemetry(
            now=now + timedelta(seconds=1),
            statement_timeout_ms=5000,
        )
        self.assertGreaterEqual(after["outcomes"]["lease_loss"], 1)
        self.assertGreaterEqual(after["states"]["pending"], 1)


    def test_owned_outbox_rows_register_the_authoritative_tenant_cursor(self):
        tenant_id = "outbox-owner-" + str(uuid4())
        principal = self.make_owner_principal(tenant_id)
        job_id = str(uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "root",
                "operation": "video.input.check",
                "stage_key": "root",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "fixed",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 1,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="outbox-owner-" + job_id,
            request_hash="e" * 64,
            workflow_name="video.vod",
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
            owner_principal=principal,
        )
        with self.repository._session() as session:
            outbox = session.query(OutboxRecord).filter_by(
                job_id=job_id
            ).one()
            cursor = session.get(WorkflowTenantDispatchCursorRecord, tenant_id)
            self.assertEqual(outbox.tenant_id, tenant_id)
            self.assertIsNotNone(cursor)



    def test_tenant_head_discovery_has_bounded_index_work_at_5k_and_50k_backlogs(self):
        import json

        now = utcnow()
        small_tenant = "head-small-" + str(uuid4())
        large_tenant = "head-large-" + str(uuid4())
        small_owner = self.make_owner_principal(
            tenant=small_tenant, scopes=["video.jobs:create"]
        )
        large_owner = self.make_owner_principal(
            tenant=large_tenant, scopes=["video.jobs:create"]
        )
        small_job = self.create_owned_job(["small-head"], small_owner)
        large_job = self.create_owned_job(["large-head"], large_owner)
        small_snapshot = self.repository.get_job_snapshot(small_job)
        large_snapshot = self.repository.get_job_snapshot(large_job)

        def rows_for(tenant, job_id, workflow_id, count, available_at):
            for start in range(0, count, 1000):
                batch = []
                for index in range(start, min(start + 1000, count)):
                    outbox_id = str(uuid4())
                    batch.append({
                        "id": outbox_id,
                        "job_id": job_id,
                        "workflow_id": workflow_id,
                        "tenant_id": tenant,
                        "event_type": "WORKFLOW_PLAN_DISPATCH",
                        "schema_version": 1,
                        "plan_version": "1",
                        "plan_fingerprint": "a" * 64,
                        "dedupe_key": "head-bench-{}-{}".format(tenant, index),
                        "payload_json": {"schema_version": 1},
                        "state": "PENDING",
                        "attempts": 0,
                        "available_at": available_at,
                        "created_at": now,
                        "updated_at": now,
                    })
                session.execute(OutboxRecord.__table__.insert(), batch)

        with self.repository._session.begin() as session:
            session.query(OutboxRecord).filter(
                OutboxRecord.job_id.in_((small_job, large_job))
            ).delete(synchronize_session=False)
            unrelated = ~OutboxRecord.job_id.in_((small_job, large_job))
            session.query(OutboxRecord).filter(
                unrelated, OutboxRecord.state == "PENDING"
            ).update(
                {"available_at": now + timedelta(hours=1)},
                synchronize_session=False,
            )
            session.query(OutboxRecord).filter(
                unrelated, OutboxRecord.state == "PROCESSING"
            ).update(
                {"lease_expires_at": now + timedelta(hours=1)},
                synchronize_session=False,
            )
            for tenant in (small_tenant, large_tenant):
                if session.get(WorkflowTenantDispatchCursorRecord, tenant) is None:
                    session.add(WorkflowTenantDispatchCursorRecord(
                        tenant_id=tenant, last_claimed_at=None, updated_at=now,
                    ))
            rows_for(
                small_tenant, small_job, small_snapshot["workflow"]["id"],
                5001, now - timedelta(seconds=1),
            )
            rows_for(
                large_tenant, large_job, large_snapshot["workflow"]["id"],
                50001, now + timedelta(seconds=1),
            )
            session.execute(text("ANALYZE workflow_outbox"))

        def explain_claim(relay_name, expected_tenant):
            captured = {}

            def capture_head_query(
                    connection, cursor, statement, parameters, context,
                    executemany):
                normalized = statement.lower()
                if "row_number()" in normalized and "workflow_outbox" in normalized:
                    # Fail fast if a supposedly bounded tenant-head probe regresses
                    # into a backlog-proportional scan or waits on a stale row lock.
                    cursor.execute("SET LOCAL statement_timeout = '10000ms'")
                    captured["statement"] = statement
                    captured["parameters"] = parameters

            event.listen(
                self.repository.engine, "before_cursor_execute",
                capture_head_query,
            )
            try:
                claimed = self.repository.claim_outbox_batch(
                    relay_name, limit=1, now=now
                )
            finally:
                event.remove(
                    self.repository.engine, "before_cursor_execute",
                    capture_head_query,
                )
            self.assertEqual(len(claimed), 1)
            with self.repository._session() as session:
                claimed_row = session.get(OutboxRecord, claimed[0]["id"])
                self.assertEqual(claimed_row.tenant_id, expected_tenant)
            self.assertIn("statement", captured)

            with self.repository.engine.begin() as connection:
                connection.exec_driver_sql(
                    "SET LOCAL statement_timeout = '10000ms'"
                )
                raw = connection.exec_driver_sql(
                    "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
                    + captured["statement"],
                    captured["parameters"],
                ).scalar_one()
            document = raw if isinstance(raw, list) else json.loads(raw)
            root = document[0]["Plan"]

            def walk(node):
                yield node
                for child in node.get("Plans", []):
                    yield from walk(child)

            nodes = list(walk(root))
            outbox_nodes = [
                node for node in nodes
                if node.get("Relation Name") == "workflow_outbox"
            ]
            self.assertTrue(outbox_nodes)
            self.assertFalse(any(
                node.get("Node Type") == "Seq Scan" for node in outbox_nodes
            ))
            index_nodes = [
                node for node in outbox_nodes
                if node.get("Index Name") == "ix_workflow_outbox_tenant_head"
            ]
            self.assertTrue(index_nodes)
            self.assertTrue(all(
                node.get("Actual Rows", 0) <= 4 for node in index_nodes
            ))
            buffers = (
                root.get("Shared Hit Blocks", 0)
                + root.get("Shared Read Blocks", 0)
            )
            return buffers

        small_buffers = explain_claim("head-small-plan", small_tenant)
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).filter(
                OutboxRecord.tenant_id == small_tenant
            ).update(
                {"available_at": now + timedelta(seconds=1)},
                synchronize_session=False,
            )
            session.query(OutboxRecord).filter(
                OutboxRecord.tenant_id == large_tenant
            ).update(
                {"available_at": now - timedelta(seconds=1)},
                synchronize_session=False,
            )
            session.execute(text("ANALYZE workflow_outbox"))

        large_buffers = explain_claim("head-large-plan", large_tenant)
        self.assertLessEqual(small_buffers, 100)
        self.assertLessEqual(large_buffers, 100)
        self.assertLessEqual(
            large_buffers, small_buffers * 3 + 20,
            "50,001-row tenant backlog must not cause backlog-proportional reads",
        )


    @unittest.skipUnless(
        os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
        "bounded Outbox query plans require PostgreSQL",
    )

    def test_first_cpu_pool_activation_rejects_nonterminal_unowned_jobs(self):
        self.create_job("unowned-before-pool")
        operator = self.make_owner_principal(
            tenant="capacity-admin",
            scopes=["video.capacity.admin"],
        )
        with self.assertRaisesRegex(
                InvalidStateTransition, "non-terminal unowned Job"):
            self.repository.provision_capacity_pool(
                "first-cpu-pool",
                8,
                operator,
                reason="first CPU pool activation test",
            )
        with self.repository._session() as session:
            self.assertIsNone(session.get(CapacityPoolRecord, "first-cpu-pool"))


    def _finish_shared_test_jobs_for_capacity_activation(self):
        # This PostgreSQL class intentionally reuses one disposable database.
        # Clear earlier test fixtures so activation assertions are independent
        # of the order in which other repository tests created Jobs/Attempts.
        with self.repository._session.begin() as session:
            session.query(AttemptRecord).filter(
                AttemptRecord.state == AttemptState.RUNNING.value
            ).update(
                {AttemptRecord.state: AttemptState.FAILED.value},
                synchronize_session=False,
            )
            session.query(StageRecord).update(
                {StageRecord.status: StageState.FINISHED.value},
                synchronize_session=False,
            )
            session.query(WorkflowRecord).update(
                {WorkflowRecord.state: "FINISHED"},
                synchronize_session=False,
            )
            session.query(JobRecord).update(
                {JobRecord.state: JobState.FINISHED.value},
                synchronize_session=False,
            )

    def test_first_cpu_pool_activation_rejects_owned_nonterminal_legacy_jobs(self):
        self._finish_shared_test_jobs_for_capacity_activation()
        owner = self.make_owner_principal(
            tenant="owned-legacy-before-pool",
            scopes=["video.jobs:create"],
        )
        self.create_owned_job(
            ["owned-legacy-stage"],
            owner,
            execution_backend="celery",
            enqueue_dispatch=False,
        )
        operator = self.make_owner_principal(
            tenant="capacity-admin",
            scopes=["video.capacity.admin"],
        )
        with self.assertRaisesRegex(
                InvalidStateTransition, "non-terminal legacy Job"):
            self.repository.provision_capacity_pool(
                "first-cpu-pool",
                8,
                operator,
                reason="reject owned legacy work before activation",
            )
        with self.repository._session() as session:
            self.assertIsNone(session.get(CapacityPoolRecord, "first-cpu-pool"))
        self._finish_shared_test_jobs_for_capacity_activation()

    def test_enabled_cpu_pool_rejects_new_owned_legacy_backed_jobs(self):
        with self.repository._session.begin() as session:
            session.add(CapacityPoolRecord(
                pool_id="active-cpu-pool-" + str(uuid4()),
                pool_kind="CPU",
                cpu_capacity_units=8,
                enabled=True,
                policy_version=1,
            ))
        owner = self.make_owner_principal(
            tenant="new-legacy-owner",
            scopes=["video.jobs:create"],
        )
        with self.assertRaisesRegex(
                InvalidStateTransition, "durable workflow dispatch"):
            self.create_owned_job(
                ["new-legacy-stage"],
                owner,
                execution_backend="celery",
                enqueue_dispatch=False,
            )

    def test_start_attempt_takes_shared_capacity_activation_gate(self):
        job_id = self.create_job("legacy-start")
        shared_locks = []

        def capture_shared_lock(
                connection, cursor, statement, parameters, context,
                executemany):
            if "PG_ADVISORY_XACT_LOCK_SHARED" in statement.upper():
                shared_locks.append(statement)

        event.listen(
            self.repository.engine, "before_cursor_execute", capture_shared_lock
        )
        try:
            self.repository.start_attempt(
                job_id, "legacy-start", execution_backend="celery"
            )
        finally:
            event.remove(
                self.repository.engine, "before_cursor_execute", capture_shared_lock
            )
        self.assertEqual(len(shared_locks), 1)

    def test_z_tenant_head_query_plans_remain_bounded_for_pending_and_expired_backlogs(self):
        import json

        now = utcnow()
        small_tenant = "a-pending-small-" + str(uuid4())
        large_tenant = "b-pending-large-" + str(uuid4())
        baseline_tenant = "c-expired-baseline-" + str(uuid4())
        large_prefix_tenant = "d-expired-prefix-" + str(uuid4())
        tenants = (
            small_tenant, large_tenant, baseline_tenant, large_prefix_tenant
        )
        jobs = {}
        workflows = {}
        for tenant_id, stage_key in (
                (small_tenant, "pending-small"),
                (large_tenant, "pending-large"),
                (baseline_tenant, "expired-baseline"),
                (large_prefix_tenant, "expired-prefix")):
            principal = self.make_owner_principal(
                tenant=tenant_id, scopes=["video.jobs:create"]
            )
            job_id = self.create_owned_job([stage_key], principal)
            jobs[tenant_id] = job_id
            workflows[tenant_id] = self.repository.get_job_snapshot(
                job_id
            )["workflow"]["id"]

        def insert_rows(
                session, tenant_id, job_id, workflow_id, count, state,
                available_at, lease_expires_at=None):
            for start in range(0, count, 1000):
                batch = []
                for index in range(start, min(start + 1000, count)):
                    row_id = str(uuid4())
                    row = {
                        "id": row_id,
                        "job_id": job_id,
                        "workflow_id": workflow_id,
                        "tenant_id": tenant_id,
                        "event_type": "WORKFLOW_PLAN_DISPATCH",
                        "schema_version": 1,
                        "plan_version": "1",
                        "plan_fingerprint": "a" * 64,
                        "dedupe_key": "bounded-head-" + row_id,
                        "payload_json": {"schema_version": 1},
                        "state": state,
                        "attempts": 0 if state == "PENDING" else 1,
                        "available_at": available_at,
                        "created_at": now,
                        "updated_at": now,
                    }
                    if state == "PROCESSING":
                        row.update({
                            "locked_by": "bounded-head-worker",
                            "lock_token_hash": "b" * 64,
                            "lease_expires_at": lease_expires_at,
                        })
                    batch.append(row)
                session.execute(OutboxRecord.__table__.insert(), batch)

        def explain_claim(relay_name, expected_index, expected_tenant):
            captured = {}

            def capture_head_query(
                    connection, cursor, statement, parameters, context,
                    executemany):
                normalized = statement.lower()
                if "row_number()" in normalized and "workflow_outbox" in normalized:
                    # Fail fast if a supposedly bounded tenant-head probe regresses
                    # into a backlog-proportional scan or waits on a stale row lock.
                    cursor.execute("SET LOCAL statement_timeout = '10000ms'")
                    captured["statement"] = statement
                    captured["parameters"] = parameters

            event.listen(
                self.repository.engine, "before_cursor_execute",
                capture_head_query,
            )
            try:
                claimed = self.repository.claim_outbox_batch(
                    relay_name, limit=1, now=now
                )
            finally:
                event.remove(
                    self.repository.engine, "before_cursor_execute",
                    capture_head_query,
                )
            self.assertEqual(len(claimed), 1)
            with self.repository._session() as session:
                claimed_row = session.get(OutboxRecord, claimed[0]["id"])
                self.assertEqual(claimed_row.tenant_id, expected_tenant)
            self.assertIn("statement", captured)
            with self.repository.engine.connect() as connection:
                with connection.begin():
                    # The claim's SET LOCAL is scoped to its own transaction;
                    # apply the same hard bound to this separate EXPLAIN session.
                    connection.exec_driver_sql(
                        "SET LOCAL statement_timeout = '10000ms'"
                    )
                    raw = connection.exec_driver_sql(
                        "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
                        + captured["statement"],
                        captured["parameters"],
                    ).scalar_one()
            document = raw if isinstance(raw, list) else json.loads(raw)
            root = document[0]["Plan"]

            def walk(node):
                yield node
                for child in node.get("Plans", []):
                    yield from walk(child)

            outbox_nodes = [
                node for node in walk(root)
                if node.get("Relation Name") == "workflow_outbox"
            ]
            self.assertTrue(outbox_nodes)
            self.assertFalse(any(
                node.get("Node Type") == "Seq Scan" for node in outbox_nodes
            ))
            index_nodes = [
                node for node in outbox_nodes
                if node.get("Index Name") == expected_index
            ]
            self.assertTrue(
                index_nodes,
                "expected bounded index {} in {}".format(
                    expected_index,
                    [node.get("Index Name") for node in outbox_nodes],
                ),
            )
            self.assertTrue(all(
                node.get("Actual Rows", 0) <= 4 for node in index_nodes
            ))
            removed = sum(
                node.get("Rows Removed by Filter", 0)
                for node in outbox_nodes
            )
            self.assertLessEqual(removed, 4)
            return (
                root.get("Shared Hit Blocks", 0)
                + root.get("Shared Read Blocks", 0)
            )

        with self.repository._session.begin() as session:
            # This is the final test in the class. Move earlier test deliveries
            # out of the due window so only the fixture tenant is eligible.
            session.query(OutboxRecord).filter(
                OutboxRecord.state == "PENDING"
            ).update(
                {"available_at": now + timedelta(hours=1)},
                synchronize_session=False,
            )
            session.query(OutboxRecord).filter(
                OutboxRecord.state == "PROCESSING"
            ).update(
                {"lease_expires_at": now + timedelta(hours=1)},
                synchronize_session=False,
            )
            for tenant_id in tenants:
                if session.get(
                        WorkflowTenantDispatchCursorRecord, tenant_id) is None:
                    session.add(WorkflowTenantDispatchCursorRecord(
                        tenant_id=tenant_id,
                        last_claimed_at=None,
                        updated_at=now,
                    ))
            insert_rows(
                session, small_tenant, jobs[small_tenant],
                workflows[small_tenant], 5001, "PENDING",
                now - timedelta(seconds=1),
            )
            insert_rows(
                session, large_tenant, jobs[large_tenant],
                workflows[large_tenant], 50001, "PENDING",
                now + timedelta(seconds=1),
            )
            session.execute(text("ANALYZE workflow_outbox"))

        small_buffers = explain_claim(
            "bounded-pending-small", "ix_workflow_outbox_tenant_head",
            small_tenant,
        )
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).filter(
                OutboxRecord.tenant_id == small_tenant
            ).update(
                {"available_at": now + timedelta(hours=1)},
                synchronize_session=False,
            )
            session.query(OutboxRecord).filter(
                OutboxRecord.tenant_id == large_tenant
            ).update(
                {"available_at": now - timedelta(seconds=1)},
                synchronize_session=False,
            )
            session.execute(text("ANALYZE workflow_outbox"))
        large_buffers = explain_claim(
            "bounded-pending-large", "ix_workflow_outbox_tenant_head",
            large_tenant,
        )
        self.assertLessEqual(small_buffers, 100)
        self.assertLessEqual(large_buffers, 100)
        self.assertLessEqual(
            large_buffers, small_buffers * 3 + 20,
            "50,001 pending rows must not cause backlog-proportional reads",
        )

        with self.repository._session.begin() as session:
            session.query(OutboxRecord).filter(
                OutboxRecord.tenant_id == large_tenant
            ).update(
                {"available_at": now + timedelta(hours=1)},
                synchronize_session=False,
            )
            insert_rows(
                session, baseline_tenant, jobs[baseline_tenant],
                workflows[baseline_tenant], 5000, "PROCESSING",
                now - timedelta(seconds=10), now + timedelta(hours=1),
            )
            insert_rows(
                session, baseline_tenant, jobs[baseline_tenant],
                workflows[baseline_tenant], 2, "PROCESSING",
                now - timedelta(seconds=10), now - timedelta(seconds=1),
            )
            session.execute(text("ANALYZE workflow_outbox"))
        baseline_expired_buffers = explain_claim(
            "bounded-expired-baseline",
            "ix_workflow_outbox_tenant_expired_lease",
            baseline_tenant,
        )

        with self.repository._session.begin() as session:
            insert_rows(
                session, large_prefix_tenant, jobs[large_prefix_tenant],
                workflows[large_prefix_tenant], 50000, "PROCESSING",
                now - timedelta(seconds=10), now + timedelta(hours=1),
            )
            insert_rows(
                session, large_prefix_tenant, jobs[large_prefix_tenant],
                workflows[large_prefix_tenant], 2, "PROCESSING",
                now - timedelta(seconds=10), now - timedelta(seconds=1),
            )
            session.execute(text("ANALYZE workflow_outbox"))
        large_expired_buffers = explain_claim(
            "bounded-expired-live-prefix",
            "ix_workflow_outbox_tenant_expired_lease",
            large_prefix_tenant,
        )
        self.assertLessEqual(baseline_expired_buffers, 100)
        self.assertLessEqual(large_expired_buffers, 100)
        self.assertLessEqual(
            large_expired_buffers, baseline_expired_buffers * 3 + 20,
            "50,000 live PROCESSING leases must not inflate expired-head reads",
        )


    def test_exhausted_lease_discovery_skips_large_below_budget_backlog(self):
        """Retirement discovery must seek past expired rows below the retry cap."""
        if self.repository.engine.dialect.name != "postgresql":
            self.skipTest("the exhausted-lease index acceptance requires PostgreSQL")
        now = utcnow()
        tenant_id = "tenant-retirement-index"
        principal = self.make_owner_principal(
            tenant=tenant_id, scopes=["video.jobs:create"]
        )
        stage_key = "retirement-index-stage"
        job_id = self.create_owned_job([stage_key], principal)
        workflow_id = self.repository.get_job_snapshot(job_id)["workflow"]["id"]
        table = OutboxRecord.__table__

        with self.repository._session.begin() as session:
            if session.get(WorkflowTenantDispatchCursorRecord, tenant_id) is None:
                session.add(WorkflowTenantDispatchCursorRecord(
                    tenant_id=tenant_id, last_claimed_at=None, updated_at=now
                ))
            for start in range(0, 50000, 1000):
                batch = []
                for index in range(start, min(start + 1000, 50000)):
                    row_id = str(uuid4())
                    batch.append({
                        "id": row_id, "job_id": job_id, "workflow_id": workflow_id,
                        "tenant_id": tenant_id, "event_type": "WORKFLOW_PLAN_DISPATCH",
                        "schema_version": 1, "plan_version": "1",
                        "plan_fingerprint": "a" * 64, "dedupe_key": "below-budget-" + row_id,
                        "payload_json": {"schema_version": 1}, "state": "PROCESSING",
                        "attempts": 1, "available_at": now - timedelta(seconds=10),
                        "created_at": now - timedelta(seconds=10), "updated_at": now,
                        "locked_by": "retirement-index-worker", "lock_token_hash": "b" * 64,
                        "lease_expires_at": now - timedelta(seconds=1),
                    })
                session.execute(table.insert(), batch)
            exhausted = []
            for index in range(1026):
                row_id = str(uuid4())
                exhausted.append({
                    "id": row_id, "job_id": job_id, "workflow_id": workflow_id,
                    "tenant_id": tenant_id, "event_type": "WORKFLOW_PLAN_DISPATCH",
                    "schema_version": 1, "plan_version": "1",
                    "plan_fingerprint": "a" * 64, "dedupe_key": "exhausted-" + row_id,
                    "payload_json": {"schema_version": 1}, "state": "PROCESSING",
                    "attempts": 20, "available_at": now - timedelta(seconds=10),
                    "created_at": now - timedelta(seconds=10), "updated_at": now,
                    "locked_by": "retirement-index-worker", "lock_token_hash": "c" * 64,
                    "lease_expires_at": now - timedelta(seconds=2),
                })
            session.execute(table.insert(), exhausted)
            session.execute(text("ANALYZE workflow_outbox"))

        statement = text(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            "SELECT tenant_id FROM workflow_outbox "
            "WHERE state = 'PROCESSING' "
            "AND lease_expires_at <= :now AND attempts >= :max_attempts "
            "ORDER BY attempts DESC, lease_expires_at, created_at, id LIMIT 1024"
        )
        with self.repository.engine.connect() as connection:
            with connection.begin():
                connection.exec_driver_sql("SET LOCAL statement_timeout = '10000ms'")
                raw = connection.execute(
                    statement, {"now": now, "max_attempts": 20}
                ).scalar_one()
        document = raw if isinstance(raw, list) else __import__("json").loads(raw)
        root = document[0]["Plan"]

        def walk(node):
            yield node
            for child in node.get("Plans", []):
                yield from walk(child)

        scans = [
            node for node in walk(root)
            if node.get("Index Name") == "ix_workflow_outbox_exhausted_lease"
        ]
        self.assertTrue(scans, "retirement discovery must use the attempts-leading index")
        self.assertLessEqual(
            sum(node.get("Actual Rows", 0) for node in scans), 1024,
            "exhausted-row discovery must stay within its physical row cap",
        )

        self.repository.claim_outbox_batch(
            "retirement-index-relay", limit=1, now=now, max_attempts=20
        )
        with self.repository._session() as session:
            dead = session.query(OutboxRecord).filter(
                OutboxRecord.tenant_id == tenant_id, OutboxRecord.state == "DEAD"
            ).count()
            still_exhausted = session.query(OutboxRecord).filter(
                OutboxRecord.tenant_id == tenant_id,
                OutboxRecord.state == "PROCESSING", OutboxRecord.attempts >= 20
            ).count()
            below_budget = session.query(OutboxRecord).filter(
                OutboxRecord.tenant_id == tenant_id,
                OutboxRecord.state == "PROCESSING", OutboxRecord.attempts < 20
            ).count()
        self.assertEqual(dead, 1024)
        self.assertEqual(still_exhausted, 2)
        self.assertGreaterEqual(below_budget, 50000)

    def test_duplicate_capacity_refusal_uses_original_admission_window(self):
        job_id = self.create_durable_capacity_job()
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        now = utcnow()
        marker = "{}:0".format(stage["version"])

        first = self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True,
            max_deferrals=1,
            expected_stage_version=stage["version"],
            retry_after_seconds=1,
            now=now,
            admission_window_marker=marker,
        )
        self.assertTrue(first)

        # The second delivery observed the same pre-deferral admission window.
        # Even after the retry deadline and at the exhausted budget, it is a
        # duplicate, not a new refusal that can terminalize the Job.
        duplicate = self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True,
            max_deferrals=1,
            expected_stage_version=stage["version"],
            retry_after_seconds=1,
            now=now + timedelta(minutes=2),
            admission_window_marker=marker,
        )
        self.assertTrue(duplicate)

        with self.repository._session() as session:
            persisted_stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage["id"],
                )
            ).scalar_one()
            wakeups = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.dedupe_key.like(
                        "workflow.capacity_retry:%"
                    ),
                )
            ).scalars().all()
        self.assertEqual(persisted_stage.capacity_deferral_count, 1)
        self.assertEqual(len(wakeups), 1)
        # Deferral is represented by durable retry metadata; the unclaimed
        # Stage remains PENDING until a worker can acquire it.
        self.assertEqual(
            persisted_stage.status, StageState.PENDING.value
        )

        # A fresh admission after the retry delay has its own marker and
        # correctly consumes the exhausted budget.
        fresh_window = self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True,
            max_deferrals=1,
            expected_stage_version=stage["version"],
            retry_after_seconds=1,
            now=now + timedelta(minutes=2),
            admission_window_marker="{}:1".format(stage["version"]),
        )
        self.assertFalse(fresh_window)
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["status"], JobState.FAILED.value)

    def test_new_stage_generation_ignores_stale_capacity_wakeup_metadata(self):
        job_id = self.create_durable_capacity_job()
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        now = utcnow()
        self.assertTrue(self.repository.record_capacity_admission_outcome(
            job_id,
            "capacity-stage",
            ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
            retryable=True,
            expected_stage_version=stage["version"],
            admission_window_marker="{}:0".format(stage["version"]),
            retry_after_seconds=300,
            now=now,
        ))
        with self.repository._session.begin() as session:
            persisted = session.get(StageRecord, stage["id"])
            persisted.version += 1
            persisted.capacity_retry_not_before = now + timedelta(minutes=5)
            persisted.capacity_retry_scan_after = now + timedelta(minutes=5)
            persisted.capacity_wakeup_dead_at = now

        self.assertEqual(
            self.repository.get_ready_node_ids(job_id, now=now),
            ["capacity-node"],
        )
        with patch(
                "video_streaming.workflows.repository.utcnow",
                return_value=now):
            self.repository.claim_node_attempt(
                job_id, "capacity-stage", lease_owner="new-generation-worker"
            )
        refreshed = self.repository.get_stage_snapshot(
            job_id, "capacity-stage"
        )
        self.assertIsNone(refreshed["capacity_retry_not_before"])
        self.assertIsNone(refreshed["capacity_retry_scan_after"])
        self.assertIsNone(refreshed["capacity_wakeup_dead_at"])
        self.assertEqual(refreshed["capacity_deferral_count"], 1)

    def test_capacity_retry_delay_starts_after_stage_and_job_locks(self):
        job_id = self.create_durable_capacity_job()
        stage = self.repository.get_stage_snapshot(job_id, "capacity-stage")
        before_lock = utcnow()
        between_locks = before_lock + timedelta(minutes=1)
        after_job_lock = before_lock + timedelta(minutes=3)
        lock_state = {"stage_locked": False, "job_locked": False}
        original_find_stage = self.repository._find_stage

        def find_stage_after_lock(*args, **kwargs):
            result = original_find_stage(*args, **kwargs)
            lock_state["stage_locked"] = True
            return result

        def after_job_row_lock(
                _conn, _cursor, statement, _parameters, _context, _many):
            normalized = statement.upper()
            if "FOR UPDATE" in normalized and "WORKFLOW_JOBS" in normalized:
                lock_state["job_locked"] = True

        def clock_after_locks():
            if lock_state["job_locked"]:
                return after_job_lock
            if lock_state["stage_locked"]:
                return between_locks
            return before_lock

        event.listen(
            self.repository.engine, "after_cursor_execute", after_job_row_lock
        )
        try:
            with patch.object(
                self.repository, "_find_stage", side_effect=find_stage_after_lock
            ), patch(
                "video_streaming.workflows.repository.utcnow",
                side_effect=clock_after_locks,
            ):
                self.repository.record_capacity_admission_outcome(
                    job_id,
                    "capacity-stage",
                    ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
                    retryable=True,
                    expected_stage_version=stage["version"],
                    admission_window_marker="{}:0".format(stage["version"]),
                    retry_after_seconds=30,
                )
        finally:
            event.remove(
                self.repository.engine, "after_cursor_execute", after_job_row_lock
            )

        persisted = self.repository.get_stage_snapshot(
            job_id, "capacity-stage"
        )
        self.assertEqual(
            persisted["capacity_retry_not_before"],
            (after_job_lock + timedelta(seconds=30)).isoformat(),
        )

    def test_reconciler_excludes_terminal_jobs_before_candidate_limit(self):
        now = utcnow()
        # The PostgreSQL acceptance database is shared across tests. Park
        # older due stages so limit=1 exercises only these two fixtures.
        with self.repository._session.begin() as session:
            session.query(StageRecord).filter(
                StageRecord.capacity_retry_not_before.is_not(None)
            ).update(
                {
                    "capacity_retry_scan_after": now + timedelta(days=1),
                },
                synchronize_session=False,
            )
        terminal_job = self.create_durable_capacity_job()
        live_job = self.create_durable_capacity_job()
        self._create_due_capacity_deferral(
            terminal_job, now - timedelta(minutes=5)
        )
        self._create_due_capacity_deferral(
            live_job, now - timedelta(minutes=3)
        )
        with self.repository._session.begin() as session:
            terminal_job_row = session.get(JobRecord, terminal_job)
            terminal_workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == terminal_job
                )
            ).scalar_one()
            terminal_job_row.state = JobState.FINISHED.value
            terminal_workflow.state = WorkflowState.FINISHED.value
            for job_id, published_at in (
                (terminal_job, now - timedelta(minutes=5)),
                (live_job, now - timedelta(minutes=3)),
            ):
                wakeup = session.execute(
                    select(OutboxRecord).where(
                        OutboxRecord.job_id == job_id,
                        OutboxRecord.dedupe_key.like(
                            "workflow.capacity_retry:%"
                        ),
                    )
                ).scalar_one()
                wakeup.state = "PUBLISHED"
                wakeup.published_at = published_at
                wakeup.updated_at = published_at

        result = self.repository.reconcile_capacity_deferred_stages(
            limit=1, publish_loss_grace_seconds=30, now=now
        )
        self.assertEqual(result["reconciled"], 1)
        with self.repository._session() as session:
            terminal_rows = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == terminal_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalars().all()
            live_rows = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == live_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalars().all()
        self.assertEqual(len(terminal_rows), 1)
        self.assertEqual(len(live_rows), 2)
        self.assertEqual(
            self.repository.get_stage_snapshot(
                live_job, "capacity-stage"
            )["capacity_wakeup_sequence"],
            1,
        )

    def test_reconciler_filters_recent_published_wakeups_before_candidate_limit(self):
        now = utcnow()
        # Isolate the shared PostgreSQL acceptance database from older due rows.
        with self.repository._session.begin() as session:
            session.query(StageRecord).filter(
                StageRecord.capacity_retry_not_before.is_not(None)
            ).update(
                {"capacity_retry_scan_after": now + timedelta(days=1)},
                synchronize_session=False,
            )
        protected_job = self.create_durable_capacity_job()
        eligible_job = self.create_durable_capacity_job()
        self._create_due_capacity_deferral(
            protected_job, now - timedelta(minutes=5)
        )
        self._create_due_capacity_deferral(
            eligible_job, now - timedelta(minutes=3)
        )
        with self.repository._session.begin() as session:
            protected_wakeup = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == protected_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
            eligible_wakeup = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == eligible_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
            protected_wakeup.state = "PUBLISHED"
            protected_wakeup.published_at = now - timedelta(seconds=5)
            eligible_wakeup.state = "PUBLISHED"
            eligible_wakeup.published_at = now - timedelta(minutes=10)
            for job_id in (protected_job, eligible_job):
                workflow_id = session.execute(
                    select(WorkflowRecord.id).where(
                        WorkflowRecord.job_id == job_id
                    )
                ).scalar_one()
                session.query(StageDependencyRecord).filter(
                    StageDependencyRecord.workflow_id == workflow_id
                ).delete(synchronize_session=False)
                stage_row = session.query(StageRecord).filter_by(
                    workflow_id=workflow_id, stage_key="capacity-stage"
                ).one()
                self.assertTrue(
                    self.repository._stage_input_contract_satisfied(
                        session, job_id, stage_row
                    )
                )

        result = self.repository.reconcile_capacity_deferred_stages(
            limit=1, publish_loss_grace_seconds=30, now=now
        )
        self.assertEqual(result["reconciled"], 1)
        protected_stage = self.repository.get_stage_snapshot(
            protected_job, "capacity-stage"
        )
        eligible_stage = self.repository.get_stage_snapshot(
            eligible_job, "capacity-stage"
        )
        self.assertEqual(protected_stage["capacity_wakeup_sequence"], 0)
        self.assertIsNone(protected_stage["capacity_retry_scan_after"])
        self.assertEqual(eligible_stage["capacity_wakeup_sequence"], 1)
        with self.repository._session() as session:
            protected_rows = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == protected_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalars().all()
            eligible_rows = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == eligible_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalars().all()
        self.assertEqual(len(protected_rows), 1)
        self.assertEqual(len(eligible_rows), 2)

    def test_reconciler_scan_cooldown_advances_past_blocked_rows(self):
        now = utcnow()
        # The PostgreSQL CI database is shared by this test class. Park
        # previously-created due capacity rows so limit=1 exercises only the
        # two candidates created by this fairness test.
        with self.repository._session.begin() as session:
            session.query(StageRecord).filter(
                StageRecord.capacity_retry_not_before.is_not(None)
            ).update(
                {
                    "capacity_retry_scan_after": (
                        now + timedelta(days=1)
                    )
                },
                synchronize_session=False,
            )
        blocked_job = self.create_durable_capacity_job()
        eligible_job = self.create_durable_capacity_job()
        self._create_due_capacity_deferral(
            blocked_job, now - timedelta(minutes=5)
        )
        self._create_due_capacity_deferral(
            eligible_job, now - timedelta(minutes=3)
        )
        with self.repository._session.begin() as session:
            blocked_wakeup = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == blocked_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
            eligible_wakeup = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == eligible_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
            blocked_wakeup.state = "PENDING"
            eligible_wakeup.state = "PUBLISHED"
            eligible_wakeup.published_at = now - timedelta(minutes=10)
            eligible_wakeup.updated_at = now - timedelta(minutes=10)

        # This test isolates wake-up scan fairness, not incremental-ingestion
        # readiness. Make both Stage input gates explicitly satisfied.
        blocked_snapshot = self.repository.get_stage_snapshot(
            blocked_job, "capacity-stage"
        )
        eligible_snapshot = self.repository.get_stage_snapshot(
            eligible_job, "capacity-stage"
        )
        with self.repository._session.begin() as session:
            eligible_stage_row = session.get(
                StageRecord, eligible_snapshot["id"]
            )
            # Remove dependency rows only from the candidate intended to be
            # eligible; this test is about scan fairness, not DAG readiness.
            eligible_workflow_id = session.execute(
                select(WorkflowRecord.id).where(
                    WorkflowRecord.job_id == eligible_job
                )
            ).scalar_one()
            session.query(StageDependencyRecord).filter(
                StageDependencyRecord.workflow_id == eligible_workflow_id
            ).delete(synchronize_session=False)
            self.assertTrue(
                self.repository._stage_input_contract_satisfied(
                    session, eligible_job, eligible_stage_row
                )
            )
            self.assertEqual(
                session.execute(
                    select(StageDependencyRecord.stage_id).where(
                        StageDependencyRecord.workflow_id == eligible_workflow_id
                    )
                ).scalars().all(),
                [],
            )
            self.assertIsNone(
                session.execute(
                    select(AttemptRecord.id).where(
                        AttemptRecord.stage_id == eligible_snapshot["id"],
                        AttemptRecord.state == AttemptState.RUNNING.value,
                    )
                ).scalar_one_or_none()
            )

        first = self.repository.reconcile_capacity_deferred_stages(
            limit=1, publish_loss_grace_seconds=30, now=now
        )
        self.assertEqual(first["reconciled"], 0)
        blocked_stage = self.repository.get_stage_snapshot(
            blocked_job, "capacity-stage"
        )
        self.assertEqual(
            blocked_stage["capacity_retry_scan_after"],
            (now + timedelta(seconds=30)).isoformat(),
        )

        with self.repository._session() as session:
            persisted_eligible_wakeup = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == eligible_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
        self.assertEqual(persisted_eligible_wakeup.state, "PUBLISHED")
        self.assertEqual(
            persisted_eligible_wakeup.published_at,
            now - timedelta(minutes=10),
        )
        second = self.repository.reconcile_capacity_deferred_stages(
            limit=1, publish_loss_grace_seconds=30, now=now
        )
        eligible_stage = self.repository.get_stage_snapshot(
            eligible_job, "capacity-stage"
        )
        with self.repository._session() as session:
            eligible_wakeups = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == eligible_job,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                ).order_by(OutboxRecord.id)
            ).scalars().all()
        self.assertEqual(second["candidates"], 1, msg="eligible candidate should remain after the blocked row is cooled down: {}".format(second))
        self.assertEqual(
            second["reconciled"],
            1,
            msg="eligible wake-up was not recreated: result={}, blocked_stage_id={}, eligible_stage={}, wakeups={}".format(
                second,
                blocked_stage["id"],
                eligible_stage,
                [(row.state, row.dedupe_key, row.published_at) for row in eligible_wakeups],
            ),
        )
        self.assertEqual(eligible_stage["capacity_wakeup_sequence"], 1)
        self.assertIsNone(eligible_stage["capacity_retry_scan_after"])

    def test_dead_capacity_wakeup_requires_audited_manual_replay(self):
        now = utcnow()
        # Park unrelated due stages in the shared PostgreSQL acceptance DB;
        # this test is about the DEAD wake-up created below only.
        with self.repository._session.begin() as session:
            session.query(StageRecord).filter(
                StageRecord.capacity_retry_not_before.is_not(None)
            ).update(
                {"capacity_retry_scan_after": now + timedelta(days=1)},
                synchronize_session=False,
            )
        job_id = self.create_durable_capacity_job()
        stage = self._create_due_capacity_deferral(
            job_id, now - timedelta(minutes=3)
        )
        with self.repository._session.begin() as session:
            wakeup = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
            wakeup_id = wakeup.id
            session.query(OutboxRecord).filter(
                OutboxRecord.job_id == job_id,
                OutboxRecord.id != wakeup_id,
            ).update(
                {"state": "PUBLISHED", "published_at": now},
                synchronize_session=False,
            )

        claimed = self.repository.claim_outbox_batch(
            owner="dead-wakeup-relay", limit=1, now=now
        )
        self.assertEqual([row["id"] for row in claimed], [wakeup_id])
        self.assertEqual(
            self.repository.retry_outbox(
                wakeup_id,
                claimed[0]["lease_token"],
                "retry_budget_exhausted",
                delay_seconds=0,
                max_attempts=1,
                now=now,
                return_status=True,
            ),
            "DEAD",
        )
        immediately_dead = self.repository.get_stage_snapshot(
            job_id, "capacity-stage"
        )
        self.assertIsNotNone(immediately_dead["capacity_wakeup_dead_at"])

        first = self.repository.reconcile_capacity_deferred_stages(
            limit=10, now=now
        )
        second = self.repository.reconcile_capacity_deferred_stages(
            limit=10, now=now
        )
        self.assertEqual(first["reconciled"], 0)
        self.assertEqual(second["candidates"], 0)
        persisted = self.repository.get_stage_snapshot(
            job_id, "capacity-stage"
        )
        self.assertIsNotNone(persisted["capacity_wakeup_dead_at"])
        self.assertEqual(
            self.repository.get_ready_node_ids(job_id, now=now), []
        )
        with self.assertRaisesRegex(
                InvalidStateTransition, "wake-up is dead"):
            self.repository.claim_node_attempt(
                job_id, "capacity-stage", lease_owner="dead-wakeup-worker"
            )

        with self.repository._session() as session:
            wakeup_id = session.execute(
                select(OutboxRecord.id).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
        self.assertTrue(self.repository.replay_dead_outbox(
            wakeup_id,
            operator_id="operator-capacity-admin",
            reason="reviewed and approved capacity wake-up replay",
            now=now + timedelta(seconds=1),
        ))
        replayed = self.repository.get_stage_snapshot(
            job_id, "capacity-stage"
        )
        self.assertIsNone(replayed["capacity_wakeup_dead_at"])
        self.assertIsNone(replayed["capacity_retry_scan_after"])
        self.assertEqual(
            self.repository.get_ready_node_ids(
                job_id, now=now + timedelta(seconds=2)
            ),
            ["capacity-node"],
        )

    def test_capacity_reconciler_locks_processing_outbox_before_stage(self):
        if not os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"):
            self.skipTest("row-lock ordering acceptance requires PostgreSQL")
        now = utcnow()
        # Isolate this fixture from older due wake-ups in the shared database.
        with self.repository._session.begin() as session:
            session.query(StageRecord).filter(
                StageRecord.capacity_retry_not_before.is_not(None)
            ).update(
                {
                    "capacity_retry_scan_after": now + timedelta(days=1),
                },
                synchronize_session=False,
            )
        job_id = self.create_durable_capacity_job()
        self._create_due_capacity_deferral(
            job_id, now - timedelta(minutes=3)
        )
        stage_id = self.repository.get_stage_snapshot(
            job_id, "capacity-stage"
        )["id"]
        with self.repository._session.begin() as session:
            wakeup = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.dedupe_key.like("workflow.capacity_retry:%"),
                )
            ).scalar_one()
            wakeup.state = "PROCESSING"
            wakeup.locked_by = "relay-worker"
            wakeup.lock_token_hash = "b" * 64
            wakeup.lease_expires_at = now + timedelta(minutes=1)

        lock_statements = []

        def capture_locks(_conn, _cursor, statement, parameters, _context, _many):
            normalized = statement.upper()
            if "FOR UPDATE" in normalized:
                lock_statements.append((normalized, parameters))

        event.listen(
            self.repository.engine, "before_cursor_execute", capture_locks
        )
        try:
            self.repository.reconcile_capacity_deferred_stages(
                limit=1, now=now
            )
        finally:
            event.remove(
                self.repository.engine, "before_cursor_execute", capture_locks
            )

        tables = []
        for statement, _parameters in lock_statements:
            for table in (
                "WORKFLOW_OUTBOX",
                "WORKFLOW_STAGES",
                "WORKFLOW_JOBS",
                "WORKFLOW_WORKFLOWS",
            ):
                if table in statement:
                    tables.append(table)
                    break
        stage_lock_index = tables.index("WORKFLOW_STAGES")
        self.assertTrue(
            all(table == "WORKFLOW_OUTBOX" for table in tables[:stage_lock_index])
        )
        self.assertEqual(
            tables[stage_lock_index:stage_lock_index + 3],
            [
                "WORKFLOW_STAGES",
                "WORKFLOW_JOBS",
                "WORKFLOW_WORKFLOWS",
            ],
        )
        self.assertIn("PROCESSING", repr(lock_statements[0][1]))
        self.assertIn(stage_id, repr(lock_statements[stage_lock_index][1]))
        job_lock_index = tables.index("WORKFLOW_JOBS")
        self.assertIn(job_id, repr(lock_statements[job_lock_index][1]))


    def test_supervisor_termination_receipt_is_bound_to_attempt_lease(self):
        now = utcnow()
        live_expiry = now + timedelta(seconds=30)
        job_id, attempt_id, lease_token, _tenant, _pool = (
            self.create_reserved_attempt("receipt-worker", live_expiry)
        )
        stage = self.repository.get_stage_snapshot(job_id, "active")
        snapshot = self.repository.get_job_snapshot(job_id)
        private_key = Ed25519PrivateKey.generate()
        private_bytes = private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        public_bytes = private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        payload = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "job_id": job_id,
            "workflow_id": snapshot["workflow"]["id"],
            "stage_id": stage["id"],
            "lease_identity_sha256": hashlib.sha256(
                lease_token.encode("utf-8")
            ).hexdigest(),
            "worker_id": "receipt-worker",
            "scope_id": "attempt-" + attempt_id,
            "scope_device": 1,
            "scope_inode": 2,
            "boot_id": str(uuid4()),
            "monotonic_ns": 123456789,
            "observed_at": now.isoformat(),
            "outcome": "CGROUP_KILL",
            "process_exit_codes": [-9],
        }
        envelope = sign_termination_receipt(
            payload, "test-supervisor-key", private_bytes
        )
        sealed = []
        self.assertFalse(
            self.repository.fence_supervisor_scope_for_termination(
                attempt_id,
                "receipt-worker",
                payload["lease_identity_sha256"],
                lambda: sealed.append("unexpected"),
            )
        )
        self.assertEqual(sealed, [])
        expired_at = now - timedelta(seconds=1)
        with self.repository._session.begin() as session:
            attempt_row = session.get(AttemptRecord, attempt_id)
            reservation_row = session.query(
                CapacityReservationRecord
            ).filter_by(attempt_id=attempt_id).one()
            attempt_row.lease_expires_at = expired_at
            reservation_row.lease_expires_at = expired_at
        fenced_lease_hash = self.repository.fence_supervisor_scope_for_termination(
            attempt_id,
            "receipt-worker",
            payload["lease_identity_sha256"],
            lambda: sealed.append("sealed"),
        )
        self.assertEqual(fenced_lease_hash, payload["lease_identity_sha256"])
        self.assertEqual(sealed, ["sealed"])
        lock_tables = []
        tracked_tables = (
            StageRecord,
            AttemptRecord,
            JobRecord,
            CapacityReservationRecord,
            AttemptTerminationReceiptRecord,
        )

        def capture_locks(_conn, _cursor, statement, _parameters, _context, _many):
            normalized = statement.upper()
            if "FOR UPDATE" not in normalized:
                return
            for model in tracked_tables:
                if model.__tablename__.upper() in normalized:
                    lock_tables.append(model.__tablename__)
                    break

        event.listen(
            self.repository.engine, "before_cursor_execute", capture_locks
        )
        try:
            result = self.repository.record_supervisor_termination_receipt(
                envelope, {"test-supervisor-key": public_bytes}
            )
        finally:
            event.remove(
                self.repository.engine, "before_cursor_execute", capture_locks
            )
        expected_lock_order = [
            StageRecord.__tablename__,
            AttemptRecord.__tablename__,
            JobRecord.__tablename__,
            CapacityReservationRecord.__tablename__,
            AttemptTerminationReceiptRecord.__tablename__,
        ]
        lock_positions = [lock_tables.index(table) for table in expected_lock_order]
        self.assertEqual(lock_positions, sorted(lock_positions))
        self.assertFalse(result["replayed"])
        self.assertEqual(result["attempt_id"], attempt_id)
        replay = self.repository.record_supervisor_termination_receipt(
            envelope, {"test-supervisor-key": public_bytes}
        )
        self.assertTrue(replay["replayed"])
        lock_tables.clear()
        event.listen(
            self.repository.engine, "before_cursor_execute", capture_locks
        )
        try:
            stored = self.repository.reconcile_recorded_supervisor_termination_receipt(
                attempt_id
            )
        finally:
            event.remove(
                self.repository.engine, "before_cursor_execute", capture_locks
            )
        self.assertTrue(stored["found"])
        lock_positions = [lock_tables.index(table) for table in expected_lock_order]
        self.assertEqual(lock_positions, sorted(lock_positions))
        with self.repository._session() as session:
            receipt = session.query(AttemptTerminationReceiptRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(receipt.receipt_sha256, result["receipt_sha256"])
            self.assertEqual(receipt.lease_identity_sha256, payload["lease_identity_sha256"])


    def test_supervisor_failed_scan_does_not_starve_new_candidates(self):
        import base64
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from video_streaming.execution.supervisor import (
            reconcile_orphaned_attempt_cgroups,
        )

        worker_id = "supervisor-scan-fairness-" + str(uuid4())
        now = utcnow()
        first_expiry = now - timedelta(minutes=5)
        second_expiry = now - timedelta(minutes=4)
        _first_job, first_attempt, _first_token, _tenant1, _pool1 = (
            self.create_reserved_attempt(worker_id, first_expiry)
        )
        _second_job, second_attempt, _second_token, _tenant2, _pool2 = (
            self.create_reserved_attempt(worker_id, second_expiry)
        )

        private_key = Ed25519PrivateKey.generate()
        private_bytes = private_key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        public_bytes = private_key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        private_b64 = base64.b64encode(private_bytes).decode("ascii")
        public_json = json.dumps({
            "test-supervisor-key": base64.b64encode(public_bytes).decode("ascii")
        })

        with tempfile.TemporaryDirectory() as root:
            for attempt_id, populated in (
                (first_attempt, 1),
                (second_attempt, 0),
            ):
                scope = Path(root) / ("attempt-" + attempt_id)
                scope.mkdir()
                (scope / "pids.max").write_text("64", encoding="ascii")
                (scope / "cgroup.events").write_text(
                    "populated {}\n".format(populated), encoding="ascii"
                )
            first_result = reconcile_orphaned_attempt_cgroups(
                self.repository,
                root,
                "test-supervisor-key",
                private_b64,
                public_json,
                worker_id=worker_id,
                limit=1,
            )
            self.assertEqual(first_result["scanned"], 1)
            self.assertEqual(first_result["failed"], 1)
            self.assertEqual(
                (Path(root) / ("attempt-" + first_attempt) / "pids.max").read_text(
                    encoding="ascii"
                ),
                "0",
            )

            real_rmdir = os.rmdir

            def remove_regular_test_files_then_directory(path):
                for name in os.listdir(path):
                    os.unlink(os.path.join(path, name))
                real_rmdir(path)

            with patch(
                "video_streaming.execution.supervisor.os.rmdir",
                side_effect=remove_regular_test_files_then_directory,
            ):
                second_result = reconcile_orphaned_attempt_cgroups(
                    self.repository,
                    root,
                    "test-supervisor-key",
                    private_b64,
                    public_json,
                    worker_id=worker_id,
                    limit=1,
                )
            self.assertEqual(second_result["scanned"], 1)
            self.assertEqual(second_result["receipts"], 1)
            self.assertEqual(second_result["failed"], 0)
            self.assertFalse(
                (Path(root) / ("attempt-" + second_attempt)).exists()
            )

        with self.repository._session() as session:
            first_reservation = session.query(
                CapacityReservationRecord
            ).filter_by(attempt_id=first_attempt).one()
            second_reservation = session.query(
                CapacityReservationRecord
            ).filter_by(attempt_id=second_attempt).one()
            self.assertEqual(first_reservation.state, "RECONCILE_REQUIRED")
            self.assertIsNotNone(first_reservation.supervisor_scan_attempted_at)
            self.assertEqual(second_reservation.state, "EXPIRED")
            receipt = session.query(
                AttemptTerminationReceiptRecord
            ).filter_by(attempt_id=second_attempt).one()
            self.assertEqual(receipt.outcome, "SUPERVISOR_RESTART")



    def test_expired_attempt_without_capacity_reservation_keeps_legacy_recovery(self):
        now = utcnow()
        with self.repository._session.begin() as session:
            session.query(AttemptRecord).filter(
                AttemptRecord.state == AttemptState.RUNNING.value,
                AttemptRecord.lease_token_hash.is_not(None),
                AttemptRecord.lease_expires_at <= now,
            ).update(
                {
                    "lease_expires_at": now + timedelta(days=1),
                },
                synchronize_session=False,
            )
        blocked_expiry = now - timedelta(minutes=5)
        unreserved_expiry = now - timedelta(minutes=4)
        (
            _blocked_job, blocked_attempt, _blocked_token,
            _blocked_tenant, _blocked_pool,
        ) = self.create_reserved_attempt(
            "blocked-worker",
            blocked_expiry,
            state="RECONCILE_REQUIRED",
            decision_json={
                "reconciliation_reason": "WORKER_TERMINATION_UNVERIFIED"
            },
        )

        tenant = "unreserved-recovery-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant, scopes=["video.jobs:create"]
        )
        with self.repository._session.begin() as session:
            enabled_pool_ids = session.query(CapacityPoolRecord.pool_id).filter(
                CapacityPoolRecord.pool_kind == "CPU",
                CapacityPoolRecord.enabled.is_(True),
            ).all()
            if enabled_pool_ids:
                session.query(CapacityPoolRecord).filter(
                    CapacityPoolRecord.pool_id.in_([row[0] for row in enabled_pool_ids])
                ).update(
                    {CapacityPoolRecord.enabled: False},
                    synchronize_session=False,
                )
        try:
            unreserved_job = self.create_owned_job(["active"], owner)
            unreserved_attempt, _number, _lease_token, _lease_expiry = (
                self.repository.claim_attempt(
                    unreserved_job,
                    "active",
                    lease_owner="legacy-worker",
                    lease_ttl_seconds=30,
                )
            )
            with self.repository._session.begin() as session:
                unreserved_row = session.get(AttemptRecord, unreserved_attempt)
                unreserved_row.lease_expires_at = unreserved_expiry
        finally:
            if enabled_pool_ids:
                with self.repository._session.begin() as session:
                    session.query(CapacityPoolRecord).filter(
                        CapacityPoolRecord.pool_id.in_([row[0] for row in enabled_pool_ids])
                    ).update(
                        {CapacityPoolRecord.enabled: True},
                        synchronize_session=False,
                    )

        # The older blocked Attempt would fill limit=1 if evidence eligibility
        # were applied only after candidate selection.
        recovered = self.repository.recover_expired_attempts(limit=1)
        self.assertEqual(recovered, 1)
        with self.repository._session() as session:
            blocked_row = session.get(AttemptRecord, blocked_attempt)
            blocked_reservation = session.query(
                CapacityReservationRecord
            ).filter_by(attempt_id=blocked_attempt).one()
            unreserved_row = session.get(AttemptRecord, unreserved_attempt)
            unreserved_stage = session.execute(
                select(StageRecord).join(
                    WorkflowRecord,
                    WorkflowRecord.id == StageRecord.workflow_id,
                ).where(
                    WorkflowRecord.job_id == unreserved_job,
                    StageRecord.stage_key == "active",
                )
            ).scalar_one()
            self.assertEqual(blocked_row.state, AttemptState.RUNNING.value)
            self.assertEqual(
                blocked_reservation.state, "RECONCILE_REQUIRED"
            )
            self.assertEqual(
                unreserved_row.state, AttemptState.RETRYABLE.value
            )
            self.assertIsNone(unreserved_row.lease_token_hash)
            self.assertEqual(
                unreserved_stage.status, StageState.RETRY_WAIT.value
            )
            self.assertIsNone(
                session.query(CapacityReservationRecord).filter_by(
                    attempt_id=unreserved_attempt
                ).one_or_none()
            )


    def test_evidence_blocked_reservations_do_not_consume_recovery_limit(self):
        now = utcnow()
        blocked = self.create_reserved_attempt(
            "evidence-blocked-worker", now - timedelta(minutes=6),
            termination_evidence_required=True,
        )
        eligible = self.create_reserved_attempt(
            "legacy-recovery-worker", now - timedelta(minutes=5),
            termination_evidence_required=False,
        )

        recovered = self.repository.recover_expired_attempts(
            now=now, limit=1, require_termination_evidence=True
        )
        self.assertEqual(recovered, 1)
        with self.repository._session() as session:
            blocked_attempt = session.get(AttemptRecord, blocked[1])
            blocked_reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=blocked[1]
            ).one()
            eligible_attempt = session.get(AttemptRecord, eligible[1])
            eligible_reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=eligible[1]
            ).one()
            self.assertEqual(blocked_attempt.state, AttemptState.RUNNING.value)
            self.assertEqual(blocked_reservation.state, "RECONCILE_REQUIRED")
            self.assertEqual(eligible_attempt.state, AttemptState.RETRYABLE.value)
            self.assertEqual(eligible_reservation.state, "RECONCILE_REQUIRED")

    def test_expired_cancellations_receive_reserved_recovery_batch_slots(self):
        now = utcnow()
        cancellation = self.create_reserved_attempt(
            "cancel-priority-worker", now - timedelta(minutes=5),
            termination_evidence_required=False,
        )
        active = [
            self.create_reserved_attempt(
                "active-priority-worker-{}".format(index),
                now - timedelta(minutes=5),
                termination_evidence_required=False,
            )
            for index in range(10)
        ]
        with self.repository._session.begin() as session:
            cancellation_job = session.get(JobRecord, cancellation[0])
            cancellation_job.state = JobState.CANCEL_REQUESTED.value

        recovered = self.repository.recover_expired_attempts(
            now=now, limit=10
        )
        self.assertEqual(recovered, 10)
        with self.repository._session() as session:
            cancellation_attempt = session.get(AttemptRecord, cancellation[1])
            self.assertEqual(
                cancellation_attempt.state, AttemptState.CANCELLED.value
            )
            active_states = [
                session.get(AttemptRecord, item[1]).state for item in active
            ]
            self.assertEqual(
                active_states.count(AttemptState.RETRYABLE.value), 9
            )
            self.assertEqual(
                active_states.count(AttemptState.RUNNING.value), 1
            )

    def test_terminal_jobs_receive_a_reserved_recovery_batch_slot(self):
        now = utcnow()
        terminal = self.create_reserved_attempt(
            "terminal-recovery-worker", now - timedelta(minutes=6),
            termination_evidence_required=False,
        )
        eligible = self.create_reserved_attempt(
            "active-recovery-worker", now - timedelta(minutes=5),
            termination_evidence_required=False,
        )
        with self.repository._session.begin() as session:
            terminal_job = session.get(JobRecord, terminal[0])
            terminal_job.state = JobState.FAILED.value

        recovered = self.repository.recover_expired_attempts(
            now=now, limit=1
        )
        self.assertEqual(recovered, 1)
        with self.repository._session() as session:
            terminal_attempt = session.get(AttemptRecord, terminal[1])
            eligible_attempt = session.get(AttemptRecord, eligible[1])
            self.assertEqual(terminal_attempt.state, AttemptState.CANCELLED.value)
            self.assertEqual(eligible_attempt.state, AttemptState.RUNNING.value)

    def test_older_active_attempt_is_not_starved_by_new_terminal_work(self):
        now = utcnow()
        active = self.create_reserved_attempt(
            "active-older-worker", now - timedelta(minutes=8),
            termination_evidence_required=False,
        )
        terminal = self.create_reserved_attempt(
            "terminal-newer-worker", now - timedelta(minutes=5),
            termination_evidence_required=False,
        )
        with self.repository._session.begin() as session:
            terminal_job = session.get(JobRecord, terminal[0])
            terminal_job.state = JobState.FAILED.value

        recovered = self.repository.recover_expired_attempts(
            now=now, limit=1
        )
        self.assertEqual(recovered, 1)
        with self.repository._session() as session:
            active_attempt = session.get(AttemptRecord, active[1])
            terminal_attempt = session.get(AttemptRecord, terminal[1])
            self.assertEqual(active_attempt.state, AttemptState.RETRYABLE.value)
            self.assertEqual(terminal_attempt.state, AttemptState.RUNNING.value)

    def test_missing_scope_recovery_does_not_starve_eligible_attempts(self):
        now = utcnow()
        with self.repository._session.begin() as session:
            session.query(AttemptRecord).filter(
                AttemptRecord.state == AttemptState.RUNNING.value,
                AttemptRecord.lease_token_hash.is_not(None),
                AttemptRecord.lease_expires_at <= now,
            ).update(
                {AttemptRecord.lease_expires_at: now + timedelta(days=1)},
                synchronize_session=False,
            )
        terminal_expiry = now - timedelta(minutes=6)
        blocked_expiry = now - timedelta(minutes=5)
        unreserved_expiry = now - timedelta(minutes=4)

        terminal_job, terminal_attempt, terminal_token, _tenant, _pool = (
            self.create_reserved_attempt(
                "missing-terminal-worker",
                terminal_expiry,
                termination_evidence_required=True,
            )
        )
        blocked_job, blocked_attempt, blocked_token, _tenant, _pool = (
            self.create_reserved_attempt(
                "missing-blocked-worker",
                blocked_expiry,
                termination_evidence_required=True,
            )
        )
        owner = self.make_owner_principal(
            tenant="missing-unreserved-" + str(uuid4()),
            scopes=["video.jobs:create"],
        )
        unreserved_job = self.create_owned_job(["active"], owner)
        unreserved_attempt, _number, unreserved_token, _lease_expiry = (
            self.repository.claim_attempt(
                unreserved_job,
                "active",
                lease_owner="missing-unreserved-worker",
                lease_ttl_seconds=30,
            )
        )

        scope_cases = [
            (
                terminal_job, terminal_attempt, terminal_token,
                "missing-terminal-worker", terminal_expiry,
            ),
            (
                blocked_job, blocked_attempt, blocked_token,
                "missing-blocked-worker", blocked_expiry,
            ),
            (
                unreserved_job, unreserved_attempt, unreserved_token,
                "missing-unreserved-worker", unreserved_expiry,
            ),
        ]
        scope_metadata = []
        for job_id, attempt_id, lease_token, worker_id, expiry in scope_cases:
            snapshot = self.repository.get_job_snapshot(job_id)
            stage = self.repository.get_stage_snapshot(job_id, "active")
            scope_metadata.append((
                job_id, attempt_id, lease_token, worker_id, expiry,
                snapshot["workflow"]["id"], stage["id"],
            ))
        with self.repository._session.begin() as session:
            session.get(JobRecord, terminal_job).state = JobState.FAILED.value
            for (
                job_id, attempt_id, lease_token, worker_id, expiry,
                workflow_id, stage_id,
            ) in scope_metadata:
                attempt = session.get(AttemptRecord, attempt_id)
                attempt.lease_expires_at = expiry
                attempt.heartbeat_at = expiry
                session.add(AttemptScopeOwnershipRecord(
                    id=str(uuid4()),
                    attempt_id=attempt_id,
                    stage_id=stage_id,
                    workflow_id=workflow_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    lease_identity_sha256=hashlib.sha256(
                        lease_token.encode("utf-8")
                    ).hexdigest(),
                    scope_id="attempt-" + attempt_id,
                    scope_device=1,
                    scope_inode=2,
                    boot_id="boot-" + attempt_id[:8],
                    state="REGISTERED",
                    registered_at=now,
                    updated_at=now,
                ))

        for _job_id, attempt_id, _token, _worker, expiry in scope_cases:
            self.assertTrue(
                self.repository.mark_supervisor_scope_missing(
                    attempt_id, now=expiry
                )
            )

        # The older terminal MISSING scope must advance and retain its
        # reservation quarantine; the older active MISSING scope without
        # operator evidence must not consume the only recovery slot.
        self.assertEqual(
            self.repository.recover_expired_attempts(now=now, limit=1), 1
        )
        with self.repository._session() as session:
            terminal_row = session.get(AttemptRecord, terminal_attempt)
            blocked_row = session.get(AttemptRecord, blocked_attempt)
            unreserved_row = session.get(AttemptRecord, unreserved_attempt)
            terminal_reservation = session.query(
                CapacityReservationRecord
            ).filter_by(attempt_id=terminal_attempt).one()
            blocked_reservation = session.query(
                CapacityReservationRecord
            ).filter_by(attempt_id=blocked_attempt).one()
            self.assertEqual(terminal_row.state, AttemptState.CANCELLED.value)
            self.assertEqual(terminal_reservation.state, "RECONCILE_REQUIRED")
            self.assertEqual(blocked_row.state, AttemptState.RUNNING.value)
            self.assertEqual(blocked_reservation.state, "RECONCILE_REQUIRED")
            self.assertEqual(unreserved_row.state, AttemptState.RUNNING.value)

        self.assertEqual(
            self.repository.recover_expired_attempts(now=now, limit=1), 1
        )
        with self.repository._session() as session:
            terminal_row = session.get(AttemptRecord, terminal_attempt)
            blocked_row = session.get(AttemptRecord, blocked_attempt)
            unreserved_row = session.get(AttemptRecord, unreserved_attempt)
            self.assertEqual(terminal_row.state, AttemptState.CANCELLED.value)
            self.assertEqual(blocked_row.state, AttemptState.RUNNING.value)
            self.assertEqual(unreserved_row.state, AttemptState.RETRYABLE.value)
            self.assertIsNone(unreserved_row.lease_token_hash)
            self.assertIsNone(
                session.query(CapacityReservationRecord).filter_by(
                    attempt_id=unreserved_attempt
                ).one_or_none()
            )

    def test_operator_attestation_recovers_registered_missing_scope(self):
        now = utcnow()
        with self.repository._session.begin() as session:
            session.query(AttemptRecord).filter(
                AttemptRecord.state == AttemptState.RUNNING.value,
                AttemptRecord.lease_token_hash.is_not(None),
                AttemptRecord.lease_expires_at <= now,
            ).update(
                {AttemptRecord.lease_expires_at: now + timedelta(days=1)},
                synchronize_session=False,
            )
        expired_at = now - timedelta(minutes=5)
        job_id, attempt_id, lease_token, tenant, _pool = (
            self.create_reserved_attempt(
                "operator-missing-scope-worker",
                expired_at,
                termination_evidence_required=True,
            )
        )
        snapshot = self.repository.get_job_snapshot(job_id)
        stage = self.repository.get_stage_snapshot(job_id, "active")
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.heartbeat_at = expired_at
            session.add(AttemptScopeOwnershipRecord(
                id=str(uuid4()),
                attempt_id=attempt_id,
                stage_id=stage["id"],
                workflow_id=snapshot["workflow"]["id"],
                job_id=job_id,
                worker_id="operator-missing-scope-worker",
                lease_identity_sha256=hashlib.sha256(
                    lease_token.encode("utf-8")
                ).hexdigest(),
                scope_id="attempt-" + attempt_id,
                scope_device=1,
                scope_inode=2,
                boot_id="boot-" + attempt_id[:8],
                state="REGISTERED",
                registered_at=now,
                updated_at=now,
            ))

        self.assertTrue(
            self.repository.mark_supervisor_scope_missing(
                attempt_id, now=expired_at
            )
        )
        operator = self.make_owner_principal(
            tenant=tenant,
            subject="missing-scope-operator",
            scopes=["video.capacity.admin"],
        )
        reconciled = self.repository.reconcile_capacity_reservation(
            attempt_id,
            operator,
            "operator verified cgroup empty for attempt " + attempt_id,
            "operator verified local cgroup absence after host restart",
        )
        self.assertEqual(reconciled["state"], "EXPIRED")

        recovered = self.repository.recover_expired_attempts(
            now=utcnow() + timedelta(seconds=1), limit=100
        )
        self.assertGreaterEqual(recovered, 1)
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(CapacityReservationRecord).filter_by(
                attempt_id=attempt_id
            ).one()
            self.assertEqual(attempt.state, AttemptState.RETRYABLE.value)
            self.assertIsNone(attempt.lease_token_hash)
            self.assertEqual(reservation.state, "EXPIRED")
            self.assertIsNotNone(reservation.released_at)
            self.assertEqual(
                reservation.decision_json["reconciled_by_issuer"],
                operator.issuer,
            )
            self.assertEqual(
                reservation.decision_json["reconciled_by_subject"],
                operator.subject,
            )

    def test_cgroup_disabled_keeps_legacy_reserved_attempt_recovery(self):
        now = utcnow()
        with self.repository._session.begin() as session:
            session.query(AttemptRecord).filter(
                AttemptRecord.state == AttemptState.RUNNING.value,
                AttemptRecord.lease_token_hash.is_not(None),
                AttemptRecord.lease_expires_at <= now,
            ).update(
                {
                    "lease_expires_at": now + timedelta(days=1),
                },
                synchronize_session=False,
            )
        expired_at = now - timedelta(seconds=1)
        _job_id, attempt_id, _lease_token, _tenant, _pool = (
            self.create_reserved_attempt(
                "legacy-cgroup-disabled-worker", expired_at,
                termination_evidence_required=False,
            )
        )

        recovered = self.repository.recover_expired_attempts(
            limit=1,
            require_termination_evidence=False,
        )
        self.assertEqual(recovered, 1)
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            reservation = session.query(
                CapacityReservationRecord
            ).filter_by(attempt_id=attempt_id).one()
            self.assertEqual(attempt.state, AttemptState.RETRYABLE.value)
            self.assertIsNone(attempt.lease_token_hash)
            self.assertEqual(reservation.state, "RECONCILE_REQUIRED")
            self.assertIsNone(reservation.released_at)


    def test_legacy_task_execution_creation_is_idempotent_and_source_fenced(self):
        job_id = self.create_job()
        source_hash = "a" * 64
        first = self.repository.create_legacy_task_execution(
            job_id, "input:0", "DOWNLOAD_INPUT", source_hash
        )
        second = self.repository.create_legacy_task_execution(
            job_id, "input:0", "DOWNLOAD_INPUT", source_hash
        )
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["state"], "PENDING")
        self.assertEqual(second["attempt_generation"], 0)

        with self.assertRaises(IdempotencyConflict):
            self.repository.create_legacy_task_execution(
                job_id, "input:0", "DOWNLOAD_INPUT", "b" * 64
            )
        with self.repository._session() as session:
            record = session.get(LegacyTaskExecutionRecord, first["id"])
            self.assertEqual(record.source_ref_sha256, source_hash)
            self.assertEqual(record.state, "PENDING")
            self.assertIsNone(record.lease_token_sha256)

    def test_legacy_task_execution_claim_is_exclusive_and_expired_lease_fails_closed(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:0", "DOWNLOAD_INPUT", "c" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        self.assertEqual(claim["state"], "ACTIVE")
        self.assertEqual(claim["attempt_generation"], 1)
        self.assertTrue(claim["lease_token"])
        self.assertEqual(claim["lease_expires_at"], now + timedelta(seconds=60))

        with self.assertRaises(StageAlreadyRunning):
            self.repository.claim_legacy_task_execution(
                execution["id"], "host-b", "boot-b",
                {"pid": 4343, "start_ticks": 123457, "pid_namespace_inode": 31},
                lease_ttl_seconds=60, now=now + timedelta(seconds=1),
            )
        with self.assertRaises(InvalidStateTransition):
            self.repository.claim_legacy_task_execution(
                execution["id"], "host-b", "boot-b",
                {"pid": 4343, "start_ticks": 123457, "pid_namespace_inode": 31},
                lease_ttl_seconds=60, now=now + timedelta(seconds=61),
            )

        renewed = self.repository.renew_legacy_task_execution(
            execution["id"], claim["lease_token"],
            lease_ttl_seconds=120, now=now + timedelta(seconds=10),
        )
        self.assertEqual(renewed, now + timedelta(seconds=130))
        with self.repository._session() as session:
            record = session.get(LegacyTaskExecutionRecord, execution["id"])
            self.assertEqual(
                record.lease_token_sha256,
                hashlib.sha256(claim["lease_token"].encode("utf-8")).hexdigest(),
            )
            self.assertNotEqual(record.lease_token_sha256, claim["lease_token"])

    def test_legacy_task_handoff_fences_old_owner_and_allows_new_consumer_claim(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:0", "DOWNLOAD_INPUT", "d" * 64
        )
        now = utcnow()
        first = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a",
            {"pid": 4242, "start_ticks": 123456, "pid_namespace_inode": 30},
            lease_ttl_seconds=60, now=now,
        )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.complete_legacy_task_handoff(
                execution["id"], "wrong-token", "e" * 64, 4096,
                now=now + timedelta(seconds=1),
            )

        handed_off = self.repository.complete_legacy_task_handoff(
            execution["id"], first["lease_token"], "e" * 64, 4096,
            now=now + timedelta(seconds=1),
        )
        self.assertEqual(handed_off["state"], "HANDED_OFF")
        self.assertEqual(handed_off["handoff_sha256"], "e" * 64)
        self.assertEqual(handed_off["handoff_size_bytes"], 4096)
        self.assertIsNone(handed_off["lease_expires_at"])

        second = self.repository.claim_legacy_task_execution(
            execution["id"], "host-b", "boot-b",
            {"pid": 4343, "start_ticks": 123457, "pid_namespace_inode": 31},
            lease_ttl_seconds=60, now=now + timedelta(seconds=2),
        )
        self.assertEqual(second["attempt_generation"], 2)
        self.assertEqual(second["handoff_sha256"], "e" * 64)
        with self.assertRaises(AttemptLeaseLost):
            self.repository.finish_legacy_task_execution(
                execution["id"], first["lease_token"], "COMPLETE",
                now=now + timedelta(seconds=3),
            )

        finished = self.repository.finish_legacy_task_execution(
            execution["id"], second["lease_token"], "COMPLETE",
            now=now + timedelta(seconds=3),
        )
        self.assertEqual(finished["state"], "COMPLETE")
        with self.repository._session() as session:
            record = session.get(LegacyTaskExecutionRecord, execution["id"])
            self.assertIsNotNone(record.terminal_at)
            self.assertIsNone(record.lease_token_sha256)

    def test_legacy_task_execution_rejects_invalid_process_identity_and_terminal_outcome(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "output:0", "PROCESS_OUTPUT", "f" * 64
        )
        with self.assertRaises(ValueError):
            self.repository.claim_legacy_task_execution(
                execution["id"], "host-a", "boot-a", {},
                lease_ttl_seconds=60,
            )
        with self.assertRaises(ValueError):
            self.repository.finish_legacy_task_execution(
                execution["id"], "token", "DELETE"
            )
        with self.assertRaises(ValueError):
            self.repository.create_legacy_task_execution(
                job_id, "bad:" + ("x" * 130), "PROCESS_OUTPUT", "f" * 64
            )


    def test_legacy_task_scratch_is_registered_before_activation_and_terminal_cleanup(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:0", "DOWNLOAD_INPUT", "1" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-0",
            "host-a", "boot-a", process, now=now,
        )
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.owner_kind, "LEGACY_TASK")
            self.assertEqual(record.owner_id, execution["id"])
            self.assertEqual(record.legacy_task_execution_id, execution["id"])
            self.assertEqual(record.state, "ALLOCATING")
            self.assertIsNone(record.child_device)
            self.assertIsNone(record.child_inode)

        state = self.repository.activate_legacy_task_scratch(
            record_id, execution["id"], claim["lease_token"],
            10, 20, 10, 31, now=now + timedelta(seconds=1),
        )
        self.assertEqual(state, "ACTIVE")
        self.assertEqual(
            self.repository.activate_legacy_task_scratch(
                record_id, execution["id"], claim["lease_token"],
                10, 20, 10, 31, now=now + timedelta(seconds=2),
            ),
            "ACTIVE",
        )
        self.repository.finish_legacy_task_execution(
            execution["id"], claim["lease_token"], "COMPLETE",
            now=now + timedelta(seconds=3),
        )
        self.assertEqual(
            self.repository.mark_legacy_task_scratch_cleanup_pending(
                execution["id"], now=now + timedelta(seconds=4)
            ),
            1,
        )
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.state, "CLEANUP_PENDING")
            self.assertEqual(record.next_retry_at, now + timedelta(seconds=4))

    def test_legacy_task_scratch_rejects_unsafe_child_and_quarantines_unactivated_registration(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:0", "DOWNLOAD_INPUT", "2" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        with self.assertRaises(ValueError):
            self.repository.register_legacy_task_scratch(
                execution["id"], claim["lease_token"], "input-download",
                self.ingestion_scratch_root_path, 10, 20, "../escape",
                "host-a", "boot-a", process, now=now,
            )
        with self.assertRaises(InvalidStateTransition):
            self.repository.register_legacy_task_scratch(
                execution["id"], claim["lease_token"], "input-download",
                self.ingestion_scratch_root_path, 10, 20, "input-0",
                "host-b", "boot-b", process, now=now,
            )

        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-1",
            "host-a", "boot-a", process, now=now,
        )
        self.repository.finish_legacy_task_execution(
            execution["id"], claim["lease_token"], "FAILED",
            error_code="download_failed", now=now + timedelta(seconds=1),
        )
        self.assertEqual(
            self.repository.mark_legacy_task_scratch_cleanup_pending(
                execution["id"], now=now + timedelta(seconds=2)
            ),
            1,
        )
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.state, "QUARANTINED")
            self.assertEqual(record.last_error_code, "child_identity_missing")



    def test_legacy_task_scratch_root_replacement_is_quarantined(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:root-check", "DOWNLOAD_INPUT", "3" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-root-check",
            "host-a", "boot-a", process, now=now,
        )
        state = self.repository.activate_legacy_task_scratch(
            record_id, execution["id"], claim["lease_token"],
            99, 20, 10, 31, now=now + timedelta(seconds=1),
        )
        self.assertEqual(state, "QUARANTINED")
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.last_error_code, "root_identity_mismatch")
            self.assertIsNone(record.child_device)
            self.assertIsNone(record.child_inode)
            execution_record = session.get(LegacyTaskExecutionRecord, execution["id"])
            self.assertEqual(execution_record.state, "QUARANTINED")
            self.assertIsNotNone(execution_record.terminal_at)



    def test_legacy_task_scratch_child_identity_mismatch_quarantines_execution(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:child-check", "DOWNLOAD_INPUT", "4" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-child-check",
            "host-a", "boot-a", process, now=now,
        )
        self.assertEqual(
            self.repository.activate_legacy_task_scratch(
                record_id, execution["id"], claim["lease_token"],
                10, 20, 10, 31, now=now + timedelta(seconds=1),
            ),
            "ACTIVE",
        )
        self.assertEqual(
            self.repository.activate_legacy_task_scratch(
                record_id, execution["id"], claim["lease_token"],
                10, 20, 10, 32, now=now + timedelta(seconds=2),
            ),
            "QUARANTINED",
        )
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            execution_record = session.get(LegacyTaskExecutionRecord, execution["id"])
            self.assertEqual(record.last_error_code, "child_identity_mismatch")
            self.assertEqual(execution_record.state, "QUARANTINED")
            self.assertIsNone(execution_record.lease_token_sha256)



    def test_legacy_task_scratch_cleanup_claim_defers_live_owner_then_completes(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:reaper", "DOWNLOAD_INPUT", "5" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        owner_claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], owner_claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-reaper",
            "host-a", "boot-a", process, now=now,
        )
        self.repository.activate_legacy_task_scratch(
            record_id, execution["id"], owner_claim["lease_token"],
            10, 20, 10, 31, now=now + timedelta(seconds=1),
        )
        self.repository.finish_legacy_task_execution(
            execution["id"], owner_claim["lease_token"], "COMPLETE",
            now=now + timedelta(seconds=2),
        )
        self.repository.mark_legacy_task_scratch_cleanup_pending(
            execution["id"], now=now + timedelta(seconds=3)
        )

        first = self.repository.claim_legacy_task_scratch_cleanup(
            root_path=self.ingestion_scratch_root_path,
            root_device=10,
            root_inode=20,
            worker_id="host-a",
            boot_id="boot-a",
            pid_namespace_inode=30,
            limit=10,
            claim_ttl_seconds=60,
            now=now + timedelta(seconds=4),
        )
        self.assertEqual(first["quarantined"], 0)
        self.assertEqual(len(first["claims"]), 1)
        cleanup_claim = first["claims"][0]
        self.assertEqual(cleanup_claim["execution_id"], execution["id"])
        self.assertEqual(cleanup_claim["state"], "CLEANUP_PENDING")

        released = self.repository.release_legacy_task_scratch_cleanup_claim(
            record_id=record_id,
            execution_id=execution["id"],
            claim_token=cleanup_claim["claim_token"],
            retry_delay_seconds=30,
            now=now + timedelta(seconds=5),
        )
        self.assertEqual(released, "CLEANUP_PENDING")
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.cleanup_attempts, 0)
            self.assertIsNone(record.claim_token_sha256)
            self.assertEqual(
                record.next_retry_at, now + timedelta(seconds=35)
            )

        second = self.repository.claim_legacy_task_scratch_cleanup(
            root_path=self.ingestion_scratch_root_path,
            root_device=10,
            root_inode=20,
            worker_id="host-a",
            boot_id="boot-a",
            pid_namespace_inode=30,
            limit=10,
            claim_ttl_seconds=60,
            now=now + timedelta(seconds=36),
        )
        self.assertEqual(len(second["claims"]), 1)
        final_state = self.repository.complete_legacy_task_scratch_cleanup(
            record_id=record_id,
            execution_id=execution["id"],
            claim_token=second["claims"][0]["claim_token"],
            outcome="CLEANED",
            now=now + timedelta(seconds=37),
        )
        self.assertEqual(final_state, "CLEANED")
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.state, "CLEANED")
            self.assertIsNotNone(record.cleanup_completed_at)
            self.assertIsNone(record.claim_token_sha256)

    def test_legacy_task_scratch_reaper_quarantines_root_and_host_mismatches(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:reaper-mismatch", "DOWNLOAD_INPUT", "6" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        owner_claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], owner_claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-reaper-mismatch",
            "host-a", "boot-a", process, now=now,
        )
        self.repository.activate_legacy_task_scratch(
            record_id, execution["id"], owner_claim["lease_token"],
            10, 20, 10, 31, now=now + timedelta(seconds=1),
        )
        self.repository.finish_legacy_task_execution(
            execution["id"], owner_claim["lease_token"], "COMPLETE",
            now=now + timedelta(seconds=2),
        )
        self.repository.mark_legacy_task_scratch_cleanup_pending(
            execution["id"], now=now + timedelta(seconds=3)
        )

        result = self.repository.claim_legacy_task_scratch_cleanup(
            root_path=self.ingestion_scratch_root_path,
            root_device=99,
            root_inode=20,
            worker_id="host-a",
            boot_id="boot-a",
            pid_namespace_inode=30,
            limit=10,
            claim_ttl_seconds=60,
            now=now + timedelta(seconds=4),
        )
        self.assertEqual(result["claims"], [])
        self.assertEqual(result["quarantined"], 1)
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.state, "QUARANTINED")
            self.assertEqual(record.last_error_code, "root_or_owner_identity_mismatch")

    def test_legacy_task_scratch_reaper_does_not_claim_nonterminal_execution(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:reaper-active", "DOWNLOAD_INPUT", "7" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        owner_claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], owner_claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-reaper-active",
            "host-a", "boot-a", process, now=now,
        )
        self.repository.activate_legacy_task_scratch(
            record_id, execution["id"], owner_claim["lease_token"],
            10, 20, 10, 31, now=now + timedelta(seconds=1),
        )
        self.repository.complete_legacy_task_handoff(
            execution["id"], owner_claim["lease_token"], "8" * 64, 4096,
            now=now + timedelta(seconds=2),
        )
        result = self.repository.claim_legacy_task_scratch_cleanup(
            root_path=self.ingestion_scratch_root_path,
            root_device=10,
            root_inode=20,
            worker_id="host-a",
            boot_id="boot-a",
            pid_namespace_inode=30,
            limit=10,
            claim_ttl_seconds=60,
            now=now + timedelta(seconds=3),
        )
        self.assertEqual(result["claims"], [])
        self.assertEqual(result["quarantined"], 0)



    def test_legacy_task_scratch_reaper_leaves_other_hosts_records_for_their_owner(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:foreign-host", "DOWNLOAD_INPUT", "9" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        owner_claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], owner_claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-foreign-host",
            "host-a", "boot-a", process, now=now,
        )
        self.repository.activate_legacy_task_scratch(
            record_id, execution["id"], owner_claim["lease_token"],
            10, 20, 10, 31, now=now + timedelta(seconds=1),
        )
        self.repository.finish_legacy_task_execution(
            execution["id"], owner_claim["lease_token"], "COMPLETE",
            now=now + timedelta(seconds=2),
        )
        self.repository.mark_legacy_task_scratch_cleanup_pending(
            execution["id"], now=now + timedelta(seconds=3)
        )

        result = self.repository.claim_legacy_task_scratch_cleanup(
            root_path=self.ingestion_scratch_root_path,
            root_device=10,
            root_inode=20,
            worker_id="host-b",
            boot_id="boot-b",
            pid_namespace_inode=30,
            limit=10,
            claim_ttl_seconds=60,
            now=now + timedelta(seconds=4),
        )
        self.assertEqual(result["claims"], [])
        self.assertEqual(result["quarantined"], 0)
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.state, "CLEANUP_PENDING")
            self.assertIsNone(record.claim_token_sha256)


    def test_legacy_task_handoff_returns_only_matching_active_scratch_identity(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:0", "DOWNLOAD_INPUT", "a" * 64
        )
        self.assertIsNone(
            self.repository.get_legacy_task_handoff(execution["id"])
        )

        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-0",
            "host-a", "boot-a", process, now=now,
        )
        self.assertEqual(
            self.repository.activate_legacy_task_scratch(
                record_id, execution["id"], claim["lease_token"],
                10, 20, 10, 31, now=now + timedelta(seconds=1),
            ),
            "ACTIVE",
        )
        self.repository.complete_legacy_task_handoff(
            execution["id"], claim["lease_token"], "b" * 64, 4096,
            now=now + timedelta(seconds=2),
        )

        handoff = self.repository.get_legacy_task_handoff(execution["id"])
        self.assertEqual(handoff["execution"]["state"], "HANDED_OFF")
        self.assertEqual(handoff["execution"]["handoff_sha256"], "b" * 64)
        self.assertEqual(handoff["execution"]["handoff_size_bytes"], 4096)
        self.assertEqual(handoff["scratch"]["record_id"], record_id)
        self.assertEqual(handoff["scratch"]["root_path"], self.ingestion_scratch_root_path)
        self.assertEqual(handoff["scratch"]["child_name"], "input-0")
        self.assertEqual(handoff["scratch"]["child_device"], 10)
        self.assertEqual(handoff["scratch"]["child_inode"], 31)
        self.assertEqual(handoff["scratch"]["worker_id"], "host-a")
        self.assertEqual(handoff["scratch"]["boot_id"], "boot-a")
        self.assertEqual(handoff["scratch"]["process_pid"], 4242)
        self.assertEqual(handoff["scratch"]["process_start_ticks"], 123456)
        self.assertEqual(handoff["scratch"]["pid_namespace_inode"], 30)
        self.assertNotIn("lease_token", handoff["execution"])
        self.assertNotIn("lease_identity_sha256", handoff["scratch"])


    def test_initial_input_executions_atomically_store_opaque_source_references(self):
        job_id = self.create_job()
        source_reference = {
            "bucket_name": "input-bucket",
            "object_key": "source/video.mp4",
            "file_name": "video.mp4",
            "input_type": "video",
        }
        source_digest = hashlib.sha256(
            "\0".join((
                "video", "input-bucket", "source/video.mp4"
            )).encode("utf-8")
        ).hexdigest()
        specification = {
            "stage_key": "legacy-input:video:0:download:0",
            "task_family": "DOWNLOAD_INPUT",
            "source_ref_sha256": source_digest,
            "source_reference": source_reference,
        }
        created = self.repository.create_legacy_task_executions(
            job_id, [specification]
        )
        self.assertTrue(created["created_any"])
        execution_id = created["executions"][0]["id"]
        resolved = self.repository.get_legacy_task_source_reference(
            execution_id, allow_pending=True
        )
        self.assertEqual(resolved["object_key"], "source/video.mp4")
        self.assertEqual(resolved["bucket_name"], "input-bucket")

        repeated = self.repository.create_legacy_task_executions(
            job_id, [specification]
        )
        self.assertFalse(repeated["created_any"])
        self.assertEqual(repeated["executions"][0]["id"], execution_id)

        changed = dict(specification)
        changed["source_ref_sha256"] = hashlib.sha256(
            "\0".join((
                "video", "input-bucket", "source/changed.mp4"
            )).encode("utf-8")
        ).hexdigest()
        changed["source_reference"] = dict(
            source_reference,
            object_key="source/changed.mp4",
            file_name="changed.mp4",
        )
        with self.assertRaises(IdempotencyConflict):
            self.repository.create_legacy_task_executions(
                job_id, [changed]
            )

    def test_legacy_task_source_reference_is_private_and_lease_fenced(self):
        job_id = self.create_job()
        source_digest = hashlib.sha256(
            "\0".join(("video", "input-bucket", "source/video.mp4")).encode(
                "utf-8"
            )
        ).hexdigest()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:source-reference", "DOWNLOAD_INPUT", source_digest
        )
        now = utcnow()
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-source", "boot-source",
            {
                "pid": 4310,
                "start_ticks": 123510,
                "pid_namespace_inode": 40,
            },
            lease_ttl_seconds=60, now=now,
        )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.set_legacy_task_source_reference(
                execution["id"], "wrong-token", "input-bucket",
                "source/video.mp4", "video.mp4", "video",
                now=now + timedelta(seconds=1),
            )

        registered = self.repository.set_legacy_task_source_reference(
            execution["id"], claim["lease_token"], "input-bucket",
            "source/video.mp4", "video.mp4", "video",
            now=now + timedelta(seconds=1),
        )
        self.assertEqual(registered["state"], "ACTIVE")
        self.assertNotIn("source_bucket", registered)
        self.assertNotIn("source_object_key", registered)
        self.assertNotIn("source_file_name", registered)

        self.repository.complete_legacy_task_handoff(
            execution["id"], claim["lease_token"], "a" * 64, 4096,
            now=now + timedelta(seconds=2),
        )
        resolved = self.repository.get_legacy_task_source_reference(
            execution["id"]
        )
        self.assertEqual(
            resolved,
            {
                "bucket_name": "input-bucket",
                "object_key": "source/video.mp4",
                "file_name": "video.mp4",
                "input_type": "video",
                "source_ref_sha256": source_digest,
            },
        )
        snapshot = self.repository.get_legacy_task_execution(execution["id"])
        self.assertNotIn("source_bucket", snapshot)
        self.assertNotIn("source_object_key", snapshot)
        self.assertNotIn("source_file_name", snapshot)

        retry_claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-source-retry", "boot-source-retry",
            {
                "pid": 4313,
                "start_ticks": 123513,
                "pid_namespace_inode": 41,
            },
            lease_ttl_seconds=60,
        )
        released = self.repository.release_legacy_task_execution(
            execution["id"], retry_claim["lease_token"]
        )
        self.assertEqual(released["state"], "HANDED_OFF")
        self.assertEqual(
            self.repository.get_legacy_task_source_reference(
                execution["id"]
            )["object_key"],
            "source/video.mp4",
        )

    def test_missing_source_failure_only_transitions_pending_execution(self):
        job_id = self.create_job()
        source_digest = hashlib.sha256(
            "\0".join(("video", "input-bucket", "source/video.mp4")).encode(
                "utf-8"
            )
        ).hexdigest()
        pending = self.repository.create_legacy_task_execution(
            job_id, "input:missing-source-pending",
            "DOWNLOAD_INPUT", source_digest,
            source_reference={
                "bucket_name": "input-bucket",
                "object_key": "source/video.mp4",
                "file_name": "video.mp4",
                "input_type": "video",
            },
        )
        failed = self.repository.fail_legacy_task_execution_if_pending(
            pending["id"]
        )
        self.assertEqual(failed["state"], "FAILED")
        self.assertIsNone(
            self.repository.get_legacy_task_source_reference(
                pending["id"], allow_failed=True
            )
        )

        handed_off = self.repository.create_legacy_task_execution(
            job_id, "input:missing-source-handed-off",
            "DOWNLOAD_INPUT", source_digest,
            source_reference={
                "bucket_name": "input-bucket",
                "object_key": "source/video.mp4",
                "file_name": "video.mp4",
                "input_type": "video",
            },
        )
        claim = self.repository.claim_legacy_task_execution(
            handed_off["id"], "host-check", "boot-check",
            {
                "pid": 4312,
                "start_ticks": 123512,
                "pid_namespace_inode": 40,
            },
            lease_ttl_seconds=60,
        )
        self.repository.complete_legacy_task_handoff(
            handed_off["id"], claim["lease_token"], "a" * 64, 4096
        )
        preserved = self.repository.fail_legacy_task_execution_if_pending(
            handed_off["id"]
        )
        self.assertEqual(preserved["state"], "HANDED_OFF")
        self.assertEqual(
            self.repository.get_legacy_task_source_reference(
                handed_off["id"]
            )["object_key"],
            "source/video.mp4",
        )

    def test_legacy_task_source_reference_rejects_mutable_or_unsafe_locators(self):
        job_id = self.create_job()
        source_digest = hashlib.sha256(
            "\0".join(("video", "input-bucket", "source/video.mp4")).encode(
                "utf-8"
            )
        ).hexdigest()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:source-reference-validation",
            "DOWNLOAD_INPUT", source_digest,
        )
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-source", "boot-source",
            {
                "pid": 4311,
                "start_ticks": 123511,
                "pid_namespace_inode": 40,
            },
            lease_ttl_seconds=60,
        )
        with self.assertRaises(ValueError):
            self.repository.set_legacy_task_source_reference(
                execution["id"], claim["lease_token"], "input-bucket",
                "../video.mp4", "../video.mp4", "video",
            )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.set_legacy_task_source_reference(
                execution["id"], claim["lease_token"], "input-bucket",
                "source/other.mp4", "other.mp4", "video",
            )

    def test_legacy_task_consumer_attempt_fence_blocks_parallel_generations(self):
        job_id = self.create_job()
        source_digest = hashlib.sha256(
            "\0".join(("video", "input-bucket", "source/video.mp4")).encode(
                "utf-8"
            )
        ).hexdigest()
        parent = self.repository.create_legacy_task_execution(
            job_id, "input:consumer-attempt-fence", "DOWNLOAD_INPUT",
            source_digest,
        )
        now = utcnow()
        parent_claim = self.repository.claim_legacy_task_execution(
            parent["id"], "host-parent", "boot-parent",
            {
                "pid": 4330,
                "start_ticks": 123530,
                "pid_namespace_inode": 45,
            },
            lease_ttl_seconds=60, now=now,
        )
        self.repository.set_legacy_task_source_reference(
            parent["id"], parent_claim["lease_token"], "input-bucket",
            "source/video.mp4", "video.mp4", "video",
            now=now + timedelta(seconds=1),
        )
        self.repository.complete_legacy_task_handoff(
            parent["id"], parent_claim["lease_token"], "a" * 64, 4096,
            now=now + timedelta(seconds=2),
        )
        self.repository.register_legacy_task_consumers(
            parent["id"], ["playlist:0"], now=now + timedelta(seconds=3)
        )
        consumer_digest = hashlib.sha256(
            b"playlist:0"
        ).hexdigest()[:36]
        child_stage_key = "legacy-consumer:{}:{}:0".format(
            parent["id"], consumer_digest
        )
        child = self.repository.create_legacy_task_execution(
            job_id,
            child_stage_key,
            "PROCESS_OUTPUT",
            source_digest,
            consumer_parent_id=parent["id"],
            consumer_key="playlist:0",
        )
        with self.assertRaises(StageAlreadyRunning):
            self.repository.create_legacy_task_execution(
                job_id,
                "legacy-consumer:{}:{}:1".format(
                    parent["id"], consumer_digest
                ),
                "PROCESS_OUTPUT",
                source_digest,
                consumer_parent_id=parent["id"],
                consumer_key="playlist:0",
            )
        child_claim = self.repository.claim_legacy_task_execution(
            child["id"], "host-child", "boot-child",
            {
                "pid": 4331,
                "start_ticks": 123531,
                "pid_namespace_inode": 46,
            },
            lease_ttl_seconds=60, now=now + timedelta(seconds=4),
        )
        with self.assertRaises(StageAlreadyRunning):
            self.repository.assert_legacy_task_consumer_attempt_available(
                parent["id"], "playlist:0"
            )

        self.repository.finish_legacy_task_execution(
            child["id"], child_claim["lease_token"], outcome="FAILED",
            error_code="consumer_attempt_failed",
            now=now + timedelta(seconds=5),
        )
        self.assertTrue(
            self.repository.assert_legacy_task_consumer_attempt_available(
                parent["id"], "playlist:0"
            )
        )
        latest_attempt = self.repository.get_legacy_task_consumer_attempt(
            parent["id"], "playlist:0"
        )
        self.assertEqual(latest_attempt["id"], child["id"])
        self.assertEqual(latest_attempt["state"], "FAILED")
        self.assertEqual(latest_attempt["attempt_generation"], 1)

        retry_child = self.repository.create_legacy_task_execution(
            parent["job_id"],
            "legacy-consumer:{}:{}:1".format(
                parent["id"],
                hashlib.sha256(b"playlist:0").hexdigest()[:36],
            ),
            "PROCESS_OUTPUT",
            parent["source_ref_sha256"],
            consumer_parent_id=parent["id"],
            consumer_key="playlist:0",
        )
        self.assertEqual(retry_child["attempt_generation"], 1)
        self.assertNotEqual(retry_child["id"], child["id"])
        latest_attempt = self.repository.get_legacy_task_consumer_attempt(
            parent["id"], "playlist:0"
        )
        self.assertEqual(latest_attempt["id"], retry_child["id"])
        self.assertEqual(latest_attempt["attempt_generation"], 1)

    def test_legacy_task_consumer_result_store_is_idempotent_and_bounded(self):
        task_id = "task-result-store-123"
        result = {
            "directory": "/durable/output/playlist",
            "files": ["playlist.m3u8", "segment-000.ts"],
        }
        now = utcnow()
        first = self.repository.store_legacy_task_consumer_result(
            task_id, result, now=now
        )
        second = self.repository.store_legacy_task_consumer_result(
            task_id, result, now=now + timedelta(seconds=1)
        )
        self.assertEqual(first["result_sha256"], second["result_sha256"])
        self.assertEqual(
            self.repository.get_legacy_task_consumer_result(
                task_id, now=now + timedelta(seconds=2)
            )["result"],
            result,
        )
        with self.assertRaises(IdempotencyConflict):
            self.repository.store_legacy_task_consumer_result(
                task_id, {"directory": "/different/output"},
                now=now + timedelta(seconds=3),
            )
        self.assertFalse(
            self.repository.delete_legacy_task_consumer_result(
                task_id, result_sha256="f" * 64
            )
        )
        self.assertTrue(
            self.repository.delete_legacy_task_consumer_result(
                task_id, result_sha256=first["result_sha256"]
            )
        )
        self.assertIsNone(
            self.repository.get_legacy_task_consumer_result(
                task_id, now=now + timedelta(seconds=4)
            )
        )
        expired = self.repository.store_legacy_task_consumer_result(
            "task-result-expired",
            {"file_path": "/worker-private/expired.mp4"},
            now=now,
            ttl_seconds=60,
        )
        self.assertIsNotNone(
            self.repository.get_legacy_task_consumer_result(
                "task-result-expired", now=now + timedelta(seconds=30)
            )
        )
        self.assertGreaterEqual(
            self.repository.delete_expired_legacy_task_consumer_results(
                now=now + timedelta(seconds=61)
            ),
            1,
        )
        self.assertIsNone(
            self.repository.get_legacy_task_consumer_result(
                "task-result-expired", now=now + timedelta(seconds=30)
            )
        )

    def test_legacy_task_consumer_completion_requires_prepared_result(self):
        job_id = self.create_job()
        source_digest = hashlib.sha256(
            "\0".join(("video", "input-bucket", "source/complete.mp4")).encode(
                "utf-8"
            )
        ).hexdigest()
        parent = self.repository.create_legacy_task_execution(
            job_id, "input:consumer-prepared-result", "DOWNLOAD_INPUT",
            source_digest,
        )
        now = utcnow()
        parent_claim = self.repository.claim_legacy_task_execution(
            parent["id"], "host-parent", "boot-parent",
            {
                "pid": 4342,
                "start_ticks": 123542,
                "pid_namespace_inode": 50,
            },
            lease_ttl_seconds=60, now=now,
        )
        self.repository.set_legacy_task_source_reference(
            parent["id"], parent_claim["lease_token"], "input-bucket",
            "source/complete.mp4", "complete.mp4", "video",
            now=now + timedelta(seconds=1),
        )
        self.repository.complete_legacy_task_handoff(
            parent["id"], parent_claim["lease_token"], "c" * 64, 4096,
            now=now + timedelta(seconds=2),
        )
        self.repository.register_legacy_task_consumers(
            parent["id"], ["playlist:0"], now=now + timedelta(seconds=3)
        )

        task_id = "task-prepared-result-456"
        consumer_digest = hashlib.sha256(b"playlist:0").hexdigest()[:36]
        task_id_digest = hashlib.sha256(
            task_id.encode("utf-8")
        ).hexdigest()[:24]
        child = self.repository.create_legacy_task_execution(
            job_id,
            "legacy-consumer:{}:{}:0:{}".format(
                parent["id"], consumer_digest, task_id_digest
            ),
            "PROCESS_OUTPUT",
            source_digest,
            consumer_parent_id=parent["id"],
            consumer_key="playlist:0",
        )
        child_claim = self.repository.claim_legacy_task_execution(
            child["id"], "host-child", "boot-child",
            {
                "pid": 4343,
                "start_ticks": 123543,
                "pid_namespace_inode": 51,
            },
            lease_ttl_seconds=60, now=now + timedelta(seconds=4),
        )
        self.repository.record_legacy_task_handoff_content(
            child["id"], child_claim["lease_token"], "c" * 64, 4096,
            now=now + timedelta(seconds=5),
        )

        with self.assertRaises(IdempotencyConflict):
            self.repository.finish_legacy_task_consumer_attempt(
                parent["id"],
                "playlist:0",
                child["id"],
                child_claim["lease_token"],
                "COMPLETE",
                now=now + timedelta(seconds=6),
                task_id=task_id,
                result_sha256="b" * 64,
            )

        prepared = self.repository.store_legacy_task_consumer_result(
            task_id,
            {"file_path": "/durable/output/playlist.m3u8"},
            now=now + timedelta(seconds=7),
            ttl_seconds=60,
            consumer_bindings=[{
                "parent_execution_id": parent["id"],
                "consumer_key": "playlist:0",
                "child_execution_id": child["id"],
            }],
        )
        processing_complete = self.repository.finish_legacy_task_consumer_attempt(
            parent["id"],
            "playlist:0",
            child["id"],
            child_claim["lease_token"],
            "PROCESSING_COMPLETE",
            now=now + timedelta(seconds=8),
            task_id=task_id,
            result_sha256=prepared["result_sha256"],
        )
        self.assertEqual(processing_complete["completed_count"], 0)
        self.assertEqual(
            self.repository.get_legacy_task_consumer(
                parent["id"], "playlist:0"
            )["state"],
            "PENDING",
        )

        # Expired replay proof is retained while its exact consumer is pending.
        self.assertIsNotNone(
            self.repository.get_legacy_task_consumer_result(
                task_id, now=now + timedelta(seconds=70)
            )
        )
        self.assertEqual(
            self.repository.delete_expired_legacy_task_consumer_results(
                now=now + timedelta(seconds=70)
            ),
            0,
        )
        completed = self.repository.finish_legacy_task_consumer_attempt(
            parent["id"],
            "playlist:0",
            child["id"],
            None,
            "COMPLETE",
            now=now + timedelta(seconds=72),
            task_id=task_id,
            result_sha256=prepared["result_sha256"],
        )
        self.assertEqual(completed["completed_count"], 1)
        self.assertEqual(
            self.repository.get_legacy_task_consumer(
                parent["id"], "playlist:0"
            )["state"],
            "COMPLETE",
        )
        self.assertEqual(
            self.repository.delete_expired_legacy_task_consumer_results(
                now=now + timedelta(days=2)
            ),
            1,
        )
        self.assertIsNone(
            self.repository.get_legacy_task_consumer_result(
                task_id, now=now + timedelta(days=2, seconds=1)
            )
        )

    def test_legacy_task_consumer_backend_success_recovers_failed_child(self):
        job_id = self.create_job()
        source_digest = hashlib.sha256(
            "\0".join(("video", "input-bucket", "source/video.mp4")).encode(
                "utf-8"
            )
        ).hexdigest()
        parent = self.repository.create_legacy_task_execution(
            job_id, "input:consumer-result-recovery", "DOWNLOAD_INPUT",
            source_digest,
        )
        now = utcnow()
        parent_claim = self.repository.claim_legacy_task_execution(
            parent["id"], "host-parent", "boot-parent",
            {
                "pid": 4340,
                "start_ticks": 123540,
                "pid_namespace_inode": 48,
            },
            lease_ttl_seconds=60, now=now,
        )
        self.repository.set_legacy_task_source_reference(
            parent["id"], parent_claim["lease_token"], "input-bucket",
            "source/video.mp4", "video.mp4", "video",
            now=now + timedelta(seconds=1),
        )
        self.repository.complete_legacy_task_handoff(
            parent["id"], parent_claim["lease_token"], "a" * 64, 4096,
            now=now + timedelta(seconds=2),
        )
        self.repository.register_legacy_task_consumers(
            parent["id"], ["playlist:0"], now=now + timedelta(seconds=3)
        )

        task_id = "task-result-recovery-123"
        consumer_digest = hashlib.sha256(
            b"playlist:0"
        ).hexdigest()[:36]
        task_id_digest = hashlib.sha256(
            task_id.encode("utf-8")
        ).hexdigest()[:24]
        child = self.repository.create_legacy_task_execution(
            job_id,
            "legacy-consumer:{}:{}:0:{}".format(
                parent["id"], consumer_digest, task_id_digest
            ),
            "PROCESS_OUTPUT",
            source_digest,
            consumer_parent_id=parent["id"],
            consumer_key="playlist:0",
        )
        child_claim = self.repository.claim_legacy_task_execution(
            child["id"], "host-child", "boot-child",
            {
                "pid": 4341,
                "start_ticks": 123541,
                "pid_namespace_inode": 49,
            },
            lease_ttl_seconds=60, now=now + timedelta(seconds=4),
        )
        self.repository.record_legacy_task_handoff_content(
            child["id"], child_claim["lease_token"], "a" * 64, 4096,
            now=now + timedelta(seconds=5),
        )
        self.repository.finish_legacy_task_execution(
            child["id"], child_claim["lease_token"], outcome="FAILED",
            error_code="worker_process_lost",
            now=now + timedelta(seconds=6),
        )
        prepared_result = self.repository.store_legacy_task_consumer_result(
            task_id,
            {"directory": "/durable/output/playlist"},
            now=now + timedelta(seconds=7),
        )

        recovered = self.repository.finish_legacy_task_consumer_attempt(
            parent["id"],
            "playlist:0",
            child["id"],
            None,
            "COMPLETE",
            now=now + timedelta(seconds=8),
            task_id=task_id,
            result_sha256=prepared_result["result_sha256"],
        )
        self.assertEqual(recovered["completed_count"], 1)
        self.assertEqual(
            self.repository.get_legacy_task_consumer(
                parent["id"], "playlist:0"
            )["state"],
            "COMPLETE",
        )
        self.assertEqual(
            self.repository.get_legacy_task_consumer_attempt(
                parent["id"], "playlist:0"
            )["state"],
            "COMPLETE",
        )
        self.assertIsNone(
            self.repository.get_legacy_task_source_reference(parent["id"])
        )

    def test_legacy_task_consumer_handoff_content_keeps_reader_lease_active(self):
        job_id = self.create_job()
        source_digest = hashlib.sha256(
            "\0".join(("video", "input-bucket", "source/video.mp4")).encode(
                "utf-8"
            )
        ).hexdigest()
        parent = self.repository.create_legacy_task_execution(
            job_id, "input:consumer-content", "DOWNLOAD_INPUT", source_digest
        )
        now = utcnow()
        parent_claim = self.repository.claim_legacy_task_execution(
            parent["id"], "host-parent", "boot-parent",
            {
                "pid": 4320,
                "start_ticks": 123520,
                "pid_namespace_inode": 42,
            },
            lease_ttl_seconds=60, now=now,
        )
        self.repository.set_legacy_task_source_reference(
            parent["id"], parent_claim["lease_token"], "input-bucket",
            "source/video.mp4", "video.mp4", "video",
            now=now + timedelta(seconds=1),
        )
        self.repository.complete_legacy_task_handoff(
            parent["id"], parent_claim["lease_token"], "a" * 64, 4096,
            now=now + timedelta(seconds=2),
        )
        self.repository.register_legacy_task_consumers(
            parent["id"], ["playlist:0"], now=now + timedelta(seconds=3)
        )

        consumer_digest = hashlib.sha256(
            b"playlist:0"
        ).hexdigest()[:36]
        child = self.repository.create_legacy_task_execution(
            job_id,
            "legacy-consumer:{}:{}:0".format(parent["id"], consumer_digest),
            "PROCESS_OUTPUT",
            source_digest,
        )
        child_claim = self.repository.claim_legacy_task_execution(
            child["id"], "host-child", "boot-child",
            {
                "pid": 4321,
                "start_ticks": 123521,
                "pid_namespace_inode": 43,
            },
            lease_ttl_seconds=60, now=now + timedelta(seconds=4),
        )
        recorded = self.repository.record_legacy_task_handoff_content(
            child["id"], child_claim["lease_token"], "a" * 64, 4096,
            now=now + timedelta(seconds=5),
        )
        self.assertEqual(recorded["state"], "ACTIVE")
        self.assertNotIn("lease_token", recorded)
        self.assertEqual(
            self.repository.get_legacy_task_consumer(
                parent["id"], "playlist:0"
            )["state"],
            "PENDING",
        )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.record_legacy_task_handoff_content(
                child["id"], "wrong-token", "a" * 64, 4096,
                now=now + timedelta(seconds=6),
            )

        released = self.repository.release_legacy_task_execution(
            child["id"], child_claim["lease_token"],
            now=now + timedelta(seconds=7),
        )
        self.assertEqual(released["state"], "HANDED_OFF")
        self.assertEqual(
            self.repository.get_legacy_task_consumer(
                parent["id"], "playlist:0"
            )["state"],
            "PENDING",
        )

        resumed = self.repository.claim_legacy_task_execution(
            child["id"], "host-next", "boot-next",
            {
                "pid": 4322,
                "start_ticks": 123522,
                "pid_namespace_inode": 44,
            },
            lease_ttl_seconds=60, now=now + timedelta(seconds=8),
        )
        retry_summary = self.repository.finish_legacy_task_consumer_attempt(
            parent["id"],
            "playlist:0",
            child["id"],
            resumed["lease_token"],
            "RETRYABLE",
            error_code="s3_timeout",
            now=now + timedelta(seconds=9),
        )
        self.assertEqual(retry_summary["pending_count"], 1)
        self.assertEqual(
            self.repository.get_legacy_task_consumer(
                parent["id"], "playlist:0"
            )["state"],
            "PENDING",
        )
        self.assertTrue(
            self.repository.assert_legacy_task_consumer_attempt_available(
                parent["id"], "playlist:0"
            )
        )

        retry_child = self.repository.create_legacy_task_execution(
            job_id,
            "legacy-consumer:{}:{}:1".format(parent["id"], consumer_digest),
            "PROCESS_OUTPUT",
            source_digest,
        )
        retry_child_claim = self.repository.claim_legacy_task_execution(
            retry_child["id"], "host-retry", "boot-retry",
            {
                "pid": 4323,
                "start_ticks": 123523,
                "pid_namespace_inode": 47,
            },
            lease_ttl_seconds=60, now=now + timedelta(seconds=10),
        )
        self.repository.record_legacy_task_handoff_content(
            retry_child["id"], retry_child_claim["lease_token"], "a" * 64,
            4096, now=now + timedelta(seconds=11),
        )
        summary = self.repository.finish_legacy_task_consumer_attempt(
            parent["id"],
            "playlist:0",
            retry_child["id"],
            retry_child_claim["lease_token"],
            "COMPLETE",
            now=now + timedelta(seconds=12),
        )
        self.assertEqual(summary["completed_count"], 1)
        consumer = self.repository.get_legacy_task_consumer(
            parent["id"], "playlist:0"
        )
        self.assertEqual(consumer["state"], "COMPLETE")
        self.assertEqual(consumer["execution_state"], "COMPLETE")
        self.assertIsNone(
            self.repository.get_legacy_task_source_reference(parent["id"])
        )

    def test_legacy_task_consumer_lookup_and_retry_release_preserve_pending_state(self):
        job_id = self.create_job()
        input_execution = self.repository.create_legacy_task_execution(
            job_id, "input:retry", "DOWNLOAD_INPUT", "a" * 64
        )
        now = utcnow()
        input_claim = self.repository.claim_legacy_task_execution(
            input_execution["id"], "host-a", "boot-a",
            {
                "pid": 4250,
                "start_ticks": 123460,
                "pid_namespace_inode": 30,
            },
            lease_ttl_seconds=60, now=now,
        )
        self.repository.complete_legacy_task_handoff(
            input_execution["id"], input_claim["lease_token"], "b" * 64, 4096,
            now=now + timedelta(seconds=1),
        )
        self.repository.register_legacy_task_consumers(
            input_execution["id"], ["playlist:0"],
            now=now + timedelta(seconds=2),
        )

        consumer_execution = self.repository.create_legacy_task_execution(
            job_id, "consumer:input-retry:playlist-0",
            "PROCESS_OUTPUT", "c" * 64,
        )
        consumer_claim = self.repository.claim_legacy_task_execution(
            consumer_execution["id"], "host-b", "boot-b",
            {
                "pid": 4251,
                "start_ticks": 123461,
                "pid_namespace_inode": 31,
            },
            lease_ttl_seconds=60,
            now=now + timedelta(seconds=3),
        )
        self.repository.complete_legacy_task_handoff(
            consumer_execution["id"], consumer_claim["lease_token"],
            "d" * 64, 4096, now=now + timedelta(seconds=4),
        )

        consumer = self.repository.get_legacy_task_consumer(
            input_execution["id"], "playlist:0"
        )
        self.assertEqual(consumer["state"], "PENDING")
        self.assertEqual(consumer["execution_state"], "HANDED_OFF")
        self.assertNotIn("lease_token", consumer)
        self.assertIsNone(self.repository.get_legacy_task_consumer(
            input_execution["id"], "missing"
        ))
        with self.assertRaises(ValueError):
            self.repository.get_legacy_task_consumer(
                input_execution["id"], "../unsafe"
            )

        retry_claim = self.repository.claim_legacy_task_execution(
            consumer_execution["id"], "host-c", "boot-c",
            {
                "pid": 4252,
                "start_ticks": 123462,
                "pid_namespace_inode": 32,
            },
            lease_ttl_seconds=60,
            now=now + timedelta(seconds=5),
        )
        released = self.repository.release_legacy_task_execution(
            consumer_execution["id"], retry_claim["lease_token"],
            now=now + timedelta(seconds=6),
        )
        self.assertEqual(released["state"], "HANDED_OFF")
        self.assertIsNone(released["lease_expires_at"])
        consumer = self.repository.get_legacy_task_consumer(
            input_execution["id"], "playlist:0"
        )
        self.assertEqual(consumer["state"], "PENDING")
        self.assertEqual(consumer["execution_state"], "HANDED_OFF")

        resumed = self.repository.claim_legacy_task_execution(
            consumer_execution["id"], "host-d", "boot-d",
            {
                "pid": 4253,
                "start_ticks": 123463,
                "pid_namespace_inode": 33,
            },
            lease_ttl_seconds=60,
            now=now + timedelta(seconds=7),
        )
        self.assertTrue(resumed["lease_token"])
        self.assertEqual(resumed["state"], "ACTIVE")

    def test_legacy_task_execution_retry_release_is_lease_fenced(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:retry-fence", "DOWNLOAD_INPUT", "c" * 64
        )
        now = utcnow()
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a",
            {
                "pid": 4260,
                "start_ticks": 123470,
                "pid_namespace_inode": 30,
            },
            lease_ttl_seconds=60, now=now,
        )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.release_legacy_task_execution(
                execution["id"], "wrong-token",
                now=now + timedelta(seconds=1),
            )
        with self.assertRaises(InvalidStateTransition):
            self.repository.release_legacy_task_execution(
                execution["id"], claim["lease_token"],
                now=now + timedelta(seconds=2),
            )

    def test_legacy_task_consumers_are_immutable_and_hold_scratch_until_all_complete(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:0", "DOWNLOAD_INPUT", "c" * 64
        )
        now = utcnow()
        process = {
            "pid": 4242,
            "start_ticks": 123456,
            "pid_namespace_inode": 30,
        }
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution["id"], claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-0",
            "host-a", "boot-a", process, now=now,
        )
        self.repository.activate_legacy_task_scratch(
            record_id, execution["id"], claim["lease_token"],
            10, 20, 10, 31, now=now + timedelta(seconds=1),
        )
        self.repository.complete_legacy_task_handoff(
            execution["id"], claim["lease_token"], "d" * 64, 4096,
            now=now + timedelta(seconds=2),
        )

        registered = self.repository.register_legacy_task_consumers(
            execution["id"], ["p0", "t0"], now=now + timedelta(seconds=3)
        )
        repeated = self.repository.register_legacy_task_consumers(
            execution["id"], ["t0", "p0"], now=now + timedelta(seconds=4)
        )
        self.assertEqual(registered, repeated)
        self.assertEqual(registered["expected_count"], 2)
        self.assertEqual(registered["pending_count"], 2)
        with self.assertRaises(IdempotencyConflict):
            self.repository.register_legacy_task_consumers(
                execution["id"], ["p0"], now=now + timedelta(seconds=5)
            )
        with self.assertRaises(ValueError):
            self.repository.register_legacy_task_consumers(
                execution["id"], ["p0", "p0"], now=now + timedelta(seconds=5)
            )

        with self.assertRaises(ValueError):
            self.repository.complete_legacy_task_consumer(
                execution["id"], "p0", "COMPLETE", error_code="unexpected",
                now=now + timedelta(seconds=6),
            )
        first = self.repository.complete_legacy_task_consumer(
            execution["id"], "p0", "COMPLETE", now=now + timedelta(seconds=6)
        )
        self.assertEqual(first["execution_state"], "HANDED_OFF")
        self.assertEqual(first["pending_count"], 1)
        with self.repository._session() as session:
            scratch = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(scratch.state, "ACTIVE")

        self.assertEqual(
            self.repository.complete_legacy_task_consumer(
                execution["id"], "p0", "COMPLETE",
                now=now + timedelta(seconds=7),
            ),
            first,
        )
        final = self.repository.complete_legacy_task_consumer(
            execution["id"], "t0", "COMPLETE", now=now + timedelta(seconds=8)
        )
        self.assertEqual(final["execution_state"], "COMPLETE")
        self.assertEqual(final["completed_count"], 2)
        self.assertEqual(final["pending_count"], 0)
        self.assertTrue(final["terminal"])
        with self.repository._session() as session:
            execution_record = session.get(
                LegacyTaskExecutionRecord, execution["id"]
            )
            scratch = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(execution_record.state, "COMPLETE")
            self.assertIsNotNone(execution_record.terminal_at)
            self.assertEqual(scratch.state, "CLEANUP_PENDING")
            self.assertEqual(scratch.next_retry_at, now + timedelta(seconds=8))
        with self.assertRaises(IdempotencyConflict):
            self.repository.complete_legacy_task_consumer(
                execution["id"], "t0", "FAILED",
                now=now + timedelta(seconds=9),
            )

    def test_legacy_task_consumer_failure_is_terminal_only_after_every_consumer_finishes(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:1", "DOWNLOAD_INPUT", "e" * 64
        )
        now = utcnow()
        process = {
            "pid": 4243,
            "start_ticks": 123457,
            "pid_namespace_inode": 30,
        }
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=60, now=now,
        )
        self.repository.complete_legacy_task_handoff(
            execution["id"], claim["lease_token"], "f" * 64, 2048,
            now=now + timedelta(seconds=1),
        )
        self.repository.register_legacy_task_consumers(
            execution["id"], ["p1", "t1"], now=now + timedelta(seconds=2)
        )

        partial = self.repository.complete_legacy_task_consumer(
            execution["id"], "p1", "FAILED", error_code="upload_failed",
            now=now + timedelta(seconds=3),
        )
        self.assertEqual(partial["execution_state"], "HANDED_OFF")
        self.assertEqual(partial["failed_count"], 1)
        self.assertEqual(partial["pending_count"], 1)

        final = self.repository.complete_legacy_task_consumer(
            execution["id"], "t1", "CANCELLED",
            now=now + timedelta(seconds=4),
        )
        self.assertEqual(final["execution_state"], "FAILED")
        self.assertEqual(final["failed_count"], 1)
        self.assertEqual(final["cancelled_count"], 1)
        self.assertTrue(final["terminal"])
        with self.repository._session() as session:
            record = session.get(LegacyTaskExecutionRecord, execution["id"])
            self.assertEqual(record.state, "FAILED")
            self.assertEqual(record.last_error_code, "upload_failed")
            self.assertIsNotNone(record.terminal_at)


    def test_legacy_task_handoff_preserves_scratch_owners_across_worker_handoffs(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:2", "DOWNLOAD_INPUT", "9" * 64
        )
        now = utcnow()
        first_process = {
            "pid": 4244,
            "start_ticks": 123458,
            "pid_namespace_inode": 30,
        }
        first_claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", first_process,
            lease_ttl_seconds=60, now=now,
        )
        download_record_id = self.repository.register_legacy_task_scratch(
            execution["id"], first_claim["lease_token"], "input-download",
            self.ingestion_scratch_root_path, 10, 20, "input-2",
            "host-a", "boot-a", first_process, now=now,
        )
        self.repository.activate_legacy_task_scratch(
            download_record_id, execution["id"], first_claim["lease_token"],
            10, 20, 10, 32, now=now + timedelta(seconds=1),
        )
        self.repository.complete_legacy_task_handoff(
            execution["id"], first_claim["lease_token"], "a" * 64, 8192,
            now=now + timedelta(seconds=2),
        )

        second_process = {
            "pid": 5252,
            "start_ticks": 223458,
            "pid_namespace_inode": 31,
        }
        second_claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-b", "boot-b", second_process,
            lease_ttl_seconds=60, now=now + timedelta(seconds=3),
        )
        analysis_record_id = self.repository.register_legacy_task_scratch(
            execution["id"], second_claim["lease_token"], "input-analysis",
            self.ingestion_scratch_root_path, 10, 20, "analysis-2",
            "host-b", "boot-b", second_process,
            now=now + timedelta(seconds=3),
        )
        self.repository.activate_legacy_task_scratch(
            analysis_record_id, execution["id"], second_claim["lease_token"],
            10, 20, 10, 33, now=now + timedelta(seconds=4),
        )
        self.repository.complete_legacy_task_handoff(
            execution["id"], second_claim["lease_token"], "a" * 64, 8192,
            now=now + timedelta(seconds=5),
        )

        handoff = self.repository.get_legacy_task_handoff(execution["id"])
        self.assertEqual(handoff["execution"]["state"], "HANDED_OFF")
        self.assertEqual(len(handoff["scratch_records"]), 2)
        self.assertEqual(handoff["scratch"]["record_id"], analysis_record_id)
        self.assertEqual(handoff["scratch"]["purpose"], "input-analysis")
        owners = {
            record["record_id"]: record
            for record in handoff["scratch_records"]
        }
        self.assertEqual(
            owners[download_record_id]["worker_id"], "host-a"
        )
        self.assertEqual(owners[download_record_id]["boot_id"], "boot-a")
        self.assertEqual(
            owners[analysis_record_id]["worker_id"], "host-b"
        )
        self.assertEqual(owners[analysis_record_id]["boot_id"], "boot-b")
        self.assertEqual(
            owners[analysis_record_id]["process_pid"], 5252
        )
        self.assertNotIn("lease_token", handoff["execution"])


    def test_legacy_task_execution_lease_renews_and_rejects_stale_tokens(self):
        job_id = self.create_job()
        execution = self.repository.create_legacy_task_execution(
            job_id, "input:lease", "DOWNLOAD_INPUT", "1" * 64
        )
        now = utcnow()
        process = {
            "pid": 4245,
            "start_ticks": 123459,
            "pid_namespace_inode": 30,
        }
        claim = self.repository.claim_legacy_task_execution(
            execution["id"], "host-a", "boot-a", process,
            lease_ttl_seconds=30, now=now,
        )

        renewed_until = self.repository.renew_legacy_task_execution(
            execution["id"],
            claim["lease_token"],
            lease_ttl_seconds=60,
            now=now + timedelta(seconds=5),
        )
        self.assertEqual(renewed_until, now + timedelta(seconds=65))
        with self.assertRaises(AttemptLeaseLost):
            self.repository.renew_legacy_task_execution(
                execution["id"],
                "wrong-lease-token",
                lease_ttl_seconds=60,
                now=now + timedelta(seconds=6),
            )
        with self.assertRaises(AttemptLeaseLost):
            self.repository.renew_legacy_task_execution(
                execution["id"],
                claim["lease_token"],
                lease_ttl_seconds=60,
                now=now + timedelta(seconds=66),
            )


    def test_attempt_scratch_usage_is_persisted_monotonically_and_lease_fenced(self):
        job_id = self.create_job("scratch-accounting")
        attempt_id, _number, lease_token, _expiry = self.repository.claim_attempt(
            job_id,
            "scratch-accounting",
            lease_owner="scratch-accounting-worker",
            lease_ttl_seconds=60,
        )
        stage = self.repository.get_stage_snapshot(job_id, "scratch-accounting")
        record_id = str(uuid4())
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        now = utcnow()
        with self.repository._session.begin() as session:
            session.add(WorkflowScratchOwnershipRecord(
                id=record_id,
                owner_kind="ATTEMPT",
                owner_id=attempt_id,
                attempt_id=attempt_id,
                stage_id=stage["id"],
                ingestion_id=None,
                legacy_task_execution_id=None,
                purpose="media",
                root_path=self.ingestion_scratch_root_path,
                root_device=10,
                root_inode=20,
                child_name="attempt-{}-media-test".format(attempt_id),
                child_device=10,
                child_inode=21,
                worker_id="scratch-accounting-worker",
                boot_id="boot-scratch-accounting",
                lease_identity_sha256=lease_hash,
                state="ACTIVE",
                cleanup_attempts=0,
                registered_at=now,
                updated_at=now,
            ))

        first_sample = now + timedelta(seconds=1)
        self.assertTrue(self.repository.record_attempt_scratch_usage(
            attempt_id, record_id, lease_hash, 4096, first_sample, 1000,
        ))
        second_sample = now + timedelta(seconds=2)
        self.assertTrue(self.repository.record_attempt_scratch_usage(
            attempt_id, record_id, lease_hash, 2048, second_sample, 1000,
        ))
        # A delayed sampler cannot roll the current value or high-water mark back.
        self.assertTrue(self.repository.record_attempt_scratch_usage(
            attempt_id, record_id, lease_hash, 8192,
            first_sample + timedelta(milliseconds=500), 1000,
        ))
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.current_allocated_bytes, 2048)
            self.assertEqual(record.sampled_high_water_allocated_bytes, 4096)
            self.assertEqual(record.accounting_status, "AVAILABLE")
            self.assertEqual(record.accounting_interval_ms, 1000)
            self.assertEqual(record.accounting_sampled_at, second_sample)
            self.assertIsNone(record.accounting_error_code)

        unavailable_sample = now + timedelta(seconds=3)
        self.assertTrue(self.repository.record_attempt_scratch_usage(
            attempt_id, record_id, lease_hash, None,
            unavailable_sample, 1000, error_code="ScratchAccountingError",
        ))
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertIsNone(record.current_allocated_bytes)
            self.assertEqual(record.sampled_high_water_allocated_bytes, 4096)
            self.assertEqual(record.accounting_status, "UNAVAILABLE")
            self.assertEqual(record.accounting_error_code, "ScratchAccountingError")

        with self.assertRaises(AttemptLeaseLost):
            self.repository.record_attempt_scratch_usage(
                attempt_id, record_id, "f" * 64, 1,
                now + timedelta(seconds=4), 1000,
            )


    def test_attempt_scratch_cleanup_zeroes_current_and_preserves_sampled_high_water(self):
        job_id = self.create_job("scratch-cleanup-accounting")
        attempt_id, _number, lease_token, _expiry = self.repository.claim_attempt(
            job_id,
            "scratch-cleanup-accounting",
            lease_owner="scratch-cleanup-worker",
            lease_ttl_seconds=60,
        )
        stage = self.repository.get_stage_snapshot(
            job_id, "scratch-cleanup-accounting"
        )
        record_id = str(uuid4())
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        now = utcnow()
        with self.repository._session.begin() as session:
            session.add(WorkflowScratchOwnershipRecord(
                id=record_id,
                owner_kind="ATTEMPT",
                owner_id=attempt_id,
                attempt_id=attempt_id,
                stage_id=stage["id"],
                ingestion_id=None,
                legacy_task_execution_id=None,
                purpose="media",
                root_path=self.ingestion_scratch_root_path,
                root_device=10,
                root_inode=20,
                child_name="attempt-{}-media-cleanup".format(attempt_id),
                child_device=10,
                child_inode=22,
                worker_id="scratch-cleanup-worker",
                boot_id="boot-scratch-cleanup",
                lease_identity_sha256=lease_hash,
                state="ACTIVE",
                cleanup_attempts=0,
                registered_at=now,
                updated_at=now,
            ))

        self.repository.record_attempt_scratch_usage(
            attempt_id, record_id, lease_hash, 8192,
            now + timedelta(seconds=1), 1000,
        )
        self.assertTrue(self.repository.mark_attempt_scratch_cleanup(
            attempt_id, record_id, lease_hash, "CLEANED"
        ))
        with self.repository._session() as session:
            record = session.get(WorkflowScratchOwnershipRecord, record_id)
            self.assertEqual(record.state, "CLEANED")
            self.assertEqual(record.current_allocated_bytes, 0)
            self.assertEqual(record.sampled_high_water_allocated_bytes, 8192)
            self.assertEqual(record.accounting_status, "AVAILABLE")


if __name__ == "__main__":
    unittest.main()
