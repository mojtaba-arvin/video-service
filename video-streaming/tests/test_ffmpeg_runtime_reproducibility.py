"""Tests for before/after and FFmpeg runtime reproducibility evidence."""
import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

from compare_ffmpeg_runtime_qualification import compare


BASE_IMAGE = "sha256:" + ("a" * 64)
BASELINE_REVISION = "1" * 40
CURRENT_REVISION = "2" * 40


def runtime(package="ffmpeg-6.1.2-r2"):
    return {
        "schema_version": 1,
        "runtime": {"python": "3.12.11", "alpine": "3.22.2", "architecture": "x86_64"},
        "packages": {
            "ffmpeg_apk": package,
            "ffmpeg": "ffmpeg version 6.1.2",
            "ffprobe": "ffprobe version 6.1.2",
        },
        "build_configuration": "--enable-libx264",
        "encoders": ["libx264"],
        "decoders": ["h264"],
        "compiled_hardware_encoder_candidates": [],
        "hardware_runtime_validation": "not_performed",
    }


def metrics(size, duration, revision):
    return {
        "image_size_bytes": size,
        "build_duration_seconds": duration,
        "base_image_digest": BASE_IMAGE,
        "source_revision": revision,
    }


class TestFfmpegRuntimeReproducibility(unittest.TestCase):
    def test_comparison_records_before_after_and_reproducibility(self):
        report = compare(
            runtime("ffmpeg-6.1.2-r2"),
            metrics(1000, 100, BASELINE_REVISION),
            runtime(),
            metrics(1005, 80, CURRENT_REVISION),
            runtime(),
            metrics(1000, 110, CURRENT_REVISION),
        )
        self.assertTrue(report["reproducibility"]["passed"])
        self.assertEqual(report["before_after"]["image_size_delta_bytes"], 0)
        self.assertEqual(
            report["before_after"]["no_cache_build_duration_delta_seconds"], 10
        )
        self.assertEqual(report["baseline"]["source_revision"], BASELINE_REVISION)
        self.assertEqual(
            report["current_no_cache_rebuild"]["source_revision"], CURRENT_REVISION
        )

    def test_runtime_manifest_mismatch_fails_reproducibility(self):
        rebuild = runtime()
        rebuild["encoders"] = ["libx265"]
        with self.assertRaises(ValueError):
            compare(
                runtime(), metrics(1000, 100, BASELINE_REVISION),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
                rebuild, metrics(1000, 100, CURRENT_REVISION),
            )

    def test_different_base_image_digest_fails_reproducibility(self):
        rebuild_metrics = metrics(1000, 100, CURRENT_REVISION)
        rebuild_metrics["base_image_digest"] = "sha256:" + ("b" * 64)
        with self.assertRaises(ValueError):
            compare(
                runtime(), metrics(1000, 100, BASELINE_REVISION),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
                runtime(), rebuild_metrics,
            )

    def test_rebuild_size_outside_tolerance_fails(self):
        with self.assertRaises(ValueError):
            compare(
                runtime(), metrics(1000, 100, BASELINE_REVISION),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
                runtime(), metrics(1020, 100, CURRENT_REVISION),
            )

    def test_unpinned_current_runtime_fails(self):
        with self.assertRaises(ValueError):
            compare(
                runtime(), metrics(1000, 100, BASELINE_REVISION),
                runtime("ffmpeg-7.0-r0"), metrics(1000, 100, CURRENT_REVISION),
                runtime("ffmpeg-7.0-r0"), metrics(1000, 100, CURRENT_REVISION),
            )


    def test_unsupported_runtime_manifest_schema_fails(self):
        current = runtime()
        current["schema_version"] = 2
        with self.assertRaisesRegex(
            ValueError, "current runtime manifest schema_version must be 1"
        ):
            compare(
                runtime(), metrics(1000, 100, BASELINE_REVISION),
                current, metrics(1000, 100, CURRENT_REVISION),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
            )

    def test_missing_stable_field_in_matching_manifests_fails(self):
        current = runtime()
        rebuild = runtime()
        del current["encoders"]
        del rebuild["encoders"]
        with self.assertRaisesRegex(
            ValueError,
            "current runtime manifest is missing stable fields: encoders",
        ):
            compare(
                runtime(), metrics(1000, 100, BASELINE_REVISION),
                current, metrics(1000, 100, CURRENT_REVISION),
                rebuild, metrics(1000, 100, CURRENT_REVISION),
            )

    def test_current_and_rebuild_revisions_must_match(self):
        with self.assertRaisesRegex(
            ValueError, "current and rebuild source revisions differ"
        ):
            compare(
                runtime(), metrics(1000, 100, BASELINE_REVISION),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
                runtime(), metrics(1000, 100, "3" * 40),
            )

    def test_baseline_and_current_revisions_must_differ(self):
        with self.assertRaisesRegex(
            ValueError, "baseline and current source revisions must differ"
        ):
            compare(
                runtime(), metrics(1000, 100, CURRENT_REVISION),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
            )

    def test_source_revision_must_be_a_full_commit_sha(self):
        with self.assertRaisesRegex(
            ValueError, "baseline source revision must be a full commit SHA"
        ):
            compare(
                runtime(), metrics(1000, 100, "baseline"),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
            )

    def test_missing_baseline_source_revision_fails(self):
        baseline_metrics = metrics(1000, 100, BASELINE_REVISION)
        del baseline_metrics["source_revision"]
        with self.assertRaisesRegex(
            ValueError, "baseline source revision is missing"
        ):
            compare(
                runtime(), baseline_metrics,
                runtime(), metrics(1000, 100, CURRENT_REVISION),
                runtime(), metrics(1000, 100, CURRENT_REVISION),
            )


if __name__ == "__main__":
    unittest.main()
