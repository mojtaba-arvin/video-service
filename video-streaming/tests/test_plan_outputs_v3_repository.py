"""Persistence and idempotency tests for immutable PlanOutputs v3."""
import unittest
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select

from video_streaming.security import RequestPrincipal, AuthorizationError
from video_streaming.workflows.domain import IdempotencyConflict
from video_streaming.workflows.pareto_planner import PlanOutputsError, build_plan_outputs_v3
from video_streaming.workflows.execution_plan import execution_plan_sha256
from video_streaming.workflows.repository import (
    ArtifactRecord,
    AttemptRecord,
    CapacityReservationRecord,
    JobRecord,
    OutboxRecord,
    PlanOutputsV3Record,
    StageRecord,
    WorkflowRecord,
    WorkflowRepository,
)


IMAGE = "sha256:" + ("a" * 64)
SOURCE = "f" * 64
REQUEST = "e" * 64
PROFILES = [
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
        "image_identity": IMAGE,
        "smoke_test_id": "b" * 64,
        "smoke_evidence_sha256": "d" * 64,
        "smoke_evidence_created_at_unix": 1900000000,
        "smoke_evidence_expires_at_unix": 1900003600,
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
        "image_identity": IMAGE,
        "smoke_test_id": "c" * 64,
        "smoke_evidence_sha256": "e" * 64,
        "smoke_evidence_created_at_unix": 1900000000,
        "smoke_evidence_expires_at_unix": 1900003600,
        "ffmpeg_version": "7.1.1",
        "encoder_version": "libsvtav1-2.3.0",
        "pixel_format": "yuv420p",
        "bit_depth": 8,
        "chroma": "4:2:0",
        "packaging": "hls",
    },
]
SHOTS = [
    {"start_ms": 0, "end_ms": 10000, "complexity_score": 0.2},
    {"start_ms": 10000, "end_ms": 30000, "complexity_score": 0.9},
]
COSTS = {
    "version": "price-card-2026-12",
    "currency": "USD",
    "cpu_cost_per_second": "0.00005",
    "storage_cost_per_gb_month": "0.023",
    "cdn_egress_cost_per_gb": "0.08",
}


TEST_NOW = int(time.time())


def plan_document():
    profiles = deepcopy(PROFILES)
    for profile in profiles:
        profile["smoke_evidence_created_at_unix"] = TEST_NOW - 1
        profile["smoke_evidence_expires_at_unix"] = TEST_NOW + 3599
    return build_plan_outputs_v3(
        SHOTS, 30000, profiles, IMAGE, COSTS, now_unix=TEST_NOW
    )


def owner(tenant_id):
    return RequestPrincipal(
        issuer="https://issuer.example.test/",
        subject="plan-output-v3-test",
        tenant_id=tenant_id,
        scopes=frozenset({"video.jobs:create", "video.jobs:read"}),
        roles=frozenset(),
        authentication_method="bearer",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )


