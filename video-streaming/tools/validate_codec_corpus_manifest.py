#!/usr/bin/env python3
"""Validate a licensed codec benchmark corpus manifest without downloading media."""

import argparse
import json
import math
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit


_SHA256 = re.compile(r"^[a-fA-F0-9]{64}$")
_IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_SPDX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,127}$")
_SAFE_APPROVAL_REFERENCE = re.compile(r"^[A-Za-z0-9._:/#-]{1,512}$")
_REJECTED_LICENSES = frozenset({"NOASSERTION", "NONE", "UNLICENSED", "UNKNOWN"})
_ASSET_TYPES = frozenset({"video", "audio", "subtitle"})


def _nonempty_string(value):
    return isinstance(value, str) and bool(value.strip())


def _https_uri_without_credentials_or_query(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False


def _valid_date(value):
    if not isinstance(value, str):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def validate_manifest(manifest):
    """Return redacted validation errors; never echo URLs, hashes or license text."""
    errors = []
    if not isinstance(manifest, dict):
        return ["manifest must be a JSON object"]

    if manifest.get("schema_version") != 1:
        errors.append("schema_version must equal 1")
    if not _nonempty_string(manifest.get("corpus_id")) or not _IDENTIFIER.fullmatch(
        manifest.get("corpus_id", "")
    ):
        errors.append("corpus_id must be a safe identifier")
    if manifest.get("purpose") != "codec_benchmark":
        errors.append("purpose must be codec_benchmark")
    if manifest.get("approved_for_ci") is not True:
        errors.append("approved_for_ci must be true")
    if not _nonempty_string(manifest.get("approved_by")):
        errors.append("corpus approved_by is required")
    if not _nonempty_string(manifest.get("approval_reference")) or not _SAFE_APPROVAL_REFERENCE.fullmatch(
        manifest.get("approval_reference", "")
    ):
        errors.append("corpus approval_reference must be a safe reference")

    sources = manifest.get("sources")
    if not isinstance(sources, list) or not sources:
        errors.append("sources must be a non-empty array")
        return errors

    seen_ids = set()
    for index, source in enumerate(sources):
        prefix = "sources[{}]".format(index)
        if not isinstance(source, dict):
            errors.append(prefix + " must be an object")
            continue

        source_id = source.get("source_id")
        if not _nonempty_string(source_id) or not _IDENTIFIER.fullmatch(source_id or ""):
            errors.append(prefix + ".source_id must be a safe identifier")
        elif source_id in seen_ids:
            errors.append(prefix + ".source_id must be unique")
        else:
            seen_ids.add(source_id)

        if source.get("asset_type") not in _ASSET_TYPES:
            errors.append(prefix + ".asset_type is unsupported")
        if not _https_uri_without_credentials_or_query(source.get("source_uri")):
            errors.append(prefix + ".source_uri must be HTTPS without credentials/query/fragment")
        if "local_path" in source and not _nonempty_string(source.get("local_path")):
            errors.append(prefix + ".local_path must be a non-empty path when supplied; pre-acquired local_path is required")
        if "content_class" in source and (
            not _nonempty_string(source.get("content_class"))
            or len(source.get("content_class", "")) > 128
        ):
            errors.append(prefix + ".content_class must be a non-empty label of at most 128 characters")
        if not isinstance(source.get("sha256"), str) or not _SHA256.fullmatch(
            source.get("sha256", "")
        ):
            errors.append(prefix + ".sha256 must be a SHA-256 digest")

        license_id = source.get("license_spdx_id")
        if (
            not isinstance(license_id, str)
            or not _SPDX.fullmatch(license_id)
            or license_id.upper() in _REJECTED_LICENSES
        ):
            errors.append(prefix + ".license_spdx_id must identify an explicit license")
        if not _https_uri_without_credentials_or_query(source.get("license_url")):
            errors.append(prefix + ".license_url must be HTTPS without credentials/query/fragment")
        if isinstance(license_id, str) and license_id.startswith("LicenseRef-"):
            if not _https_uri_without_credentials_or_query(source.get("license_text_uri")):
                errors.append(prefix + ".license_text_uri is required for LicenseRef licenses")
            if not isinstance(source.get("license_text_sha256"), str) or not _SHA256.fullmatch(
                source.get("license_text_sha256", "")
            ):
                errors.append(prefix + ".license_text_sha256 is required for LicenseRef licenses")

        for key in ("rights_holder", "attribution", "approved_by"):
            if not _nonempty_string(source.get(key)):
                errors.append(prefix + "." + key + " is required")
        if (
            not _nonempty_string(source.get("approval_reference"))
            or not _SAFE_APPROVAL_REFERENCE.fullmatch(
                source.get("approval_reference", "")
            )
        ):
            errors.append(prefix + ".approval_reference must be a safe reference")
        if not _valid_date(source.get("acquired_at")):
            errors.append(prefix + ".acquired_at must be an ISO date")
        if source.get("expires_at") is not None and not _valid_date(source.get("expires_at")):
            errors.append(prefix + ".expires_at must be an ISO date when supplied")
        if source.get("ci_use_allowed") is not True:
            errors.append(prefix + ".ci_use_allowed must be true")
        for key in ("redistribution_allowed", "derivatives_allowed"):
            if not isinstance(source.get(key), bool):
                errors.append(prefix + "." + key + " must be an explicit boolean")
        duration = source.get("duration_seconds")
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not math.isfinite(duration)
            or duration <= 0
        ):
            errors.append(prefix + ".duration_seconds must be positive")

    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        print("invalid codec corpus manifest: unable to read JSON", file=sys.stderr)
        return 2

    errors = validate_manifest(manifest)
    if errors:
        print("invalid codec corpus manifest:")
        for error in errors:
            print("- " + error)
        return 1

    print(
        "codec corpus manifest valid: {} approved source(s); no media downloaded".format(
            len(manifest["sources"])
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
