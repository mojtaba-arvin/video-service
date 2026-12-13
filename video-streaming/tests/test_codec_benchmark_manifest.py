"""Validation tests for the licensed codec-benchmark source manifest."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.benchmark_codecs import (
    BenchmarkError,
    canonical_sha256,
    discover_environment,
    ensure_output_paths_available,
    load_manifest,
    maximum_available,
    measure_vmaf,
    probe_media,
    resource_measurement_coverage,
    resource_measurement_fields,
    sha256_file,
)


class CodecBenchmarkManifestTests(unittest.TestCase):

    def test_configuration_fingerprint_is_stable_and_sensitive(self):
        configuration = {
            "target_vmaf": 93,
            "repetitions": 3,
            "source_hashes": ["a" * 64],
        }
        first = canonical_sha256(configuration)
        reordered = canonical_sha256({
            "source_hashes": ["a" * 64],
            "repetitions": 3,
            "target_vmaf": 93,
        })
        changed = canonical_sha256(dict(configuration, target_vmaf=94))

        self.assertEqual(first, reordered)
        self.assertNotEqual(first, changed)

        environment = {"ffmpeg_version": "build-a", "cpu": "host-a"}
        changed_environment = {"ffmpeg_version": "build-b", "cpu": "host-b"}
        self.assertEqual(canonical_sha256(configuration), first)
        self.assertNotEqual(
            canonical_sha256(environment), canonical_sha256(changed_environment)
        )

    def test_benchmark_output_never_overwrites_prior_evidence(self):
        with tempfile.TemporaryDirectory(prefix="codec-benchmark-output-") as directory:
            output_dir = Path(directory)
            ensure_output_paths_available(output_dir)
            (output_dir / "measurements.jsonl").write_text(
                '{"prior":"evidence"}\n', encoding="utf-8"
            )

            with self.assertRaisesRegex(BenchmarkError, "choose a new output directory"):
                ensure_output_paths_available(output_dir)

            self.assertEqual(
                (output_dir / "measurements.jsonl").read_text(encoding="utf-8"),
                '{"prior":"evidence"}\n',
            )

    def test_maximum_available_ignores_unknown_samples_and_preserves_zero(self):
        self.assertEqual(maximum_available([None, 0, 3, None]), 3)
        self.assertEqual(maximum_available([None, 0, None]), 0)
        self.assertIsNone(maximum_available([None, None]))

    def test_resource_coverage_reflects_full_partial_and_missing_observations(self):
        coverage = resource_measurement_coverage([
            {
                "encode_wall_seconds": 1.0,
                "encode_cpu_seconds": 0.0,
                "encode_peak_memory_bytes": 100,
                "output_bytes": 200,
                "output_bitrate": None,
            },
            {
                "encode_wall_seconds": 1.2,
                "encode_cpu_seconds": None,
                "encode_peak_memory_bytes": None,
                "output_bytes": 210,
                "output_bitrate": 5000,
            },
        ])

        self.assertEqual(coverage["encode_wall_seconds"]["status"], "fully_measured")
        self.assertEqual(coverage["encode_cpu_seconds"]["status"], "partially_measured")
        self.assertEqual(coverage["encode_cpu_seconds"]["measured_observations"], 1)
        self.assertEqual(coverage["encode_peak_memory_bytes"]["status"], "partially_measured")
        self.assertEqual(coverage["output_storage_bytes"]["status"], "fully_measured")
        self.assertEqual(coverage["output_bitrate"]["status"], "partially_measured")

        unavailable = resource_measurement_coverage([
            {"encode_wall_seconds": None, "encode_cpu_seconds": None,
             "encode_peak_memory_bytes": None, "output_bytes": None,
             "output_bitrate": None}
        ])
        self.assertEqual(unavailable["output_bitrate"]["status"], "unavailable")

    def test_unmeasured_gpu_and_scratch_resources_remain_unknown(self):
        fields = resource_measurement_fields(
            cpu_seconds=None, peak_memory_bytes=1024,
            output_bytes=2048, output_bitrate=None
        )

        self.assertIsNone(fields["encode_cpu_seconds"])
        self.assertIsNone(fields["gpu_compute_seconds"])
        self.assertIsNone(fields["gpu_utilization_percent"])
        self.assertIsNone(fields["scratch_peak_bytes"])
        self.assertFalse(fields["resource_coverage"]["cpu_seconds"])
        self.assertFalse(fields["resource_coverage"]["gpu_compute_seconds"])
        self.assertFalse(fields["resource_coverage"]["output_bitrate"])
        self.assertTrue(fields["resource_coverage"]["output_storage_bytes"])
        self.assertEqual(fields["output_storage_bytes"], 2048)

    @patch("scripts.benchmark_codecs.shutil.which", return_value=None)
    @patch("scripts.benchmark_codecs.run_command")
    def test_environment_fingerprint_inputs_include_full_toolchain_registries(
        self, run_command, _which
    ):
        outputs = [
            "ffmpeg version 7.1\nlibavcodec 61.19.100\n",
            "configuration: --enable-libvmaf --enable-libx264 --enable-libdav1d\n",
            " V..... libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10\n"
            " V..... libx265 H.265 / HEVC\n"
            " V..... libsvtav1 AV1\n",
            " V..... libdav1d AV1 decoder\n",
            " ... libvmaf VMAF filter\n",
            "ffprobe version 7.1\nlibavcodec 61.19.100\n",
        ]
        run_command.side_effect = [
            Mock(stdout=output) for output in outputs
        ]

        environment = discover_environment("ffmpeg", "ffprobe", "vmaf_v0.6.1")

        self.assertEqual(environment["ffmpeg_version"], "ffmpeg version 7.1")
        self.assertEqual(
            environment["ffmpeg_version_output_sha256"],
            hashlib.sha256(outputs[0].encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            environment["ffmpeg_encoder_registry_sha256"],
            hashlib.sha256(outputs[2].encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            environment["ffmpeg_decoder_registry_sha256"],
            hashlib.sha256(outputs[3].encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            environment["ffmpeg_filter_registry_sha256"],
            hashlib.sha256(outputs[4].encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            environment["ffprobe_version_output_sha256"],
            hashlib.sha256(outputs[5].encode("utf-8")).hexdigest(),
        )

    @patch("scripts.benchmark_codecs.shutil.which", return_value=None)
    @patch("scripts.benchmark_codecs.run_command")
    def test_environment_rejects_missing_libdav1d_decoder(self, run_command, _which):
        outputs = [
            "ffmpeg version 7.1\n",
            "configuration: --enable-libvmaf --enable-libx264\n",
            " V..... libx264 H.264\n V..... libx265 HEVC\n V..... libsvtav1 AV1\n",
            " V..... av1 native AV1 decoder\n",
            " ... libvmaf VMAF filter\n",
            "ffprobe version 7.1\n",
        ]
        run_command.side_effect = [Mock(stdout=output) for output in outputs]

        with self.assertRaisesRegex(BenchmarkError, "libdav1d AV1 decoder"):
            discover_environment("ffmpeg", "ffprobe", "vmaf_v0.6.1")

    @patch("scripts.benchmark_codecs.run_command")
    def test_measure_vmaf_uses_requested_decoder_for_distorted_input(self, run_command):
        with tempfile.TemporaryDirectory(prefix="codec-vmaf-decoder-") as directory:
            output_log = Path(directory) / "vmaf.json"
            output_log.write_text(
                json.dumps({"pooled_metrics": {"vmaf": {"mean": 93.5}}}),
                encoding="utf-8",
            )

            score = measure_vmaf(
                "ffmpeg", "encoded-av1.mp4", "reference.ogv",
                "vmaf_v0.6.1", output_log, 30, distorted_decoder="libdav1d",
            )

        command = run_command.call_args.args[0]
        self.assertEqual(command[command.index("-c:v") + 1], "libdav1d")
        self.assertLess(command.index("-c:v"), command.index("-i"))
        self.assertEqual(score, 93.5)

    @patch("scripts.benchmark_codecs.run_command")
    def test_probe_media_returns_container_bitrate(self, run_command):
        run_command.return_value = Mock(stdout=json.dumps({
            "streams": [{
                "width": 1920,
                "height": 1080,
                "avg_frame_rate": "25/1",
                "codec_name": "h264",
            }],
            "format": {
                "duration": "12.0",
                "bit_rate": "4500000",
            },
        }))

        result = probe_media("ffprobe", "/tmp/reference.mp4", 30)

        self.assertEqual(result["bit_rate"], 4500000)
        self.assertEqual(result["duration_seconds"], 12.0)

    def approved_manifest(self, media, source_overrides=None):
        source = {
            "source_id": "sports-clip-01",
            "asset_type": "video",
            "source_uri": "https://example.invalid/media/source.mp4",
            "local_path": Path(media).name,
            "sha256": sha256_file(media),
            "license_spdx_id": "CC0-1.0",
            "license_url": "https://example.invalid/licenses/cc0-1.0",
            "rights_holder": "Test Fixture Only",
            "attribution": "Synthetic schema fixture; no real media is included",
            "acquired_at": "2026-01-01",
            "ci_use_allowed": True,
            "redistribution_allowed": False,
            "derivatives_allowed": False,
            "approved_by": "test-only-fixture",
            "approval_reference": "TEST-FIXTURE-NOT-A-REAL-LICENSE-GRANT",
            "duration_seconds": 10.0,
            "content_class": "sports",
        }
        source.update(source_overrides or {})
        return {
            "schema_version": 1,
            "corpus_id": "approved-codec-corpus",
            "purpose": "codec_benchmark",
            "approved_for_ci": True,
            "approved_by": "test-only-fixture",
            "approval_reference": "TEST-FIXTURE-NOT-A-REAL-LICENSE-GRANT",
            "sources": [source],
        }

    def test_manifest_resolves_sources_and_records_content_hashes(self):
        with tempfile.TemporaryDirectory(prefix="codec-benchmark-manifest-") as directory:
            root = Path(directory)
            media = root / "licensed-reference.mp4"
            media.write_bytes(b"synthetic-only-reference-bytes")
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps(self.approved_manifest(media)),
                encoding="utf-8",
            )

            manifest = load_manifest(manifest_path)
            source = manifest["sources"][0]

            self.assertEqual(manifest["dataset_id"], "approved-codec-corpus")
            self.assertEqual(manifest["corpus_id"], "approved-codec-corpus")
            self.assertEqual(manifest["approved_for_ci"], True)
            self.assertEqual(
                source["path"], str(media.resolve())
            )
            self.assertEqual(source["sha256"], sha256_file(media))
            self.assertEqual(source["content_class"], "sports")
            self.assertEqual(source["license"], "CC0-1.0")
            self.assertEqual(
                source["approval_reference"],
                "TEST-FIXTURE-NOT-A-REAL-LICENSE-GRANT",
            )

    def test_manifest_rejects_unlicensed_or_unapproved_sources(self):
        with tempfile.TemporaryDirectory(prefix="codec-benchmark-manifest-") as directory:
            root = Path(directory)
            media = root / "reference.mp4"
            media.write_bytes(b"synthetic-only-reference")
            manifest_path = root / "manifest.json"
            manifest = self.approved_manifest(
                media,
                {"license_spdx_id": "NOASSERTION"},
            )
            manifest["approved_for_ci"] = False
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(
                    BenchmarkError, "Invalid licensed corpus manifest"):
                load_manifest(manifest_path)

    def test_manifest_rejects_changed_source_hash(self):
        with tempfile.TemporaryDirectory(prefix="codec-benchmark-manifest-") as directory:
            root = Path(directory)
            media = root / "reference.mp4"
            media.write_bytes(b"synthetic-only-reference")
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps(self.approved_manifest(
                    media, {"sha256": "0" * 64}
                )),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(BenchmarkError, "SHA-256 mismatch"):
                load_manifest(manifest_path)

    def test_manifest_rejects_expired_rights_approval(self):
        with tempfile.TemporaryDirectory(prefix="codec-benchmark-manifest-") as directory:
            root = Path(directory)
            media = root / "reference.mp4"
            media.write_bytes(b"synthetic-only-reference")
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps(self.approved_manifest(
                    media, {"expires_at": "2026-01-01"}
                )),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(BenchmarkError, "approval has expired"):
                load_manifest(manifest_path)

    def test_manifest_requires_preacquired_local_media_and_never_downloads(self):
        with tempfile.TemporaryDirectory(prefix="codec-benchmark-manifest-") as directory:
            root = Path(directory)
            media = root / "reference.mp4"
            media.write_bytes(b"synthetic-only-reference")
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps(self.approved_manifest(media, {"local_path": ""})),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(BenchmarkError, "local_path must be a non-empty path when supplied"):
                load_manifest(manifest_path)


if __name__ == "__main__":
    unittest.main()