def execution_plan(job_id):
    return {
        "schema_version": 1,
        "workflow_name": "video.vod",
        "workflow_version": "plan-outputs-v3-test",
        "job_id": job_id,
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


class TestPlanOutputsV3Repository(unittest.TestCase):
    def setUp(self):
        self.repository = WorkflowRepository("sqlite://", create_schema=True)

    def tearDown(self):
        self.repository.close()

    def persist(self, **overrides):
        args = {
            "tenant_id": "tenant-a",
            "source_ref_sha256": SOURCE,
            "request_key": "request-001",
            "request_hash": REQUEST,
            "document": plan_document(),
        }
        args.update(overrides)
        return self.repository.persist_plan_outputs_v3(**args)

    def assert_no_job_side_effects(self, job_id):
        with self.repository._session() as session:
            self.assertIsNone(session.get(JobRecord, job_id))
            self.assertEqual(
                session.query(WorkflowRecord).filter_by(job_id=job_id).count(), 0
            )
            self.assertEqual(
                session.query(OutboxRecord).filter_by(job_id=job_id).count(), 0
            )
            self.assertEqual(
                session.query(CapacityReservationRecord).filter_by(job_id=job_id).count(),
                0,
            )
            self.assertEqual(
                session.query(ArtifactRecord).filter_by(job_id=job_id).count(), 0
            )
            attempts = (
                session.query(AttemptRecord)
                .join(StageRecord, AttemptRecord.stage_id == StageRecord.id)
                .join(WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id)
                .filter(WorkflowRecord.job_id == job_id)
                .count()
            )
            self.assertEqual(attempts, 0)

    def test_planning_persistence_has_no_job_execution_or_capacity_side_effects(self):
        self.persist()
        with self.repository._session() as session:
            self.assertEqual(session.query(JobRecord).count(), 0)
            self.assertEqual(session.query(WorkflowRecord).count(), 0)
            self.assertEqual(session.query(AttemptRecord).count(), 0)
            self.assertEqual(session.query(OutboxRecord).count(), 0)
            self.assertEqual(session.query(CapacityReservationRecord).count(), 0)
            self.assertEqual(session.query(ArtifactRecord).count(), 0)

    def test_persists_and_reads_back_canonical_document_with_evidence(self):
        saved = self.persist()
        loaded = self.repository.get_plan_outputs_v3(saved["id"], "tenant-a")
        self.assertEqual(loaded["document"], saved["document"])
        self.assertEqual(loaded["plan_digest"], saved["document"]["plan_digest"])
        self.assertEqual(loaded["source_ref_sha256"], SOURCE)
        self.assertNotIn("s3://", str(loaded))
        self.assertEqual(
            [item["plan_id"] for item in loaded["profile_evidence"]],
            [plan["plan_id"] for plan in loaded["document"]["plans"]],
        )
        self.assertEqual(
            self.repository.get_plan_outputs_v3(saved["id"], "tenant-b"),
            None,
        )

    def test_profile_evidence_must_still_be_fresh_at_job_admission(self):
        saved = self.persist()
        with self.repository._session() as session:
            record = session.get(PlanOutputsV3Record, saved["id"])
            expiry = saved["document"]["plans"][0]["profile_evidence"]["expires_at_unix"]
            with self.assertRaises(PlanOutputsError):
                self.repository._plan_outputs_v3_snapshot(
                    record, now_unix=expiry
                )

    def test_same_tenant_source_and_request_replay_returns_same_record(self):
        first = self.persist()
        second = self.persist()
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["plan_digest"], second["plan_digest"])

    def test_same_request_identity_cannot_resolve_to_different_input_or_plan(self):
        self.persist()
        with self.assertRaises(IdempotencyConflict):
            self.persist(request_hash="d" * 64)

    def test_invalid_digest_or_request_identity_is_rejected(self):
        with self.assertRaises(ValueError):
            self.persist(source_ref_sha256="not-a-digest")
        with self.assertRaises(ValueError):
            self.persist(request_key="../unsafe")
        document = plan_document()
        document["plan_digest"] = "0" * 64
        with self.assertRaises(ValueError):
            self.persist(document=document)

    def test_job_admission_binds_selected_plan_to_execution_attempt_and_artifact(self):
        saved = self.persist()
        selected_plan_id = saved["document"]["plans"][0]["plan_id"]
        selection = {
            "plan_outputs_v3_id": saved["id"],
            "plan_id": selected_plan_id,
            "plan_digest": saved["plan_digest"],
        }
        job_id = str(uuid4())
        plan = execution_plan(job_id)
        created = self.repository.create_job(
            job_id=job_id,
            idempotency_key="plan-bind-" + job_id,
            request_hash="a" * 64,
            workflow_name="video.vod",
            execution_plan=plan,
            owner_principal=owner("tenant-a"),
            metadata={"provider_contract_version": "v3"},
            plan_outputs_v3_id=saved["id"],
            selected_plan_id=selected_plan_id,
            selected_plan_digest=saved["plan_digest"],
        )
        self.assertEqual(created, (job_id, True))
        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertEqual(snapshot["metadata"]["plan_selection"], selection)
        self.assertEqual(snapshot["workflow"]["plan_selection"], selection)

        expected_plan = execution_plan(job_id)
        expected_plan["plan_selection"] = selection
        with self.repository._session() as session:
            workflow = session.query(WorkflowRecord).filter_by(job_id=job_id).one()
            self.assertEqual(
                workflow.execution_plan_fingerprint,
                execution_plan_sha256(expected_plan),
            )

        attempt_id, _number, lease_token, _expires = self.repository.claim_attempt(
            job_id, "check-input", lease_owner="plan-selection-test-worker"
        )
        self.repository.mark_validated(
            job_id,
            "check-input",
            attempt_id,
            {"valid": True, "errors": []},
            lease_token=lease_token,
        )
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            artifact = session.query(ArtifactRecord).filter_by(
                job_id=job_id, artifact_type="validation_report"
            ).one()
            self.assertEqual(attempt.metrics_json["plan_selection"], selection)
            self.assertEqual(artifact.metadata_json["plan_selection"], selection)

        replay = self.repository.create_job(
            job_id=job_id,
            idempotency_key="plan-bind-" + job_id,
            request_hash="a" * 64,
            workflow_name="video.vod",
            execution_plan=execution_plan(job_id),
            owner_principal=owner("tenant-a"),
            metadata={"provider_contract_version": "v3"},
            plan_outputs_v3_id=saved["id"],
            selected_plan_id=selected_plan_id,
            selected_plan_digest=saved["plan_digest"],
        )
        self.assertEqual(replay, (job_id, False))

        with self.assertRaises(IdempotencyConflict):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="plan-bind-" + job_id,
                request_hash="a" * 64,
                workflow_name="video.vod",
                execution_plan=execution_plan(job_id),
                owner_principal=owner("tenant-a"),
                plan_outputs_v3_id=saved["id"],
                selected_plan_id=saved["document"]["plans"][1]["plan_id"],
                selected_plan_digest=saved["plan_digest"],
            )

    def test_job_admission_rejects_cross_tenant_and_unlisted_plan(self):
        saved = self.persist()
        job_id = str(uuid4())
        with self.assertRaises(AuthorizationError):
            self.repository.create_job(
                job_id=job_id,
                idempotency_key="plan-bind-cross-tenant-" + job_id,
                request_hash="a" * 64,
                workflow_name="video.vod",
                execution_plan=execution_plan(job_id),
                owner_principal=owner("tenant-b"),
                plan_outputs_v3_id=saved["id"],
                selected_plan_id=saved["document"]["plans"][0]["plan_id"],
                selected_plan_digest=saved["plan_digest"],
            )
        self.assertIsNone(self.repository.get_job_snapshot(job_id))
        self.assert_no_job_side_effects(job_id)

        with self.assertRaises(IdempotencyConflict):
            self.repository.create_job(
                job_id=job_id,
                idempotency_key="plan-bind-unlisted-" + job_id,
                request_hash="b" * 64,
                workflow_name="video.vod",
                execution_plan=execution_plan(job_id),
                owner_principal=owner("tenant-a"),
                plan_outputs_v3_id=saved["id"],
                selected_plan_id="not-in-this-document",
                selected_plan_digest=saved["plan_digest"],
            )
        self.assertIsNone(self.repository.get_job_snapshot(job_id))
        self.assert_no_job_side_effects(job_id)

    def test_scene_analysis_artifact_stage_and_attempt_must_belong_to_job(self):
        tenant_id = "scene-artifact-" + uuid4().hex
        principal = RequestPrincipal(
            issuer="https://issuer.example.test/",
            subject="scene-artifact-test",
            tenant_id=tenant_id,
            scopes=frozenset({"video.jobs:create", "video.jobs:write", "video.jobs:read"}),
            roles=frozenset(),
            authentication_method="test",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        job_a = str(uuid4())
        job_b = str(uuid4())
        for job_id in (job_a, job_b):
            self.repository.create_job(
                job_id=job_id,
                idempotency_key="scene-" + uuid4().hex,
                request_hash=uuid4().hex + uuid4().hex,
                execution_plan=execution_plan(job_id),
                owner_principal=principal,
            )
        with self.repository._session() as session:
            stages = session.execute(
                select(StageRecord).join(
                    WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id
                ).where(WorkflowRecord.job_id.in_([job_a, job_b]))
            ).scalars().all()
            stage_by_job = {}
            for stage in stages:
                workflow = session.get(WorkflowRecord, stage.workflow_id)
                stage_by_job[workflow.job_id] = stage
            stage_a = stage_by_job[job_a]
            stage_b = stage_by_job[job_b]
        attempt_b_id = str(uuid4())
        with self.repository._session.begin() as session:
            session.add(AttemptRecord(
                id=attempt_b_id,
                stage_id=stage_b.id,
                attempt_number=1,
            ))

        self.repository.get_plan_outputs_v3_source_asset = lambda *args: {
            "tenant_id": tenant_id,
            "source_ref_sha256": SOURCE,
        }
        validated = SimpleNamespace(to_dict=lambda: {"schema_version": 1})
        with patch(
            "video_streaming.ffmpeg.scene_detection.validate_scene_analysis_result",
            return_value=validated,
        ):
            with self.assertRaises(AuthorizationError):
                self.repository.record_scene_analysis_artifact(
                    job_a, "project-1", "asset-1", {}, principal, IMAGE,
                    stage_id=stage_b.id,
                )
            with self.assertRaises(AuthorizationError):
                self.repository.record_scene_analysis_artifact(
                    job_a, "project-1", "asset-1", {}, principal, IMAGE,
                    attempt_id=attempt_b_id,
                )
            accepted = self.repository.record_scene_analysis_artifact(
                job_a, "project-1", "asset-1", {}, principal, IMAGE,
                stage_id=stage_a.id,
            )
        self.assertTrue(accepted["created"])

    def test_plan_selection_cannot_be_forged_or_partially_supplied(self):
        job_id = str(uuid4())
        plan = execution_plan(job_id)
        plan["plan_selection"] = {
            "plan_outputs_v3_id": str(uuid4()),
            "plan_id": "f" * 64,
            "plan_digest": "e" * 64,
        }
        with self.assertRaises(ValueError):
            self.repository.create_job(
                job_id=job_id,
                idempotency_key="plan-bind-forged-" + job_id,
                request_hash="c" * 64,
                workflow_name="video.vod",
                execution_plan=plan,
            )
        with self.assertRaises(ValueError):
            self.repository.create_job(
                job_id=job_id,
                idempotency_key="plan-bind-partial-" + job_id,
                request_hash="c" * 64,
                workflow_name="video.vod",
                execution_plan=execution_plan(job_id),
                owner_principal=owner("tenant-a"),
                plan_outputs_v3_id=str(uuid4()),
            )
        self.assertIsNone(self.repository.get_job_snapshot(job_id))

    def test_accepted_document_is_immutable_at_the_orm_boundary(self):
        saved = self.persist()
        with self.assertRaises(ValueError):
            with self.repository._session.begin() as session:
                record = session.get(PlanOutputsV3Record, saved["id"])
                record.document_json = {"tampered": True}


if __name__ == "__main__":
    unittest.main()
