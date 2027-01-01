"""Dedicated, provenance-bound profile registry for PlanOutputs v3.

This registry is intentionally separate from the generic worker capability
matrix: PlanOutputs v3 needs both qualified hardware AV1/HEVC speed profiles
and a qualified software libsvtav1 storage profile. Hardware profiles are only
accepted when an external dedicated-host qualification run has written fresh
evidence for the exact immutable image and FFmpeg build.
"""
from __future__ import annotations

import json
import platform
import re
import stat
import time
from pathlib import Path

from video_streaming.workflows.worker_capability_registry import (
    _current_ffmpeg_version,
)


_MAX_REGISTRY_BYTES = 1_048_576
_MAX_REGISTRY_AGE_SECONDS = 3600
_MAX_PROFILES = 64
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_IMAGE_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def _settings(config=None):
    if config is not None:
        return config
    from video_streaming import settings
    return settings


def _registry_file(config):
    raw = getattr(config, "PLAN_OUTPUTS_V3_PROFILE_REGISTRY_PATH", "")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("PlanOutputs v3 profile registry path is not configured")
    path = Path(raw.strip())
    if not path.is_absolute():
        raise ValueError("PlanOutputs v3 profile registry path must be absolute")
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ValueError("PlanOutputs v3 profile registry must be a regular non-symlink file")
    if info.st_size <= 0 or info.st_size > _MAX_REGISTRY_BYTES:
        raise ValueError("PlanOutputs v3 profile registry size is invalid")
    if info.st_mode & 0o022:
        raise ValueError("PlanOutputs v3 profile registry must not be group/world writable")
    return path


def load_verified_planner_profiles(config=None, now_unix=None):
    """Load fresh qualified speed/storage profiles; never synthesize evidence."""
    try:
        config = _settings(config)
        image_identity = getattr(config, "VIDEO_SERVICE_IMAGE_IDENTITY", "")
        if not isinstance(image_identity, str) or not _IMAGE_DIGEST.fullmatch(image_identity):
            return []
        path = _registry_file(config)
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("schema_version") != 1:
            return []
        ffmpeg_version = _current_ffmpeg_version(config=config)
        architecture = getattr(
            config, "PLAN_OUTPUTS_V3_WORKER_ARCHITECTURE", ""
        ) or platform.machine()
        if (
            document.get("image_identity") != image_identity
            or document.get("ffmpeg_version") != ffmpeg_version
            or document.get("worker_architecture") != architecture
        ):
            return []
        now = int(time.time() if now_unix is None else now_unix)
        generated = document.get("generated_at_unix")
        expires = document.get("expires_at_unix")
        for value in (generated, expires):
            if isinstance(value, bool) or not isinstance(value, int):
                return []
        if (
            generated <= 0 or generated > now
            or now - generated > _MAX_REGISTRY_AGE_SECONDS
            or expires <= now or expires <= generated
            or expires - generated > _MAX_REGISTRY_AGE_SECONDS
        ):
            return []
        profiles = document.get("profiles")
        if not isinstance(profiles, list) or not profiles or len(profiles) > _MAX_PROFILES:
            return []
        verified = []
        for profile in profiles:
            if not isinstance(profile, dict):
                continue
            if (
                profile.get("status") != "verified"
                or profile.get("enabled") is not True
                or profile.get("image_identity") != image_identity
                or profile.get("ffmpeg_version") != ffmpeg_version
                or profile.get("worker_architecture") != architecture
            ):
                continue
            if (
                not isinstance(profile.get("smoke_test_id"), str)
                or not _SHA256.fullmatch(profile["smoke_test_id"])
                or not isinstance(profile.get("smoke_evidence_sha256"), str)
                or not _SHA256.fullmatch(profile["smoke_evidence_sha256"])
                or isinstance(profile.get("smoke_evidence_created_at_unix"), bool)
                or not isinstance(profile.get("smoke_evidence_created_at_unix"), int)
                or isinstance(profile.get("smoke_evidence_expires_at_unix"), bool)
                or not isinstance(profile.get("smoke_evidence_expires_at_unix"), int)
            ):
                continue
            if profile["smoke_evidence_created_at_unix"] > now:
                continue
            if profile["smoke_evidence_expires_at_unix"] <= now:
                continue
            if (
                profile["smoke_evidence_expires_at_unix"]
                - profile["smoke_evidence_created_at_unix"] > _MAX_REGISTRY_AGE_SECONDS
            ):
                continue
            if profile.get("path") not in ("hardware", "software"):
                continue
            if profile.get("path") == "hardware" and (
                not isinstance(profile.get("hardware_evidence_id"), str)
                or not _SHA256.fullmatch(profile["hardware_evidence_id"])
                or any(
                    not isinstance(profile.get(field), str)
                    or not profile[field].strip() or len(profile[field]) > 128
                    for field in ("hardware_class", "device_identity", "driver_version", "runtime_version")
                )
            ):
                continue
            if profile.get("path") == "software" and any(
                profile.get(field) not in (None, "")
                for field in ("hardware_class", "device_identity", "driver_version", "runtime_version")
            ):
                continue
            verified.append(dict(profile))
        return verified
    except (OSError, ValueError, TypeError, RuntimeError, json.JSONDecodeError):
        return []
