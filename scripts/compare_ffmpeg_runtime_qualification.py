#!/usr/bin/env python3
"""Compare pre-pin/current FFmpeg runtime evidence and verify a no-cache rebuild."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Dict


STABLE_FIELDS = (
    "schema_version",
    "runtime",
    "packages",
    "build_configuration",
    "encoders",
    "decoders",
    "compiled_hardware_encoder_candidates",
    "hardware_runtime_validation",
)


def load_json(path: Path) -> Dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("qualification evidence must be a JSON object")
    return value


def stable_projection(document: Dict[str, object]) -> Dict[str, object]:
    return {field: document.get(field) for field in STABLE_FIELDS}


def validate_stable_fields(document: Dict[str, object], label: str) -> None:
    if document.get("schema_version") != 1:
        raise ValueError(
            "{} runtime manifest schema_version must be 1".format(label)
        )
    missing = [field for field in STABLE_FIELDS if field not in document]
    if missing:
        raise ValueError(
            "{} runtime manifest is missing stable fields: {}".format(
                label, ", ".join(missing)
            )
        )


def compare(
    baseline: Dict[str, object],
    baseline_metrics: Dict[str, object],
    current: Dict[str, object],
    current_metrics: Dict[str, object],
    rebuild: Dict[str, object],
    rebuild_metrics: Dict[str, object],
    size_tolerance_percent: float = 1.0,
) -> Dict[str, object]:
    validate_stable_fields(baseline, "baseline")
    validate_stable_fields(current, "current")
    validate_stable_fields(rebuild, "rebuild")
    if current.get("packages", {}).get("ffmpeg_apk") != "ffmpeg-6.1.2-r2":
        raise ValueError("current image does not contain the pinned FFmpeg APK")
    if stable_projection(current) != stable_projection(rebuild):
        raise ValueError("current and no-cache rebuild runtime manifests differ")

    base_digests = (
        baseline_metrics.get("base_image_digest"),
        current_metrics.get("base_image_digest"),
        rebuild_metrics.get("base_image_digest"),
    )
    if any(
        not isinstance(value, str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", value)
        for value in base_digests
    ):
        raise ValueError("baseline, current and rebuild base image identities must be OCI sha256 digests")
    if len(set(base_digests)) != 1:
        raise ValueError("baseline, current and rebuild did not use the same base image identity")
    baseline_revision = baseline_metrics.get("source_revision")
    current_revision = current_metrics.get("source_revision")
    rebuild_revision = rebuild_metrics.get("source_revision")
    for label, revision in (
        ("baseline", baseline_revision),
        ("current", current_revision),
        ("rebuild", rebuild_revision),
    ):
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError("{} source revision is missing".format(label))
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("{} source revision must be a full commit SHA".format(label))
    if baseline_revision == current_revision:
        raise ValueError("baseline and current source revisions must differ")
    if current_revision != rebuild_revision:
        raise ValueError("current and rebuild source revisions differ")

    baseline_size = int(baseline_metrics["image_size_bytes"])
    after_size = int(rebuild_metrics["image_size_bytes"])
    current_size = int(current_metrics["image_size_bytes"])
    baseline_duration = int(baseline_metrics["build_duration_seconds"])
    current_duration = int(current_metrics["build_duration_seconds"])
    after_duration = int(rebuild_metrics["build_duration_seconds"])
    if min(baseline_size, after_size, current_size, baseline_duration, current_duration, after_duration) <= 0:
        raise ValueError("image sizes and build durations must be positive")

    size_delta = after_size - baseline_size
    size_delta_percent = (size_delta / baseline_size) * 100.0
    reproducibility_size_delta_percent = (
        abs(current_size - after_size) / max(current_size, after_size)
    ) * 100.0
    if reproducibility_size_delta_percent > size_tolerance_percent:
        raise ValueError("rebuild image size differs beyond the documented tolerance")

    return {
        "schema_version": 1,
        "baseline": {
            "source_revision": baseline_metrics.get("source_revision"),
            "ffmpeg_apk": baseline.get("packages", {}).get("ffmpeg_apk"),
            "image_size_bytes": baseline_size,
            "no_cache_build_duration_seconds": baseline_duration,
        },
        "current": {
            "source_revision": current_metrics.get("source_revision"),
            "ffmpeg_apk": current.get("packages", {}).get("ffmpeg_apk"),
            "image_size_bytes": current_size,
            "cached_build_duration_seconds": int(current_metrics["build_duration_seconds"]),
        },
        "current_no_cache_rebuild": {
            "source_revision": rebuild_metrics.get("source_revision"),
            "ffmpeg_apk": rebuild.get("packages", {}).get("ffmpeg_apk"),
            "image_size_bytes": after_size,
            "no_cache_build_duration_seconds": after_duration,
        },
        "before_after": {
            "image_size_delta_bytes": size_delta,
            "image_size_delta_percent": round(size_delta_percent, 4),
            "no_cache_build_duration_delta_seconds": after_duration - baseline_duration,
        },
        "reproducibility": {
            "runtime_manifest_equal": True,
            "base_image_digest_equal": True,
            "image_size_delta_percent": round(reproducibility_size_delta_percent, 4),
            "image_size_tolerance_percent": size_tolerance_percent,
            "passed": True,
        },
        "constraints": (
            "This verifies identical FFmpeg runtime manifests and image size within "
            "the configured tolerance on the same base-image digest. It is not a "
            "claim of bit-for-bit OCI layer reproducibility; package repositories, "
            "pip dependencies and build metadata remain separate inputs."
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline-runtime", type=Path, required=True)
    parser.add_argument("--baseline-metrics", type=Path, required=True)
    parser.add_argument("--current-runtime", type=Path, required=True)
    parser.add_argument("--current-metrics", type=Path, required=True)
    parser.add_argument("--rebuild-runtime", type=Path, required=True)
    parser.add_argument("--rebuild-metrics", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    report = compare(
        load_json(args.baseline_runtime),
        load_json(args.baseline_metrics),
        load_json(args.current_runtime),
        load_json(args.current_metrics),
        load_json(args.rebuild_runtime),
        load_json(args.rebuild_metrics),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
