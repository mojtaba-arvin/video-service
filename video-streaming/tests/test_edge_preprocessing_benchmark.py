"""Unit tests for the edge preprocessing benchmark recovery contract."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPT))
import benchmark_edge_preprocessing as benchmark


class EdgePreprocessingBenchmarkTests(unittest.TestCase):
    def test_sampling_rate_respects_interval_and_frame_bound(self):
        self.assertAlmostEqual(benchmark.sampling_rate(60, 5, 8), 8 / 60)
        self.assertEqual(benchmark.sampling_rate(10, 2, 8), 0.5)

    def test_sampling_rate_rejects_invalid_policy(self):
        for values in ((0, 5, 8), (601, 5, 8), (60, 0, 8), (60, 5, 0), (60, 5, 9)):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    benchmark.sampling_rate(*values)

    def test_source_provenance_rejects_mislabelled_metadata(self):
        args = SimpleNamespace(
            source_id="sintel-trailer-1080p",
            source_url=benchmark.SOURCE_PAGE_URL,
            license=benchmark.SOURCE_LICENSE,
            attribution=benchmark.SOURCE_ATTRIBUTION,
        )
        benchmark.validate_source_provenance(args)
        args.license = "unknown"
        with self.assertRaises(benchmark.BenchmarkError):
            benchmark.validate_source_provenance(args)

    def test_source_identity_requires_the_pinned_media_digest(self):
        benchmark.validate_source_identity(benchmark.SOURCE_SHA256)
        with self.assertRaises(benchmark.BenchmarkError):
            benchmark.validate_source_identity("0" * 64)

    def test_limited_binary_wrapper_uses_real_newlines(self):
        with tempfile.TemporaryDirectory() as directory:
            wrapper = Path(directory) / "ffmpeg-wrapper"
            with mock.patch.object(benchmark.shutil, "which", return_value="/usr/bin/ffmpeg"):
                benchmark._limited_binary("ffmpeg", wrapper)
            content = wrapper.read_text(encoding="utf-8")
            self.assertTrue(content.startswith("#!/usr/bin/env python3\n"))
            self.assertNotIn("\\n", content)
            self.assertIn("resource.setrlimit(resource.RLIMIT_AS", content)

    def test_cloud_runner_metadata_does_not_claim_edge_hardware(self):
        with mock.patch.dict(
                benchmark.os.environ,
                {
                    "EDGE_HARDWARE_PILOT": "0",
                    "EDGE_PILOT_RUNNER_CLASS": "cloud-hosted-ci",
                }):
            metadata = benchmark.host_hardware_metadata()
        self.assertFalse(metadata["edge_hardware_separately_provisioned"])
        self.assertIn("logical_cpu_count", metadata)
        self.assertIn("memory_total_bytes", metadata)
        self.assertNotIn("hostname", metadata)
        self.assertNotIn("serial", metadata)
        self.assertNotIn("ip_address", metadata)

    def test_only_declared_dedicated_runner_is_labelled_as_edge_hardware(self):
        with mock.patch.dict(
                benchmark.os.environ,
                {
                    "EDGE_HARDWARE_PILOT": "1",
                    "EDGE_PILOT_RUNNER_CLASS": "dedicated-edge-hardware",
                }):
            metadata = benchmark.host_hardware_metadata()
        self.assertTrue(metadata["edge_hardware_separately_provisioned"])
        with mock.patch.dict(
                benchmark.os.environ,
                {
                    "EDGE_HARDWARE_PILOT": "1",
                    "EDGE_PILOT_RUNNER_CLASS": "cloud-hosted-ci",
                }):
            metadata = benchmark.host_hardware_metadata()
        self.assertFalse(metadata["edge_hardware_separately_provisioned"])

    def test_disconnect_falls_back_to_cloud_and_preserves_identity(self):
        calls = []

        def edge():
            calls.append("edge")
            raise benchmark.EdgeDisconnectedError("offline")

        def cloud():
            calls.append("cloud")
            return {"source_sha256": "same-source"}

        result = benchmark.run_with_cloud_fallback(edge, cloud)
        self.assertEqual(calls, ["edge", "cloud"])
        self.assertEqual(result["selected_path"], "cloud_fallback")
        self.assertEqual(result["result"]["source_sha256"], "same-source")

    def test_non_disconnect_failure_does_not_fallback(self):
        def edge():
            raise ValueError("invalid input")

        with self.assertRaises(ValueError):
            benchmark.run_with_cloud_fallback(
                edge, lambda: self.fail("unexpected cloud fallback")
            )


if __name__ == "__main__":
    unittest.main()
