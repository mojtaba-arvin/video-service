"""Deterministic contract tests for the provider's per-shot Pareto planner."""
import unittest
from pathlib import Path

from video_streaming.workflows.pareto_planner import (
    PlanOutputsError,
    build_plan_outputs_v3,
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
        self.assertEqual(len(tco["unknown_components"]), 3)

    def test_hardware_accelerator_cost_is_never_misreported_as_cpu_cost(self):
        result = build_plan_outputs_v3(SHOTS, 30000, PROFILES, IMAGE, COSTS)
        speed, storage = result["plans"]
        self.assertEqual(speed["execution_path"], "hardware")
        self.assertIsNone(speed["tco"]["encode_compute_cost"])
        self.assertIn("accelerator_cost_not_modeled", speed["tco"]["unknown_components"])
        self.assertEqual(storage["execution_path"], "software")
        self.assertIsNotNone(storage["tco"]["encode_compute_cost"])
        self.assertNotIn("accelerator_cost_not_modeled", storage["tco"]["unknown_components"])

    def test_speed_profile_falls_back_to_verified_hevc_only(self):
        profiles = [PROFILES[1], {
            **PROFILES[0],
            "encoder": "hevc_nvenc",
            "codec_family": "hevc",
            "profile_id": "hevc-nvenc-1080p",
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
