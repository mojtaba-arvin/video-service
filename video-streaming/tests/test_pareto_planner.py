"""Deterministic contract tests for the provider's per-shot Pareto planner."""
import unittest
from copy import deepcopy
from pathlib import Path

from video_streaming.workflows.pareto_planner import (
    PlanOutputsError,
    _digest,
    build_plan_outputs_v3 as _build_plan_outputs_v3,
    validate_plan_outputs_v3,
    validate_shots,
)


IMAGE = "sha256:" + ("a" * 64)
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


NOW = 1900000001


def build_plan_outputs_v3(*args, **kwargs):
    kwargs.setdefault("now_unix", NOW)
    return _build_plan_outputs_v3(*args, **kwargs)


class ParetoPlannerTests(unittest.TestCase):
    def test_builds_exact_two_deterministic_pareto_plans(self):
        first = build_plan_outputs_v3(SHOTS, 30000, PROFILES, IMAGE, COSTS)
        second = build_plan_outputs_v3(SHOTS, 30000, PROFILES, IMAGE, COSTS)
        self.assertEqual(first, second)
        self.assertEqual(first["contract"], "provider.plan_outputs.v3")
        self.assertEqual(
            [plan["plan_type"] for plan in first["plans"]],
            ["speed_optimized", "storage_optimized"],
        )
        speed, storage = first["plans"]
        self.assertLess(
            speed["estimated_encode_cpu_seconds"],
            storage["estimated_encode_cpu_seconds"],
        )
        self.assertGreater(
            speed["estimated_output_size_bytes"],
            storage["estimated_output_size_bytes"],
        )
        self.assertEqual(len(speed["shots"]), 2)
        self.assertRegex(first["plan_digest"], r"^[0-9a-f]{64}$")
        self.assertRegex(speed["plan_id"], r"^[0-9a-f]{64}$")

    def test_unknown_price_inputs_remain_unknown_not_zero(self):
        result = build_plan_outputs_v3(
            SHOTS, 30000, PROFILES, IMAGE,
            {"version": "unpriced", "currency": "USD"},
        )
        tco = result["plans"][0]["tco"]
        self.assertIsNone(tco["encode_compute_cost"])
        self.assertIsNone(tco["storage_cost_per_month"])
        self.assertIsNone(tco["cdn_cost_per_1k_views"])
        self.assertIsNone(tco["total_cost_first_month_per_1k_views"])
        self.assertIn("cpu_cost_per_second", tco["unknown_components"])
        self.assertIn("accelerator_price_card", tco["unknown_components"])
        self.assertIn("storage_cost_per_gb_month", tco["unknown_components"])
        self.assertIn("cdn_egress_cost_per_gb", tco["unknown_components"])

    def test_hardware_accelerator_cost_is_never_misreported_as_cpu_cost(self):
        result = build_plan_outputs_v3(SHOTS, 30000, PROFILES, IMAGE, COSTS)
        speed, storage = result["plans"]
        self.assertEqual(speed["execution_path"], "hardware")
        self.assertIsNone(speed["tco"]["encode_compute_cost"])
        self.assertIn("accelerator_price_card", speed["tco"]["unknown_components"])
        self.assertIsNotNone(speed["tco"]["cpu_compute_cost"])
        self.assertIsNone(speed["tco"]["gpu_compute_cost"])
        self.assertIsNone(speed["tco"]["estimated_accelerator_seconds"])
        self.assertEqual(storage["execution_path"], "software")
        self.assertIsNotNone(storage["tco"]["encode_compute_cost"])
        self.assertEqual(
            storage["tco"]["encode_compute_cost"],
            storage["tco"]["cpu_compute_cost"],
        )
        self.assertIsNone(storage["tco"]["gpu_compute_cost"])
        self.assertNotIn("accelerator_cost_not_modeled", storage["tco"]["unknown_components"])

    def test_measured_accelerator_pricing_uses_matching_price_card_and_evidence(self):
        hardware = {
            **PROFILES[0],
            "hardware_class": "nvidia-l4",
            "gpu_seconds_per_minute": 30,
            "hardware_evidence_id": "d" * 64,
            "price_card_version": "gpu-card-2026-12",
        }
        costs = {
            **COSTS,
            "accelerator_price_card": {
                "version": "gpu-card-2026-12",
                "currency": "USD",
                "hardware_class": "nvidia-l4",
                "gpu_cost_per_second": "0.001",
            },
        }
        result = build_plan_outputs_v3(
            SHOTS, 30000, [hardware, PROFILES[1]], IMAGE, costs,
        )
        tco = result["plans"][0]["tco"]
        self.assertEqual(tco["hardware_class"], "nvidia-l4")
        self.assertEqual(tco["accelerator_price_card_version"], "gpu-card-2026-12")
        self.assertEqual(tco["accelerator_evidence_id"], "d" * 64)
        self.assertEqual(tco["measured_gpu_seconds_per_minute"], 30.0)
        self.assertEqual(tco["estimated_accelerator_seconds"], 15.0)
        self.assertAlmostEqual(tco["gpu_compute_cost"], 0.015)
        self.assertIsNotNone(tco["cpu_compute_cost"])
        self.assertAlmostEqual(
            tco["encode_compute_cost"],
            tco["cpu_compute_cost"] + tco["gpu_compute_cost"],
        )
        self.assertIsNotNone(tco["total_cost_first_month_per_1k_views"])

    def test_accelerator_price_card_rejects_mismatched_hardware_and_stale_version(self):
        hardware = {
            **PROFILES[0],
            "hardware_class": "nvidia-l4",
            "gpu_seconds_per_minute": 30,
            "hardware_evidence_id": "d" * 64,
            "price_card_version": "gpu-card-2026-12",
        }
        base_card = {
            "version": "gpu-card-2026-12",
            "currency": "USD",
            "hardware_class": "nvidia-l4",
            "gpu_cost_per_second": "0.001",
        }
        with self.assertRaisesRegex(PlanOutputsError, "hardware class"):
            build_plan_outputs_v3(
                SHOTS, 30000, [hardware, PROFILES[1]], IMAGE,
                {**COSTS, "accelerator_price_card": {
                    **base_card, "hardware_class": "nvidia-a10",
                }},
            )
        with self.assertRaisesRegex(PlanOutputsError, "stale"):
            build_plan_outputs_v3(
                SHOTS, 30000, [
                    {**hardware, "price_card_version": "gpu-card-2026-11"},
                    PROFILES[1],
                ], IMAGE, {**COSTS, "accelerator_price_card": base_card},
            )

    def test_speed_profile_falls_back_to_verified_hevc_only(self):
        profiles = [PROFILES[1], {
            **PROFILES[0],
            "encoder": "hevc_nvenc",
            "codec_family": "hevc",
            "profile_id": "hevc-nvenc-1080p",
            "encoder_version": "hevc-nvenc-12.4",
        }]
        result = build_plan_outputs_v3(SHOTS, 30000, profiles, IMAGE, COSTS)
        self.assertEqual(result["plans"][0]["encoder"], "hevc_nvenc")

    def test_missing_storage_av1_profile_fails_closed(self):
        with self.assertRaisesRegex(PlanOutputsError, "libsvtav1"):
            build_plan_outputs_v3(SHOTS, 30000, [PROFILES[0]], IMAGE, COSTS)

    def test_stale_wrong_image_or_disabled_profile_is_rejected(self):
        for mutation in (
            {"image_identity": "sha256:" + ("d" * 64)},
            {"enabled": False},
            {"status": "unprobed"},
        ):
            profiles = [{**profile, **mutation} for profile in PROFILES]
            with self.assertRaises(PlanOutputsError):
                build_plan_outputs_v3(SHOTS, 30000, profiles, IMAGE, COSTS)

    def test_expired_or_future_smoke_evidence_is_rejected(self):
        expired = [
            {**profile, "smoke_evidence_expires_at_unix": 1900000000}
            for profile in PROFILES
        ]
        future_dated = [
            {**profile, "smoke_evidence_created_at_unix": 1900000002}
            for profile in PROFILES
        ]
        with self.assertRaises(PlanOutputsError):
            build_plan_outputs_v3(
                SHOTS, 30000, expired, IMAGE, COSTS, now_unix=1900000001,
            )
        with self.assertRaises(PlanOutputsError):
            build_plan_outputs_v3(
                SHOTS, 30000, future_dated, IMAGE, COSTS, now_unix=1900000001,
            )

    def test_verified_profile_requires_exact_smoke_toolchain_and_path_evidence(self):
        mutations = (
            {"smoke_evidence_sha256": "invalid"},
            {"smoke_test_id": ""},
            {"ffmpeg_version": ""},
            {"encoder_version": ""},
            {"pixel_format": "yuv420p10le"},
            {"pixel_format": ["yuv420p"]},
            {"packaging": "unknown"},
            {"smoke_evidence_expires_at_unix": 1900007200},
        )
        for mutation in mutations:
            profiles = [{**profile, **mutation} for profile in PROFILES]
            with self.assertRaises(PlanOutputsError):
                build_plan_outputs_v3(SHOTS, 30000, profiles, IMAGE, COSTS)

    def test_hardware_profile_requires_exact_device_runtime_identity(self):
        for field in ("hardware_class", "device_identity", "driver_version", "runtime_version"):
            profiles = [{**PROFILES[0]}, {**PROFILES[1]}]
            profiles[0].pop(field)
            with self.assertRaises(PlanOutputsError):
                build_plan_outputs_v3(SHOTS, 30000, profiles, IMAGE, COSTS)

    def test_shots_must_be_contiguous_and_cover_source(self):
        with self.assertRaisesRegex(PlanOutputsError, "contiguous"):
            validate_shots([
                {"start_ms": 0, "end_ms": 10000, "complexity_score": 0.5},
                {"start_ms": 11000, "end_ms": 30000, "complexity_score": 0.5},
            ], 30000)
        with self.assertRaisesRegex(PlanOutputsError, "cover"):
            validate_shots([
                {"start_ms": 0, "end_ms": 10000, "complexity_score": 0.5},
            ], 30000)


    def test_schema_copy_and_immutable_digests_are_verified(self):
        root_schema = (
            Path(__file__).resolve().parents[1]
            / "schemas"
            / "provider-plan-outputs-v3.schema.json"
        )
        packaged_schema = (
            Path(__file__).resolve().parents[1]
            / "video_streaming"
            / "workflows"
            / "provider-plan-outputs-v3.schema.json"
        )
        self.assertEqual(root_schema.read_bytes(), packaged_schema.read_bytes())

        result = build_plan_outputs_v3(SHOTS, 30000, PROFILES, IMAGE, COSTS)
        self.assertEqual(validate_plan_outputs_v3(result), result)
        tampered = dict(result)
        tampered["plans"] = list(result["plans"])
        tampered["plans"][0] = dict(result["plans"][0], encoder="libx264")
        with self.assertRaisesRegex(PlanOutputsError, "schema|digest|plan ID"):
            validate_plan_outputs_v3(tampered)

    def test_profile_evidence_is_part_of_plan_digest_and_rechecked_at_admission(self):
        document = build_plan_outputs_v3(SHOTS, 30000, PROFILES, IMAGE, COSTS)
        self.assertEqual(validate_plan_outputs_v3(document, now_unix=NOW), document)
        for plan in document["plans"]:
            self.assertEqual(
                plan["profile_evidence"]["smoke_test_id"],
                plan["profile_evidence_id"],
            )
            self.assertEqual(
                plan["profile_evidence"]["image_identity"],
                plan["image_identity"],
            )
            self.assertEqual(
                len(plan["profile_evidence"]["smoke_evidence_sha256"]), 64
            )

        def refresh_digests(value):
            for item in value["plans"]:
                item.pop("plan_id")
                item["plan_id"] = _digest(item)
            value.pop("plan_digest")
            value["plan_digest"] = _digest(value)

        expired = deepcopy(document)
        expired["plans"][0]["profile_evidence"]["expires_at_unix"] = NOW
        refresh_digests(expired)
        with self.assertRaisesRegex(PlanOutputsError, "expired"):
            validate_plan_outputs_v3(expired, now_unix=NOW)

        future_dated = deepcopy(document)
        future_dated["plans"][0]["profile_evidence"]["created_at_unix"] = NOW + 1
        future_dated["plans"][0]["profile_evidence"]["expires_at_unix"] = NOW + 3601
        refresh_digests(future_dated)
        with self.assertRaisesRegex(PlanOutputsError, "future-dated"):
            validate_plan_outputs_v3(future_dated, now_unix=NOW)

    def test_invalid_complexity_and_non_finite_costs_fail_closed(self):
        with self.assertRaises(PlanOutputsError):
            validate_shots([
                {"start_ms": 0, "end_ms": 1000, "complexity_score": 1.1},
            ], 1000)
        costs = dict(COSTS, cpu_cost_per_second="NaN")
        with self.assertRaises(PlanOutputsError):
            build_plan_outputs_v3(SHOTS, 30000, PROFILES, IMAGE, costs)


if __name__ == "__main__":
    unittest.main()
