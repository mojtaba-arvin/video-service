import json
import re
import tempfile
import unittest
from pathlib import Path

from check_product_version import is_valid_semver, read_product_version
from check_release_manifest import oci_version_tag, validate_manifest


SOURCE = "a" * 40
DIGEST = "sha256:" + "b" * 64


def valid_manifest():
    return {
        "schema_version": 1,
        "product_version": "1.2.3-rc.1",
        "source_commit": SOURCE,
        "image": {
            "registry": "registry.example.invalid",
            "repository": "video-service",
            "version_tag": "v1.2.3-rc.1",
            "source_tag": f"sha-{SOURCE}",
            "digest": DIGEST,
        },
        "provenance": {
            "reference": "attestation://candidate",
            "subject_digest": DIGEST,
            "source_commit": SOURCE,
        },
        "release": {
            "tag": "v1.2.3-rc.1",
            "target_commit": SOURCE,
        },
    }


class ReleaseManifestTests(unittest.TestCase):
    def test_accepts_canonical_unreleased_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "VERSION"
            with path.open("w", encoding="utf-8", newline="") as stream:
                stream.write("0.0.0-dev\n")
            self.assertEqual(read_product_version(path), "0.0.0-dev")

    def test_semver_parser_rejects_noncanonical_values(self):
        for value in ("v1.2.3", "1.2", "01.2.3", "1.2.3-01", "release-latest", " 1.2.3"):
            with self.subTest(value=value):
                self.assertFalse(is_valid_semver(value))

    def test_semver_parser_accepts_release_candidates(self):
        self.assertTrue(is_valid_semver("1.2.3-rc.1+build.4"))
        self.assertTrue(is_valid_semver("1.2.3-0"))
        self.assertTrue(is_valid_semver("1.2.3-01a"))

    def test_product_version_file_preserves_line_endings(self):
        for payload, expected in (
            (b"1.2.3\n", "1.2.3"),
            (b"1.2.3\r\n", "invalid"),
            (b"1.2.3\r", "invalid"),
        ):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "VERSION"
                path.write_bytes(payload)
                with self.subTest(payload=payload):
                    if expected == "invalid":
                        with self.assertRaises(ValueError):
                            read_product_version(path)
                    else:
                        self.assertEqual(read_product_version(path), expected)

    def test_oci_version_tag_mapping_is_safe_and_bounded(self):
        self.assertEqual(oci_version_tag("1.2.3-rc.1"), "v1.2.3-rc.1")
        self.assertEqual(oci_version_tag("1.2.3+build.4"), "v1.2.3_build.4")
        self.assertLessEqual(len(oci_version_tag("1.2.3+build.4")), 128)
        with self.assertRaises(ValueError):
            oci_version_tag("1.2.3+" + "a" * 123)

    def test_release_manifest_schema_is_valid_json_and_declares_identity_fields(self):
        schema = json.loads(
            Path("schemas/release-manifest-v1.schema.json").read_text(encoding="utf-8")
        )
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertIn("product_version", schema["properties"])
        self.assertEqual(
            schema["properties"]["image"]["properties"]["version_tag"]["pattern"],
            "^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$",
        )
        self.assertRegex("v1.2.3_build.4", r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
        self.assertNotRegex("v1.2.3+build.4", r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
        self.assertNotRegex("v" + "a" * 128, r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
        self.assertEqual(
            set(schema["required"]),
            {"schema_version", "product_version", "source_commit", "image", "provenance", "release"},
        )

    def test_manifest_uses_oci_safe_tag_but_preserves_full_semver(self):
        manifest = valid_manifest()
        manifest["product_version"] = "1.2.3+build.4"
        manifest["image"]["version_tag"] = "v1.2.3_build.4"
        manifest["release"]["tag"] = "v1.2.3+build.4"
        self.assertEqual(validate_manifest(manifest), [])

    def test_rejects_overlong_oci_version_tag(self):
        manifest = valid_manifest()
        manifest["product_version"] = "1.2.3+" + "a" * 123
        self.assertIn(
            "product_version maps to an invalid or overlong OCI version tag",
            validate_manifest(manifest),
        )

    def test_accepts_consistent_manifest(self):
        self.assertEqual(validate_manifest(valid_manifest()), [])

    def test_rejects_missing_source_identity(self):
        manifest = valid_manifest()
        manifest["source_commit"] = ""
        errors = validate_manifest(manifest)
        self.assertIn(
            "source_commit must be a full lowercase 40-character commit SHA",
            errors,
        )

    def test_rejects_missing_immutable_digest(self):
        manifest = valid_manifest()
        manifest["image"]["digest"] = ""
        errors = validate_manifest(manifest)
        self.assertIn("image.digest must be an immutable sha256 digest", errors)

    def test_rejects_provenance_digest_mismatch(self):
        manifest = valid_manifest()
        manifest["provenance"]["subject_digest"] = "sha256:" + "c" * 64
        self.assertIn(
            "provenance.subject_digest must equal image.digest",
            validate_manifest(manifest),
        )

    def test_rejects_provenance_source_mismatch(self):
        manifest = valid_manifest()
        manifest["provenance"]["source_commit"] = "d" * 40
        self.assertIn(
            "provenance.source_commit must equal source_commit",
            validate_manifest(manifest),
        )

    def test_rejects_release_tag_or_target_mismatch(self):
        manifest = valid_manifest()
        manifest["release"]["tag"] = "v9.9.9"
        manifest["release"]["target_commit"] = "e" * 40
        errors = validate_manifest(manifest)
        self.assertIn("release.tag must equal v<product_version>", errors)
        self.assertIn("release.target_commit must equal source_commit", errors)

    def test_rejects_non_semver_version(self):
        manifest = valid_manifest()
        manifest["product_version"] = "release-latest"
        self.assertIn(
            "product_version must be valid SemVer 2.0.0",
            validate_manifest(manifest),
        )

    def test_rejects_mutable_or_non_sha256_digest(self):
        manifest = valid_manifest()
        manifest["image"]["digest"] = "latest"
        self.assertIn(
            "image.digest must be an immutable sha256 digest",
            validate_manifest(manifest),
        )


if __name__ == "__main__":
    unittest.main()
