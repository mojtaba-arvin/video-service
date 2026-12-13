#!/usr/bin/env python3
"""Validate semantic identity relationships in a Video Service release manifest."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any


SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def is_valid_semver(value: str) -> bool:
    match = SEMVER.fullmatch(value)
    if match is None:
        return False
    prerelease = match.group(4)
    return prerelease is None or all(
        not (identifier.isdigit() and len(identifier) > 1 and identifier.startswith("0"))
        for identifier in prerelease.split(".")
    )


COMMIT = re.compile(r"^[0-9a-f]{40}$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
OCI_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")


def oci_version_tag(version: str) -> str:
    """Map SemVer build metadata to an OCI-safe, bounded tag."""
    tag = f"v{version.replace('+', '_')}"
    if not OCI_TAG.fullmatch(tag):
        raise ValueError("mapped OCI version tag must be valid and at most 128 characters")
    return tag


def validate_manifest(manifest: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["manifest must be a JSON object"]

    if manifest.get("schema_version") != 1:
        errors.append("schema_version must equal 1")

    version = manifest.get("product_version")
    if not isinstance(version, str) or not is_valid_semver(version):
        errors.append("product_version must be valid SemVer 2.0.0")

    source = manifest.get("source_commit")
    if not isinstance(source, str) or not COMMIT.fullmatch(source):
        errors.append("source_commit must be a full lowercase 40-character commit SHA")

    image = manifest.get("image")
    if not isinstance(image, dict):
        errors.append("image must be an object")
        image = {}
    for field in ("registry", "repository"):
        if not isinstance(image.get(field), str) or not image[field].strip():
            errors.append(f"image.{field} is required")
    digest = image.get("digest")
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        errors.append("image.digest must be an immutable sha256 digest")
    if isinstance(version, str) and is_valid_semver(version):
        try:
            expected_version_tag = oci_version_tag(version)
        except ValueError:
            errors.append("product_version maps to an invalid or overlong OCI version tag")
        else:
            if image.get("version_tag") != expected_version_tag:
                errors.append("image.version_tag must equal the OCI-safe mapping of product_version")
    if isinstance(source, str) and COMMIT.fullmatch(source):
        if image.get("source_tag") != f"sha-{source}":
            errors.append("image.source_tag must equal sha-<source_commit>")

    provenance = manifest.get("provenance")
    if not isinstance(provenance, dict):
        errors.append("provenance must be an object")
        provenance = {}
    if not isinstance(provenance.get("reference"), str) or not provenance["reference"].strip():
        errors.append("provenance.reference is required")
    if digest and provenance.get("subject_digest") != digest:
        errors.append("provenance.subject_digest must equal image.digest")
    if source and provenance.get("source_commit") != source:
        errors.append("provenance.source_commit must equal source_commit")

    release = manifest.get("release")
    if not isinstance(release, dict):
        errors.append("release must be an object")
        release = {}
    if isinstance(version, str) and is_valid_semver(version):
        if release.get("tag") != f"v{version}":
            errors.append("release.tag must equal v<product_version>")
    if source and release.get("target_commit") != source:
        errors.append("release.target_commit must equal source_commit")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"invalid release manifest: {exc}", file=sys.stderr)
        return 2

    errors = validate_manifest(manifest)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print("Release manifest identity relationships are valid.")
    print("Note: cryptographic provenance verification and registry read-back are external checks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
