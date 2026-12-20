"""Tests for the incremental-ingestion benchmark evidence gate."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.benchmark_incremental_ingestion import (
    BenchmarkError,
    PeakRssSampler,
    _current_rss_bytes,
    accept_chunk_with_backpressure,
    canonical_sha256,
    load_manifest,
    summarize,
    _summary,
    _safe_endpoint_identity,
)
from video_streaming.workflows.incremental_ingestion import IngestionBackpressure


class IncrementalIngestionBenchmarkTests(unittest.TestCase):

    def _load_manifest(self, manifest_path):
        with patch(
            "tools.benchmark_incremental_ingestion.probe_media_metadata",
            return_value={"container_names": ["synthetic"], "duration_seconds": 1.0},
        ):
            return load_manifest(manifest_path)

    def _manifest(self, root, source_path, overrides=None, corpus_overrides=None):
        source = {
            "source_id": "vod-source-01",
            "source_uri": "https://example.invalid/media/source.bin",
            "local_path": source_path.name,
            "sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
            "source_length_bytes": len(source_path.read_bytes()),
            "expected_segment_count": 1,
            "expected_metadata": {"duration_seconds": 1.0, "container": "synthetic"},
            "license_spdx_id": "CC0-1.0",
            "license_url": "https://example.invalid/licenses/cc0-1.0",
            "rights_holder": "Synthetic test fixture",
            "attribution": "Synthetic bytes used only to test manifest validation",
            "approved_by": "test-only",
            "approval_reference": "https://example.invalid/approvals/test-only",
            "ci_use_allowed": True,
            "processing_allowed": True,
            "storage_use_allowed": True,
            "derivatives_allowed": True,
            "content_class": "synthetic-test",
            "acquired_at": "2026-01-01",
        }
        source.update(overrides or {})
        manifest = {
            "schema_version": 1,
            "corpus_id": "ingestion-benchmark-test-corpus",
            "purpose": "incremental_ingestion_benchmark",
            "approved_for_benchmark": True,
            "approved_by": "test-only",
            "approval_reference": "https://example.invalid/approvals/test-corpus",
            "sources": [source],
        }
        manifest.update(corpus_overrides or {})
        path = root / "manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return path

    def test_manifest_verifies_preacquired_bytes_and_rights(self):
        with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-manifest-") as directory:
            root = Path(directory)
            media = root / "source.bin"
            media.write_bytes(b"synthetic-only-ingestion-fixture")
            manifest_path = self._manifest(root, media)

            manifest, sources, manifest_sha = self._load_manifest(manifest_path)

            self.assertEqual(manifest["corpus_id"], "ingestion-benchmark-test-corpus")
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0]["path"], str(media.resolve()))
            self.assertEqual(sources[0]["sha256"], hashlib.sha256(media.read_bytes()).hexdigest())
            self.assertEqual(sources[0]["size_bytes"], len(media.read_bytes()))
            self.assertEqual(sources[0]["source_length_bytes"], len(media.read_bytes()))
            self.assertEqual(sources[0]["expected_segment_count"], 1)
            self.assertEqual(sources[0]["expected_metadata"]["container"], "synthetic")
            self.assertEqual(len(manifest_sha), 64)

    def test_manifest_fails_closed_without_benchmark_approval(self):
        with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-manifest-") as directory:
            root = Path(directory)
            media = root / "source.bin"
            media.write_bytes(b"synthetic-only")
            manifest_path = self._manifest(
                root, media, corpus_overrides={"approved_for_benchmark": False},
            )

            with self.assertRaisesRegex(BenchmarkError, "not approved"):
                self._load_manifest(manifest_path)

    def test_manifest_requires_processing_storage_and_derivative_rights(self):
        for field in ("ci_use_allowed", "processing_allowed", "storage_use_allowed", "derivatives_allowed"):
            with self.subTest(field=field):
                with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-rights-") as directory:
                    root = Path(directory)
                    media = root / "source.bin"
                    media.write_bytes(b"synthetic-only")
                    manifest_path = self._manifest(root, media, {field: False})

                    with self.assertRaisesRegex(BenchmarkError, "permission is not approved"):
                        self._load_manifest(manifest_path)

    def test_manifest_rejects_declared_source_length_mismatch(self):
        with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-length-") as directory:
            root = Path(directory)
            media = root / "source.bin"
            media.write_bytes(b"synthetic-only")
            manifest_path = self._manifest(root, media, {"source_length_bytes": 1})

            with self.assertRaisesRegex(BenchmarkError, "source_length_bytes must match"):
                self._load_manifest(manifest_path)

    def test_manifest_requires_expected_segment_count_and_metadata(self):
        with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-metadata-") as directory:
            root = Path(directory)
            media = root / "source.bin"
            media.write_bytes(b"synthetic-only")
            manifest_path = self._manifest(root, media, {"expected_segment_count": None})

            with self.assertRaisesRegex(BenchmarkError, "expected_segment_count"):
                self._load_manifest(manifest_path)

            manifest_path = self._manifest(root, media, {"expected_metadata": {}})
            with self.assertRaisesRegex(BenchmarkError, "non-empty expected_metadata"):
                self._load_manifest(manifest_path)

    def test_manifest_rejects_media_metadata_mismatch(self):
        with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-media-metadata-") as directory:
            root = Path(directory)
            media = root / "source.bin"
            media.write_bytes(b"synthetic-only")
            manifest_path = self._manifest(root, media, {
                "expected_metadata": {"container": "mp4", "duration_seconds": 30.0},
            })

            with patch(
                "tools.benchmark_incremental_ingestion.probe_media_metadata",
                return_value={"container_names": ["matroska"], "duration_seconds": 30.0},
            ):
                with self.assertRaisesRegex(BenchmarkError, "container metadata mismatch"):
                    load_manifest(manifest_path)

            with patch(
                "tools.benchmark_incremental_ingestion.probe_media_metadata",
                return_value={"container_names": ["mp4"], "duration_seconds": 12.0},
            ):
                with self.assertRaisesRegex(BenchmarkError, "duration metadata mismatch"):
                    load_manifest(manifest_path)

    def test_manifest_rejects_source_hash_mismatch(self):
        with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-hash-") as directory:
            root = Path(directory)
            media = root / "source.bin"
            media.write_bytes(b"synthetic-only")
            manifest_path = self._manifest(root, media, {"sha256": "0" * 64})

            with self.assertRaisesRegex(BenchmarkError, "SHA-256 mismatch"):
                self._load_manifest(manifest_path)

    def test_manifest_rejects_expired_approval(self):
        with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-expiry-") as directory:
            root = Path(directory)
            media = root / "source.bin"
            media.write_bytes(b"synthetic-only")
            manifest_path = self._manifest(root, media, {"expires_at": "2020-01-01"})

            with self.assertRaisesRegex(BenchmarkError, "approval has expired"):
                self._load_manifest(manifest_path)

    def test_manifest_rejects_duplicate_source_ids(self):
        with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-duplicate-") as directory:
            root = Path(directory)
            media = root / "source.bin"
            media.write_bytes(b"synthetic-only")
            manifest_path = self._manifest(root, media)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["sources"].append(dict(manifest["sources"][0]))
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(BenchmarkError, "duplicate source_id"):
                self._load_manifest(manifest_path)

    def test_manifest_rejects_non_grant_license_labels(self):
        with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-license-") as directory:
            root = Path(directory)
            media = root / "source.bin"
            media.write_bytes(b"synthetic-only")
            manifest_path = self._manifest(root, media, {"license_spdx_id": "NOASSERTION"})

            with self.assertRaisesRegex(BenchmarkError, "not an affirmative grant"):
                self._load_manifest(manifest_path)

    def test_endpoint_fingerprint_never_records_credentials_or_query_tokens(self):
        identity = _safe_endpoint_identity(
            "https://user:secret@example.invalid:9443/minio?token=private#fragment"
        )

        expected_path_hash = hashlib.sha256(b"/minio").hexdigest()
        self.assertEqual(
            identity,
            "https://example.invalid:9443#path-sha256={}".format(expected_path_hash),
        )
        self.assertNotIn("/minio", identity)
        self.assertNotIn("user", identity)
        self.assertNotIn("secret", identity)
        self.assertNotIn("token", identity)

    def test_fingerprint_is_stable_and_sensitive_to_configuration(self):
        first = canonical_sha256({"workers": 4, "chunk": 1024})
        reordered = canonical_sha256({"chunk": 1024, "workers": 4})
        changed = canonical_sha256({"workers": 8, "chunk": 1024})

        self.assertEqual(first, reordered)
        self.assertNotEqual(first, changed)

    def test_summary_reports_p50_p95_and_unknown_values(self):
        measured = summarize([1, 2, 3, 4, 5, None])
        self.assertEqual(measured["status"], "measured")
        self.assertEqual(measured["observations"], 5)
        self.assertEqual(measured["p50"], 3)
        self.assertEqual(measured["p95"], 5)

        unavailable = summarize([None, None])
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertIsNone(unavailable["p50"])
        self.assertIsNone(unavailable["p95"])

    def test_current_rss_reports_unsupported_platform_as_unavailable(self):
        with patch(
            "tools.benchmark_incremental_ingestion.platform.system",
            return_value="Windows",
        ):
            self.assertIsNone(_current_rss_bytes())

    def test_peak_rss_sampler_reports_maximum_sample_and_coverage(self):
        sampler = PeakRssSampler(interval_seconds=0.01)
        with patch(
            "tools.benchmark_incremental_ingestion._current_rss_bytes",
            side_effect=[1024, 4096, 2048, 3072],
        ):
            sampler._sample()
            sampler._sample()
            sampler._sample()
            result = sampler.stop()
        self.assertEqual(result["peak_rss_bytes"], 4096)
        self.assertEqual(result["peak_rss_status"], "sampled")
        self.assertEqual(result["peak_rss_samples"], 4)
        self.assertEqual(result["peak_rss_sampling_interval_ms"], 10)

    def test_peak_rss_sampler_marks_unsupported_or_unavailable_measurements(self):
        sampler = PeakRssSampler(interval_seconds=0.01)
        with patch(
            "tools.benchmark_incremental_ingestion._current_rss_bytes",
            return_value=None,
        ):
            result = sampler.stop()
        self.assertIsNone(result["peak_rss_bytes"])
        self.assertEqual(result["peak_rss_status"], "unavailable")
        self.assertEqual(result["peak_rss_samples"], 0)

    def test_summary_includes_per_trial_peak_rss_percentiles(self):
        report = _summary([
            {"method": "whole_file", "peak_rss_bytes": 1000},
            {"method": "whole_file", "peak_rss_bytes": 3000},
            {"method": "incremental", "peak_rss_bytes": 2000},
            {"method": "incremental", "peak_rss_bytes": None},
        ])
        self.assertEqual(
            report["whole_file"]["peak_rss_bytes"]["p50"], 2000
        )
        self.assertEqual(
            report["whole_file"]["peak_rss_bytes"]["p95"], 3000
        )
        self.assertEqual(
            report["incremental"]["peak_rss_bytes"]["observations"], 1
        )
        self.assertEqual(
            report["incremental"]["peak_rss_bytes"]["p50"], 2000
        )

    def test_explicit_backpressure_is_retried_and_counted(self):
        class FlakyService:
            def __init__(self):
                self.calls = 0

            def accept_chunk(self, *_args):
                self.calls += 1
                if self.calls < 3:
                    raise IngestionBackpressure("bounded upload window is full")

        service = FlakyService()
        retries, waited = accept_chunk_with_backpressure(
            service, "ingestion", "chunk", 0, 0, b"chunk",
            retry_timeout_seconds=5,
            sleep=lambda _delay: None,
        )

        self.assertEqual(service.calls, 3)
        self.assertEqual(retries, 2)
        self.assertGreaterEqual(waited, 0.06)
        self.assertLess(waited, 0.2)

    def test_backpressure_timeout_allows_initial_attempt_but_no_late_retry(self):
        class AlwaysFull:
            def __init__(self):
                self.calls = 0

            def accept_chunk(self, *_args):
                self.calls += 1
                raise IngestionBackpressure("bounded upload window is full")

        service = AlwaysFull()
        with self.assertRaisesRegex(BenchmarkError, "retry deadline exceeded"):
            accept_chunk_with_backpressure(
                service, "ingestion", "chunk", 0, 0, b"chunk",
                retry_timeout_seconds=0,
                sleep=lambda _delay: None,
            )
        self.assertEqual(service.calls, 1)

    def test_backpressure_deadline_fails_without_silently_dropping_chunk(self):
        class FullService:
            def accept_chunk(self, *_args):
                raise IngestionBackpressure("bounded upload window is full")

        with self.assertRaisesRegex(BenchmarkError, "retry deadline exceeded"):
            accept_chunk_with_backpressure(
                FullService(), "ingestion", "chunk", 0, 0, b"chunk",
                retry_timeout_seconds=0,
                sleep=lambda _delay: None,
            )


if __name__ == "__main__":
    unittest.main()
