"""Smoke-tested FFmpeg profile matrix and freshness validation.

The candidate inventory from capability_probe is deliberately insufficient to
advertise a profile. This module runs a bounded synthetic encode + packaging
smoke test for each requested software profile and binds the result to exact
runtime provenance. Hardware candidates remain unverified until a
hardware-specific execution adapter is available.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .capability_probe import _run


_ALLOWED_PIXEL_FORMATS = frozenset({
    "yuv420p", "yuv422p", "yuv444p", "nv12", "p010le",
})
_ALLOWED_PACKAGING = frozenset({"hls", "dash"})
_ALLOWED_ENCODERS = {
    "h264": frozenset({"libx264", "h264_nvenc", "h264_qsv", "h264_vaapi", "h264_v4l2m2m"}),
    "hevc": frozenset({"libx265", "hevc_nvenc", "hevc_qsv", "hevc_vaapi", "hevc_v4l2m2m"}),
    "vp9": frozenset({"libvpx-vp9"}),
    "av1": frozenset({"libsvtav1", "av1_nvenc"}),
}
_MAX_DIMENSION = 4096
_MAX_TIMEOUT_SECONDS = 30.0


def _validate_profile(profile: Dict[str, object]) -> None:
    if not isinstance(profile, dict):
        raise ValueError("profile must be an object")
    encoder = profile.get("encoder")
    if not isinstance(encoder, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", encoder):
        raise ValueError("profile encoder is invalid")
    codec = profile.get("codec")
    if codec not in _ALLOWED_ENCODERS or encoder not in _ALLOWED_ENCODERS[codec]:
        raise ValueError("profile codec and encoder combination is unsupported")
    for field in ("width", "height"):
        value = profile.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 2 or value > _MAX_DIMENSION or value % 2:
            raise ValueError("profile {} must be an even dimension between 2 and {}".format(field, _MAX_DIMENSION))
    if profile.get("pixel_format") not in _ALLOWED_PIXEL_FORMATS:
        raise ValueError("profile pixel_format is unsupported")
    if profile.get("packaging") not in _ALLOWED_PACKAGING:
        raise ValueError("profile packaging is unsupported")
    if profile.get("path", "software") not in ("software", "hardware"):
        raise ValueError("profile path is invalid")


def _smoke_command(profile: Dict[str, object], output_dir: Path) -> List[str]:
    encoder = str(profile["encoder"])
    width = int(profile["width"])
    height = int(profile["height"])
    pixel_format = str(profile["pixel_format"])
    packaging = str(profile["packaging"])
    command = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i",
        "testsrc2=size={}x{}:rate=2".format(width, height),
        "-frames:v", "2", "-an", "-threads", "1",
        "-c:v", encoder, "-pix_fmt", pixel_format,
    ]
    if packaging == "hls":
        command.extend([
            "-f", "hls", "-hls_time", "1", "-hls_list_size", "0",
            "-hls_segment_filename", str(output_dir / "segment_%03d.ts"),
            str(output_dir / "master.m3u8"),
        ])
    else:
        command.extend([
            "-f", "dash", "-seg_duration", "1", "-use_template", "1",
            "-use_timeline", "0",
            "-init_seg_name", "init-$RepresentationID$.m4s",
            "-media_seg_name", "chunk-$RepresentationID$-$Number%05d$.m4s",
            str(output_dir / "manifest.mpd"),
        ])
    return command


def smoke_test_profile(
    profile: Dict[str, object],
    image_identity: str,
    ffmpeg_version: str,
    worker_architecture: str,
    timeout: float = 10.0,
) -> Dict[str, object]:
    """Qualify one exact software profile; hardware paths fail closed as unprobed."""
    _validate_profile(profile)
    if (
        not isinstance(image_identity, str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_identity)
        or not isinstance(ffmpeg_version, str)
        or not ffmpeg_version.strip()
        or not isinstance(worker_architecture, str)
        or not worker_architecture.strip()
    ):
        raise ValueError("immutable image, FFmpeg version and architecture provenance are required")
    if timeout <= 0 or timeout > _MAX_TIMEOUT_SECONDS:
        raise ValueError("timeout must be between 0 and {} seconds".format(_MAX_TIMEOUT_SECONDS))

    path = str(profile.get("path", "software"))
    profile_id = profile.get("profile_id") or "{}-{}-{}x{}-{}-{}".format(
        profile["codec"], profile["packaging"], profile["width"],
        profile["height"], profile["pixel_format"], path,
    )
    if not isinstance(profile_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", profile_id):
        raise ValueError("profile_id is invalid")
    base = {
        "profile_id": profile_id,
        "codec": profile.get("codec"),
        "encoder": profile["encoder"],
        "width": profile["width"],
        "height": profile["height"],
        "pixel_format": profile["pixel_format"],
        "packaging": profile["packaging"],
        "path": path,
        "ffmpeg_version": ffmpeg_version,
        "image_identity": image_identity,
        "worker_architecture": worker_architecture,
        "smoke_test_id": None,
    }
    if path == "hardware":
        return dict(base, status="unprobed",
                    reason="hardware-specific device initialization and execution adapter is required")

    try:
        with tempfile.TemporaryDirectory(prefix="ffmpeg-capability-") as directory:
            output_dir = Path(directory)
            command = _smoke_command(profile, output_dir)
            return_code, output = _run(command, timeout)
            if return_code != 0:
                return dict(base, status="unavailable",
                            reason="FFmpeg profile smoke test failed")
            packaging = str(profile["packaging"])
            manifest = output_dir / ("master.m3u8" if packaging == "hls" else "manifest.mpd")
            segment_pattern = "*.ts" if packaging == "hls" else "*.m4s"
            segments = list(output_dir.glob(segment_pattern))
            if not manifest.is_file() or manifest.stat().st_size <= 0 or not segments:
                return dict(base, status="unavailable",
                            reason="FFmpeg did not produce a readable manifest and media segment")
    except (OSError, ValueError):
        return dict(base, status="unavailable",
                    reason="FFmpeg profile smoke test could not be completed")

    identity = {
        key: base[key] for key in (
            "profile_id", "codec", "encoder", "width", "height", "pixel_format", "packaging",
            "path", "ffmpeg_version", "image_identity", "worker_architecture",
        )
    }
    smoke_test_id = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return dict(base, status="verified", reason="synthetic encode and packaging readback passed",
                smoke_test_id=smoke_test_id)


def build_capability_matrix(
    profiles: Iterable[Dict[str, object]],
    image_identity: str,
    ffmpeg_version: str,
    worker_architecture: str,
    timeout: float = 10.0,
    generated_at_unix: Optional[float] = None,
) -> Dict[str, object]:
    """Build a reproducible profile matrix; only successful smoke tests advertise."""
    if not isinstance(image_identity, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_identity):
        raise ValueError("image_identity must be an immutable sha256 OCI digest")
    profile_list = list(profiles)
    if len(profile_list) > 64:
        raise ValueError("capability matrix is limited to 64 profiles per run")
    records = [
        smoke_test_profile(
            profile, image_identity, ffmpeg_version, worker_architecture, timeout
        )
        for profile in profile_list
    ]
    generated = time.time() if generated_at_unix is None else float(generated_at_unix)
    return {
        "schema_version": 2,
        "generated_at_unix": generated,
        "image_identity": image_identity,
        "ffmpeg_version": ffmpeg_version,
        "worker_architecture": worker_architecture,
        "records": records,
        "advertised_capabilities": [r for r in records if r["status"] == "verified"],
    }


def load_verified_capabilities(
    document: Dict[str, object],
    image_identity: str,
    ffmpeg_version: str,
    worker_architecture: str,
    now_unix: Optional[float] = None,
    max_age_seconds: float = 3600.0,
    require_live_heartbeat: bool = False,
    heartbeat_max_age_seconds: float = 120.0,
) -> List[Dict[str, object]]:
    """Return only fresh verified records matching this exact runtime identity."""
    now = time.time() if now_unix is None else float(now_unix)
    if not isinstance(document, dict) or document.get("schema_version") != 2:
        return []
    if (
        document.get("image_identity") != image_identity
        or document.get("ffmpeg_version") != ffmpeg_version
        or document.get("worker_architecture") != worker_architecture
    ):
        return []
    generated = document.get("generated_at_unix")
    if isinstance(generated, bool) or not isinstance(generated, (int, float)):
        return []
    age = now - float(generated)
    if (
        not math.isfinite(float(generated))
        or not math.isfinite(now)
        or not math.isfinite(max_age_seconds)
        or max_age_seconds <= 0
        or age < 0
        or age > max_age_seconds
    ):
        return []
    if require_live_heartbeat:
        heartbeat = document.get("last_heartbeat_unix")
        if (
            isinstance(heartbeat, bool)
            or not isinstance(heartbeat, (int, float))
            or not math.isfinite(float(heartbeat))
            or not math.isfinite(heartbeat_max_age_seconds)
            or heartbeat_max_age_seconds <= 0
            or now - float(heartbeat) < 0
            or now - float(heartbeat) > heartbeat_max_age_seconds
        ):
            return []
    records = document.get("records")
    if not isinstance(records, list):
        return []
    verified = []
    for record in records:
        if (
            not isinstance(record, dict)
            or record.get("status") != "verified"
            or record.get("path") != "software"
        ):
            continue
        if (
            record.get("image_identity") != image_identity
            or record.get("ffmpeg_version") != ffmpeg_version
            or record.get("worker_architecture") != worker_architecture
            or not isinstance(record.get("profile_id"), str)
            or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", record["profile_id"])
            or not isinstance(record.get("smoke_test_id"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", record["smoke_test_id"])
        ):
            continue
        try:
            _validate_profile(record)
        except ValueError:
            continue
        verified.append(dict(record))
    return verified
