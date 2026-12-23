"""Worker-local FFmpeg capability registration shared with the gRPC process.

The API process and Celery worker run in the same service container. The worker
writes a short-lived, provenance-bound registry file; the gRPC adapter reads
it and advertises only fresh smoke-tested profiles while the worker heartbeat
is live. Missing configuration, stale files or probe failures fail closed.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Dict, Iterable, Optional

from video_streaming.ffmpeg.capability_matrix import (
    build_capability_matrix,
    load_verified_capabilities,
)
from video_streaming.ffmpeg.capability_probe import _run, probe_capabilities


logger = logging.getLogger(__name__)


def _settings(config=None):
    if config is not None:
        return config
    from video_streaming import settings
    return settings


def _registry_path(config) -> Path:
    raw = getattr(config, "FFMPEG_CAPABILITY_REGISTRY_PATH", "")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("FFMPEG_CAPABILITY_REGISTRY_PATH is required")
    path = Path(raw.strip())
    if not path.is_absolute():
        raise ValueError("FFMPEG_CAPABILITY_REGISTRY_PATH must be absolute")
    return path


def _atomic_write(path: Path, document: Dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(document, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.chmod(str(temporary), 0o640)
    os.replace(str(temporary), str(path))


def _remove_registry(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _configured_profile_ids(config) -> set:
    raw = getattr(config, "FFMPEG_CAPABILITY_PROFILE_IDS", "")
    if not isinstance(raw, str):
        return set()
    return {item.strip() for item in raw.split(",") if item.strip()}


def _default_profiles(profile_ids: set):
    # Import lazily: the runtime qualification package can be deployed before
    # the provider v1 adapter; until that adapter exists, registration fails
    # closed rather than inventing a parallel profile catalog.
    from video_streaming.workflows.transcode_provider import get_supported_output_profiles

    selected = []
    for spec in get_supported_output_profiles():
        if spec.profile_id not in profile_ids:
            continue
        selected.append({
            "profile_id": spec.profile_id,
            "codec": spec.codec,
            "encoder": spec.video_codec,
            "width": spec.width,
            "height": spec.height,
            "pixel_format": "yuv420p",
            "packaging": spec.packaging,
            "path": "software",
        })
    return selected


def _configured_ffmpeg_executable(config) -> str:
    """Reject capability qualification when packaging uses another binary."""
    configured = getattr(config, "FFMPEG_BIN_PATH", "ffmpeg")
    if not isinstance(configured, str) or not configured.strip():
        raise RuntimeError("FFMPEG_BIN_PATH is not configured")
    configured_path = shutil.which(configured.strip())
    path_path = shutil.which("ffmpeg")
    if (
        not configured_path
        or not path_path
        or os.path.realpath(configured_path) != os.path.realpath(path_path)
    ):
        raise RuntimeError(
            "FFMPEG_BIN_PATH does not resolve to the capability-probe FFmpeg executable"
        )
    return configured_path


def _current_ffmpeg_version(config=None, timeout: float = 3.0) -> str:
    config = _settings(config)
    executable = _configured_ffmpeg_executable(config)
    return_code, output = _run([executable, "-version"], timeout)
    if return_code != 0 or not output:
        raise RuntimeError("FFmpeg version command failed")
    return output.splitlines()[0]


def register_worker_capabilities(
    config=None,
    profiles: Optional[Iterable[Dict[str, object]]] = None,
    now_unix: Optional[float] = None,
) -> Dict[str, object]:
    """Run bounded profile smoke tests and atomically publish a worker registry."""
    try:
        config = _settings(config)
        path = _registry_path(config)
    except (ValueError, OSError):
        return {"status": "unavailable", "reason": "registry path is not configured"}
    image_identity = getattr(config, "VIDEO_SERVICE_IMAGE_IDENTITY", "")
    if not isinstance(image_identity, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_identity):
        _remove_registry(path)
        return {"status": "unavailable", "reason": "immutable image identity is not configured"}

    if profiles is None:
        profile_ids = _configured_profile_ids(config)
        if not profile_ids:
            _remove_registry(path)
            return {"status": "unavailable", "reason": "no capability profile IDs are configured"}
        try:
            profiles = _default_profiles(profile_ids)
        except Exception:
            _remove_registry(path)
            return {"status": "unavailable", "reason": "provider v1 profile catalog is not available"}
    profile_list = list(profiles)
    if not profile_list:
        _remove_registry(path)
        return {"status": "unavailable", "reason": "no configured profiles match the provider catalog"}

    try:
        ffmpeg_version = _current_ffmpeg_version(config=config)
        architecture = platform.machine()
        generated = now_unix
        inventory = probe_capabilities(image_identity)
        if inventory.get("status") != "candidate_inventory":
            raise RuntimeError("FFmpeg encoder inventory is unavailable")
        document = build_capability_matrix(
            profile_list,
            image_identity,
            ffmpeg_version,
            architecture,
            timeout=float(getattr(config, "FFMPEG_CAPABILITY_SMOKE_TIMEOUT_SECONDS", 5.0)),
            generated_at_unix=generated,
        )
        document["encoder_inventory"] = inventory["records"]
        document["device_inventory"] = inventory["devices"]
        document["last_heartbeat_unix"] = (
            float(generated) if generated is not None else time.time()
        )
        document["worker_registration_id"] = uuid.uuid4().hex
        _atomic_write(path, document)
        return {
            "status": "registered",
            "verified_profile_count": len(document["advertised_capabilities"]),
            "candidate_profile_count": len(document["records"]),
            "registry_path": str(path),
        }
    except Exception as exc:
        _remove_registry(path)
        logger.warning("FFmpeg capability registration failed closed: %s", type(exc).__name__)
        return {"status": "unavailable", "reason": "runtime qualification failed"}


def refresh_worker_capability_heartbeat(
    config=None,
    now_unix: Optional[float] = None,
) -> bool:
    """Refresh liveness without extending the smoke-test evidence lifetime."""
    try:
        config = _settings(config)
        path = _registry_path(config)
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("schema_version") != 2:
            return False
        document["last_heartbeat_unix"] = (
            float(now_unix) if now_unix is not None else time.time()
        )
        _atomic_write(path, document)
        return True
    except (OSError, ValueError, TypeError):
        return False


def unregister_worker_capabilities(config=None) -> None:
    try:
        config = _settings(config)
        _remove_registry(_registry_path(config))
    except ValueError:
        return


def load_verified_runtime_capabilities(
    config=None,
    now_unix: Optional[float] = None,
):
    """Load only exact-image, exact-FFmpeg, fresh, live-worker verified profiles."""
    try:
        config = _settings(config)
        image_identity = getattr(config, "VIDEO_SERVICE_IMAGE_IDENTITY", "")
        if not isinstance(image_identity, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_identity):
            return []
        path = _registry_path(config)
        document = json.loads(path.read_text(encoding="utf-8"))
        ffmpeg_version = _current_ffmpeg_version()
        return load_verified_capabilities(
            document,
            image_identity,
            ffmpeg_version,
            platform.machine(),
            now_unix=now_unix,
            max_age_seconds=float(getattr(
                config, "FFMPEG_CAPABILITY_EVIDENCE_MAX_AGE_SECONDS", 3600.0
            )),
            require_live_heartbeat=True,
            heartbeat_max_age_seconds=float(getattr(
                config, "FFMPEG_CAPABILITY_HEARTBEAT_MAX_AGE_SECONDS", 120.0
            )),
        )
    except (OSError, ValueError, TypeError, RuntimeError):
        return []


def connect_worker_capability_signals() -> None:
    """Connect worker lifecycle signals once from the configured Celery app."""
    from celery.signals import heartbeat_sent, worker_ready, worker_shutdown

    worker_ready.connect(_on_worker_ready, weak=False)
    heartbeat_sent.connect(_on_heartbeat_sent, weak=False)
    worker_shutdown.connect(_on_worker_shutdown, weak=False)


def _on_worker_ready(sender=None, **kwargs):
    try:
        register_worker_capabilities()
    except Exception:
        logger.exception("FFmpeg capability registration hook failed closed")


def _on_heartbeat_sent(sender=None, **kwargs):
    try:
        refresh_worker_capability_heartbeat()
    except Exception:
        logger.warning("FFmpeg capability heartbeat refresh failed closed")


def _on_worker_shutdown(sender=None, **kwargs):
    try:
        unregister_worker_capabilities()
    except Exception:
        logger.warning("FFmpeg capability unregister hook failed closed")
