"""Tests for explicit host-epoch fencing and cross-host admission recovery."""

import hashlib
import unittest
import uuid
from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from video_streaming.workflows.repository import (
    Base,
    JobRecord,
    WorkflowRepository,
    utcnow,
)
from video_streaming.workflows.incremental_ingestion import (
    IngestionSessionRecord,
    UploadAdmissionRequestRecord,
    UploadAdmissionTenantCursorRecord,
)
from video_streaming.workflows.upload_admission import (
    UploadAdmissionConflict,
    UploadAdmissionCoordinator,
    fence_worker,
    get_worker_fence_state,
)
from video_streaming.workflows.upload_admission_admin import _parser as upload_admission_admin_parser


class UploadAdmissionHostFencingTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(
            bind=self.engine, expire_on_commit=False, future=True
        )
        self.job_id, self.ingestion_id = self._create_job_and_ingestion()

    def tearDown(self):
        self.engine.dispose()

    def _create_job_and_ingestion(self):
        now = utcnow()
        job_id = str(uuid.uuid4())
        ingestion_id = str(uuid.uuid4())
        with self.sessions.begin() as session:
            session.add(JobRecord(
                id=job_id,
                idempotency_key=str(uuid.uuid4()),
                request_hash=hashlib.sha256(job_id.encode("utf-8")).hexdigest(),
                reference_id="host-fencing-test",
                owner_tenant_id=None,
                owner_issuer=None,
                owner_subject=None,
                state="QUEUED",
                metadata_json={},
                created_at=now,
                updated_at=now,
            ))
            session.add(IngestionSessionRecord(
                id=ingestion_id,
                job_id=job_id,
                source_name="host-fencing-test",
                chunk_size_bytes=1024,
                max_pending_chunks=8,
                state="OPEN",
                created_at=now,
                updated_at=now,
            ))
        return job_id, ingestion_id

    def _request(self, worker_id="remote-worker", boot_id="remote-boot",
                 lease_expires_at=None, state="RESERVED", last_error=None):
        now = utcnow()
        request_id = str(uuid.uuid4())
        chunk_id = str(uuid.uuid4())
        token = "reservation-token-" + request_id
        fields = {
            "id": request_id,
            "ingestion_id": self.ingestion_id,
            "job_id": self.job_id,
            "tenant_id": None,
            "tenant_key": "system",
            "chunk_id": chunk_id,
            "attempt_number": 0,
            "idempotency_key_sha256": hashlib.sha256(
                (self.ingestion_id + chunk_id + "0").encode("utf-8")
            ).hexdigest(),
            "state": state,
            "last_error": last_error,
            "attempts": 1 if state == "RESERVED" else 0,
            "available_at": now,
            "deadline_at": now + timedelta(minutes=5),
            "worker_id": worker_id if state == "RESERVED" else None,
            "boot_id": boot_id if state == "RESERVED" else None,
            "owner_fence_epoch": 0,
            "last_heartbeat_at": now - timedelta(hours=2) if state == "RESERVED" else None,
            "process_pid": 999999 if state == "RESERVED" else None,
            "process_start_ticks": 1 if state == "RESERVED" else None,
            "pid_namespace_inode": 1 if state == "RESERVED" else None,
            "lease_token_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest() if state == "RESERVED" else None,
            "lease_expires_at": lease_expires_at or now + timedelta(hours=1) if state == "RESERVED" else None,
            "generation": 1 if state == "RESERVED" else 0,
            "reserved_at": now if state == "RESERVED" else None,
            "upload_started_at": now if state == "RESERVED" else None,
            "upload_finished_at": None,
            "object_uri": "s3://video-service-test/provisional/" + request_id,
            "created_at": now,
            "updated_at": now,
        }
        with self.sessions.begin() as session:
            session.add(UploadAdmissionRequestRecord(**fields))
            if state == "QUEUED":
                session.add(UploadAdmissionTenantCursorRecord(
                    tenant_key="system",
                    last_admitted_at=None,
                    updated_at=now,
                ))
        return fields

    def _coordinator(self, worker_id, boot_id, reconcile_object=None):
        return UploadAdmissionCoordinator(
            sessions=self.sessions,
            acquire_slot=lambda tenant_id, wait=False: object(),
            release_slot=lambda slot: None,
            worker_id=worker_id,
            boot_id=boot_id,
            max_concurrent_uploads=4,
            max_concurrent_uploads_per_tenant=2,
            max_queued_uploads=20,
            max_queued_uploads_per_tenant=10,
            lease_ttl_seconds=60,
            process_identity_reader=lambda pid: {
                "pid": pid,
                "start_ticks": 2002,
                "pid_namespace_inode": 3003,
                "current_pid_namespace_inode": 3003,
            },
            reconcile_object=reconcile_object,
            reaper_batch_size=10,
        )

    def test_expired_remote_lease_and_missing_heartbeat_do_not_prove_death(self):
        row = self._request(
            lease_expires_at=utcnow() - timedelta(minutes=1)
        )
        reaper = self._coordinator(
            "reaper-worker", "reaper-boot", reconcile_object=lambda snapshot: "CLEANED"
        )

        self.assertEqual(reaper.reap_terminal(), 0)
        with self.sessions() as session:
            stored = session.get(UploadAdmissionRequestRecord, row["id"])
            self.assertEqual(stored.state, "RESERVED")
            self.assertEqual(stored.worker_id, "remote-worker")
            self.assertIsNotNone(stored.last_heartbeat_at)

    def test_only_exact_fenced_boot_can_be_reclaimed_even_before_lease_expiry(self):
        row = self._request(
            worker_id="remote-worker",
            boot_id="remote-boot-a",
            lease_expires_at=utcnow() + timedelta(hours=1),
        )
        fence_worker(
            self.sessions,
            worker_id="remote-worker",
            boot_id="remote-boot-b",
            operator_id="operator@example.test",
            reason="A different boot epoch was independently verified terminated.",
            evidence_ref="INC-582-wrong-boot",
            expected_fence_epoch=0,
        )
        reaper = self._coordinator(
            "reaper-worker", "reaper-boot", reconcile_object=lambda snapshot: "CLEANED"
        )
        self.assertEqual(reaper.reap_terminal(), 0)

        fence = fence_worker(
            self.sessions,
            worker_id="remote-worker",
            boot_id="remote-boot-a",
            operator_id="operator@example.test",
            reason="Host termination was verified from the infrastructure control plane.",
            evidence_ref="INC-582-exact-boot",
            expected_fence_epoch=1,
        )
        self.assertEqual(fence["fence_epoch"], 2)
        self.assertTrue(fence["created"])
        self.assertEqual(reaper.reap_terminal(), 1)

        with self.sessions() as session:
            stored = session.get(UploadAdmissionRequestRecord, row["id"])
            self.assertEqual(stored.state, "EXPIRED")
            self.assertIsNone(stored.worker_id)
            self.assertEqual(stored.reconciliation_result, "CLEANED")

    def test_stale_owner_cannot_renew_or_complete_after_fence(self):
        row = self._request()
        owner = self._coordinator("remote-worker", "remote-boot")
        reservation = {
            "request_id": row["id"],
            "generation": row["generation"],
            "lease_token_sha256": row["lease_token_sha256"],
        }

        with self.sessions() as session:
            heartbeat_before = session.get(
                UploadAdmissionRequestRecord, row["id"]
            ).last_heartbeat_at
        owner.renew(reservation)
        with self.sessions() as session:
            heartbeat_after = session.get(
                UploadAdmissionRequestRecord, row["id"]
            ).last_heartbeat_at
        self.assertGreaterEqual(heartbeat_after, heartbeat_before)
        state_before_fence = get_worker_fence_state(
            self.sessions, "remote-worker"
        )
        self.assertEqual(len(state_before_fence["active_reservations"]), 1)
        self.assertEqual(
            state_before_fence["active_reservations"][0]["boot_id"],
            "remote-boot",
        )
        self.assertEqual(
            state_before_fence["active_reservations"][0]["last_heartbeat_at"],
            heartbeat_after.isoformat(),
        )

        fence_worker(
            self.sessions,
            worker_id="remote-worker",
            boot_id="remote-boot",
            operator_id="operator@example.test",
            reason="Host termination independently verified.",
            evidence_ref="INC-582-stale-owner",
            expected_fence_epoch=0,
        )
        with self.assertRaises(UploadAdmissionConflict):
            owner.renew(reservation)
        with self.assertRaises(UploadAdmissionConflict):
            owner.complete(reservation)

    def test_fence_epochs_are_monotonic_idempotent_and_optimistic(self):
        first = fence_worker(
            self.sessions,
            worker_id="remote-worker",
            boot_id="boot-a",
            operator_id="operator@example.test",
            reason="Verified terminated boot A.",
            evidence_ref="INC-582-a",
            expected_fence_epoch=0,
        )
        second = fence_worker(
            self.sessions,
            worker_id="remote-worker",
            boot_id="boot-b",
            operator_id="operator@example.test",
            reason="Verified terminated boot B.",
            evidence_ref="INC-582-b",
            expected_fence_epoch=1,
        )
        replay = fence_worker(
            self.sessions,
            worker_id="remote-worker",
            boot_id="boot-b",
            operator_id="operator@example.test",
            reason="Verified terminated boot B.",
            evidence_ref="INC-582-b",
            expected_fence_epoch=0,
        )

        self.assertEqual(first["fence_epoch"], 1)
        self.assertEqual(second["fence_epoch"], 2)
        self.assertFalse(replay["created"])
        with self.assertRaises(UploadAdmissionConflict):
            fence_worker(
                self.sessions,
                worker_id="remote-worker",
                boot_id="boot-c",
                operator_id="operator@example.test",
                reason="Verified terminated boot C.",
                evidence_ref="INC-582-c",
                expected_fence_epoch=1,
            )

        state = get_worker_fence_state(self.sessions, "remote-worker")
        self.assertEqual(state["current_fence_epoch"], 2)
        self.assertEqual(len(state["fenced_boot_epochs"]), 2)
        self.assertTrue(state["heartbeat_absence_is_not_death_evidence"])
        self.assertTrue(state["remote_reclaim_requires_exact_boot_fence"])

    def test_fence_requires_operator_reason_evidence_and_known_boot(self):
        for kwargs in (
            {"operator_id": "", "reason": "verified", "evidence_ref": "INC-1", "boot_id": "boot-a"},
            {"operator_id": "operator", "reason": "", "evidence_ref": "INC-1", "boot_id": "boot-a"},
            {"operator_id": "operator", "reason": "verified", "evidence_ref": "", "boot_id": "boot-a"},
            {"operator_id": "operator", "reason": "verified", "evidence_ref": "INC-1", "boot_id": "unknown"},
        ):
            with self.assertRaises(ValueError):
                fence_worker(
                    self.sessions,
                    worker_id="remote-worker",
                    expected_fence_epoch=0,
                    **kwargs
                )

    def test_fence_worker_cli_requires_full_audit_context(self):
        args = upload_admission_admin_parser().parse_args([
            "fence-worker",
            "--worker-id", "worker-a",
            "--boot-id", "boot-a",
            "--expected-fence-epoch", "0",
            "--operator-id", "operator@example.test",
            "--reason", "Host termination independently verified.",
            "--evidence-ref", "INC-582-cli",
        ])
        self.assertEqual(args.command, "fence-worker")
        self.assertEqual(args.expected_fence_epoch, 0)
        with self.assertRaises(SystemExit):
            upload_admission_admin_parser().parse_args([
                "fence-worker",
                "--worker-id", "worker-a",
                "--boot-id", "boot-a",
                "--expected-fence-epoch", "0",
            ])

    def test_current_fenced_boot_cannot_acquire_new_reservations(self):
        row = self._request(
            worker_id="fenced-worker",
            boot_id="fenced-boot",
            state="QUEUED",
        )
        remote = self._request(
            worker_id="other-worker",
            boot_id="other-boot",
            lease_expires_at=utcnow() + timedelta(hours=1),
        )
        fence_worker(
            self.sessions,
            worker_id="other-worker",
            boot_id="other-boot",
            operator_id="operator@example.test",
            reason="Remote host termination independently verified.",
            evidence_ref="INC-582-reaper-stopped",
            expected_fence_epoch=0,
        )
        fence_worker(
            self.sessions,
            worker_id="fenced-worker",
            boot_id="fenced-boot",
            operator_id="operator@example.test",
            reason="This boot epoch was fenced before a new reservation.",
            evidence_ref="INC-582-no-new-reservations",
            expected_fence_epoch=0,
        )
        worker = self._coordinator(
            "fenced-worker",
            "fenced-boot",
            reconcile_object=lambda snapshot: "CLEANED",
        )
        with self.assertRaises(UploadAdmissionConflict):
            worker.try_reserve(row["id"])
        self.assertEqual(worker.reap_terminal(), 0)
        with self.sessions() as session:
            stored_remote = session.get(UploadAdmissionRequestRecord, remote["id"])
            self.assertEqual(stored_remote.state, "RESERVED")
            self.assertEqual(stored_remote.worker_id, "other-worker")


    def test_admission_stats_limit_counts_all_groups_for_selected_tenant(self):
        self._request(state="CANCELLED", last_error="global_queue_full")
        self._request(state="CANCELLED", last_error="tenant_queue_full")
        repository = WorkflowRepository(None, engine=self.engine)

        stats = repository.get_upload_admission_tenant_stats(limit=1)

        self.assertEqual(len(stats), 1)
        self.assertEqual(stats[0]["tenant_key"], "system")
        self.assertEqual(stats[0]["states"]["cancelled"], 2)
        self.assertEqual(
            stats[0]["rejections"],
            {
                "global_queue_full": 1,
                "tenant_queue_full": 1,
            },
        )


if __name__ == "__main__":
    unittest.main()
