#!/usr/bin/env python3
"""Capture reproducible FFmpeg/FFprobe runtime and encoder inventory evidence."""
from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
from pathlib import Path


def run(*command: str) -> str:
    completed = subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    # FFmpeg's informational inventories may be emitted on stderr depending
    # on the build/logging configuration; retain both streams for evidence.
    return (completed.stdout + "\\n" + completed.stderr).strip()


def listed_capabilities(output: str) -> list[str]:
    capabilities: list[str] = []
    for line in output.splitlines():
        match = re.match(r"^\s*[A-Z.]{6}\s+(\S+)", line)
        if match and match.group(1) != "=":
            capabilities.append(match.group(1))
    return sorted(set(capabilities))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-package-version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    package = run("apk", "info", "-v", "ffmpeg")
    expected = f"ffmpeg-{args.expected_package_version}"
    if package != expected:
        raise SystemExit(f"FFmpeg APK mismatch: expected {expected}, found {package}")

    ffmpeg_version = run("ffmpeg", "-version").splitlines()[0]
    ffprobe_version = run("ffprobe", "-version").splitlines()[0]
    encoders_output = run("ffmpeg", "-hide_banner", "-encoders")
    decoders_output = run("ffmpeg", "-hide_banner", "-decoders")
    build_configuration = run("ffmpeg", "-hide_banner", "-buildconf")
    encoders = listed_capabilities(encoders_output)
    decoders = listed_capabilities(decoders_output)
    hardware_suffixes = (
        "_nvenc", "_qsv", "_vaapi", "_videotoolbox", "_amf", "_v4l2m2m", "_omx"
    )

    alpine_release = Path("/etc/alpine-release").read_text(encoding="utf-8").strip()
    report = {
        "schema_version": 1,
        "runtime": {
            "python": platform.python_version(),
            "alpine": alpine_release,
            "architecture": platform.machine(),
        },
        "packages": {
            "ffmpeg_apk": package,
            "ffmpeg": ffmpeg_version,
            "ffprobe": ffprobe_version,
        },
        "build_configuration": build_configuration,
        "encoders": encoders,
        "decoders": decoders,
        "compiled_hardware_encoder_candidates": [
            name for name in encoders if name.endswith(hardware_suffixes)
        ],
        "hardware_runtime_validation": "not_performed; requires an explicitly provisioned host",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
