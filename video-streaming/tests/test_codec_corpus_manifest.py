"""Tests for licensed codec corpus manifest governance."""

import importlib.util
import unittest
from pathlib import Path

_VALIDATOR_PATH = Path(__file__).resolve().parents[1] / "tools" / "validate_codec_corpus_manifest.py"
_SPEC = importlib.util.spec_from_file_location("validate_codec_corpus_manifest", _VALIDATOR_PATH)
_VALIDATOR = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_VALIDATOR)
validate_manifest = _VALIDATOR.validate_manifest


class CodecCorpusManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {
            "schema_version": 1,
            "corpus_id": "approved-codec-corpus",
            "purpose": "codec_benchmark",
            "approved_for_ci": True,
            "approved_by": "test-only-fixture",
            "approval_reference": "TEST-FIXTURE-NOT-A-REAL-LICENSE-GRANT",
            "sources": [
                {
                    "source_id": "synthetic-license-fixture",
                    "asset_type": "video",
                    "source_uri": "https://example.invalid/media/source.mp4",
                    "sha256": "a" * 64,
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
                }
            ],
        }

    def test_explicit_approved_manifest_is_valid(self):
        self.assertEqual(validate_manifest(self.manifest), [])

    def test_missing_corpus_approval_is_rejected(self):
        manifest = dict(self.manifest, approved_for_ci=False)
        self.assertIn("approved_for_ci must be true", validate_manifest(manifest))

    def test_unlicensed_or_unknown_license_is_rejected(self):
        manifest = dict(self.manifest)
        manifest["sources"] = [dict(self.manifest["sources"][0], license_spdx_id="NOASSERTION")]
        errors = validate_manifest(manifest)
        self.assertIn(
            "sources[0].license_spdx_id must identify an explicit license", errors
        )

    def test_secret_bearing_source_url_is_rejected_without_echoing_url(self):
        marker = "CALLBACK_SECRET_CANARY"
        source = dict(
            self.manifest["sources"][0],
            source_uri="https://example.invalid/media?token=" + marker,
        )
        manifest = dict(self.manifest, sources=[source])
        errors = validate_manifest(manifest)
        rendered = "\n".join(errors)
        self.assertTrue(errors)
        self.assertFalse(marker in rendered, "validator errors must not echo source URI values")

    def test_custom_license_requires_pinned_license_text(self):
        source = dict(self.manifest["sources"][0], license_spdx_id="LicenseRef-Private")
        manifest = dict(self.manifest, sources=[source])
        errors = validate_manifest(manifest)
        self.assertIn(
            "sources[0].license_text_uri is required for LicenseRef licenses", errors
        )
        self.assertIn(
            "sources[0].license_text_sha256 is required for LicenseRef licenses",
            errors,
        )

    def test_non_finite_duration_is_rejected(self):
        source = dict(self.manifest["sources"][0], duration_seconds=float("nan"))
        manifest = dict(self.manifest, sources=[source])
        errors = validate_manifest(manifest)
        self.assertIn("sources[0].duration_seconds must be positive", errors)

    def test_approval_reference_rejects_query_like_credentials(self):
        marker = "CALLBACK_SECRET_CANARY"
        manifest = dict(self.manifest, approval_reference="https://example.invalid/approval?token=" + marker)
        errors = validate_manifest(manifest)
        rendered = "\\n".join(errors)
        self.assertTrue(errors)
        self.assertFalse(marker in rendered, "validator errors must not echo approval references")

    def test_optional_execution_metadata_is_validated_when_present(self):
        source = dict(
            self.manifest["sources"][0],
            local_path="sintel-trailer-1080p.ogv",
            content_class="animation",
        )
        manifest = dict(self.manifest, sources=[source])
        self.assertEqual(validate_manifest(manifest), [])

        source["local_path"] = " "
        errors = validate_manifest(manifest)
        self.assertIn(
            "sources[0].local_path must be a non-empty path when supplied", errors
        )

        source["local_path"] = "sintel-trailer-1080p.ogv"
        source["content_class"] = "x" * 129
        errors = validate_manifest(manifest)
        self.assertIn(
            "sources[0].content_class must be a non-empty label of at most 128 characters",
            errors,
        )

    def test_duplicate_source_ids_are_rejected(self):
        source = self.manifest["sources"][0]
        manifest = dict(self.manifest, sources=[source, dict(source)])
        errors = validate_manifest(manifest)
        self.assertIn("sources[1].source_id must be unique", errors)


if __name__ == "__main__":
    unittest.main()
