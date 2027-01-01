"""Persistence and idempotency tests for immutable PlanOutputs v3."""
import unittest

from video_streaming.workflows.domain import IdempotencyConflict
from video_streaming.workflows.pareto_planner import build_plan_outputs_v3
from video_streaming.workflows.repository import (
    PlanOutputsV3Record,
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


def plan_document():
    return build_plan_outputs_v3(SHOTS, 30000, PROFILES, IMAGE, COSTS, now_unix=1900000001)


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

    def test_accepted_document_is_immutable_at_the_orm_boundary(self):
        saved = self.persist()
        with self.assertRaises(ValueError):
            with self.repository._session.begin() as session:
                record = session.get(PlanOutputsV3Record, saved["id"])
                record.document_json = {"tampered": True}


if __name__ == "__main__":
    unittest.main()
