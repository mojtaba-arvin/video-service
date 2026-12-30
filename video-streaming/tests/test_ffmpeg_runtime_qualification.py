"""Unit tests for FFmpeg runtime inventory parsing."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

from qualify_ffmpeg_runtime import installed_apk_package_version, listed_capabilities


class TestFfmpegRuntimeQualification(unittest.TestCase):
    def test_lists_compiled_encoders_without_treating_headers_as_capabilities(self):
        output = """Encoders:
 V..... = Video
 V....D libx264              H.264 / AVC
 V..... h264_nvenc           NVIDIA NVENC H.264
 A..... aac                  AAC
 """
        self.assertEqual(
            listed_capabilities(output),
            ["aac", "h264_nvenc", "libx264"],
        )

    def test_reads_exact_package_version_from_alpine_database(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "installed"
            database.write_text(
                "P:busybox\nV:1.36.1-r2\n\nP:ffmpeg\nV:6.1.2-r2\n",
                encoding="utf-8",
            )
            self.assertEqual(installed_apk_package_version("ffmpeg", database), "6.1.2-r2")

    def test_missing_package_is_rejected(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "installed"
            database.write_text("P:busybox\nV:1.36.1-r2\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                installed_apk_package_version("ffmpeg", database)

    def test_empty_inventory_is_empty(self):
        self.assertEqual(listed_capabilities("Encoders:\n"), [])


    def test_python_alpine_base_image_digest_is_pinned_across_build_paths(self):
        base_ref = (
            "python:3.12.11-alpine3.22@sha256:"
            "efcdfa6a6b2fd2afb9c7dfa9a5b288a6f68338b5cfdebe6b637d986067d85757"
        )
        expected_digest = (
            'expected_digest="sha256:'
            'efcdfa6a6b2fd2afb9c7dfa9a5b288a6f68338b5cfdebe6b637d986067d85757"'
        )
        dockerfile = (
            REPOSITORY_ROOT / ".docker-compose/video-streaming/Dockerfile"
        ).read_text(encoding="utf-8")
        workflow = (
            REPOSITORY_ROOT / ".github/workflows/ci.yml"
        ).read_text(encoding="utf-8")
        release = (
            REPOSITORY_ROOT / ".github/workflows/product-release.yml"
        ).read_text(encoding="utf-8")
        runtime_doc = (
            REPOSITORY_ROOT / "docs/operations/ffmpeg-runtime-qualification.md"
        ).read_text(encoding="utf-8")

        self.assertIn(f"ARG PYTHON_BASE_IMAGE={base_ref}", dockerfile)
        self.assertIn(f'--build-arg "PYTHON_BASE_IMAGE={base_ref}"', release)
        self.assertEqual(workflow.count(expected_digest), 2)
        self.assertEqual(
            workflow.count('test "$resolved_digest" = "$expected_digest"'),
            3,
        )
        self.assertIn(f"`{base_ref}`", runtime_doc)

        worker_base_ref = (
            "python:3.12-alpine3.25@sha256:"
            "fbf2c61c22a913e496b04e7cba07834d2b927f92970b5d2b68fdb1f648773474"
        )
        worker_expected_digest = (
            'expected_digest="sha256:'
            'fbf2c61c22a913e496b04e7cba07834d2b927f92970b5d2b68fdb1f648773474"'
        )
        worker_dockerfile = (
            REPOSITORY_ROOT
            / ".docker-compose/video-streaming/Dockerfile.ffmpeg7"
        ).read_text(encoding="utf-8")
        self.assertIn(f"ARG PYTHON_BASE_IMAGE={worker_base_ref}", worker_dockerfile)
        self.assertIn(f'base_ref="{worker_base_ref}"', workflow)
        self.assertIn(worker_expected_digest, workflow)
    def test_comparator_rejects_missing_current_source_revision(self):
        from compare_ffmpeg_runtime_qualification import compare

        manifest = {
            "schema_version": 1,
            "runtime": {},
            "packages": {"ffmpeg_apk": "ffmpeg-6.1.2-r2"},
            "build_configuration": {},
            "encoders": [],
            "decoders": [],
            "compiled_hardware_encoder_candidates": [],
            "hardware_runtime_validation": {},
        }
        baseline = {"base_image_digest": "sha256:" + "a" * 64, "source_revision": "b" * 40, "image_size_bytes": 100, "build_duration_seconds": 10}
        current = {"base_image_digest": "sha256:" + "a" * 64, "source_revision": None, "image_size_bytes": 100, "build_duration_seconds": 10}
        rebuild = {"base_image_digest": "sha256:" + "a" * 64, "source_revision": None, "image_size_bytes": 100, "build_duration_seconds": 10}
        with self.assertRaisesRegex(ValueError, "current source revision is missing"):
            compare(manifest, baseline, manifest, current, manifest, rebuild)

    def test_comparator_rejects_malformed_base_image_digest(self):
        from compare_ffmpeg_runtime_qualification import compare

        manifest = {
            "schema_version": 1,
            "runtime": {},
            "packages": {"ffmpeg_apk": "ffmpeg-6.1.2-r2"},
            "build_configuration": {},
            "encoders": [],
            "decoders": [],
            "compiled_hardware_encoder_candidates": [],
            "hardware_runtime_validation": {},
        }
        baseline = {"base_image_digest": "not-a-digest", "source_revision": "baseline", "image_size_bytes": 100, "build_duration_seconds": 10}
        current = {"base_image_digest": "not-a-digest", "source_revision": "current", "image_size_bytes": 100, "build_duration_seconds": 10}
        rebuild = {"base_image_digest": "not-a-digest", "source_revision": "current", "image_size_bytes": 100, "build_duration_seconds": 10}
        with self.assertRaisesRegex(ValueError, "must be OCI sha256 digests"):
            compare(manifest, baseline, manifest, current, manifest, rebuild)


if __name__ == "__main__":
    unittest.main()
