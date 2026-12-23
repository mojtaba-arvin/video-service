"""Bounded, host-aware FFmpeg capability discovery.

Compiled encoders are candidates only. A capability is advertised as verified
only after a matching execution smoke test has passed on this worker image and
host; this module deliberately does not infer that from encoder presence.
"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
from dataclasses import asdict, dataclass
from typing import Dict, Iterable, List, Optional, Tuple


HARDWARE_DEVICE_PATHS = {
    "_nvenc": ("/dev/nvidia0", "/dev/nvidiactl"),
    "_qsv": ("/dev/dri/renderD128",),
    "_vaapi": ("/dev/dri/renderD128",),
    "_v4l2m2m": ("/dev/video0",),
    "_omx": ("/dev/vchiq",),
}
DEFAULT_DEVICE_PATHS = tuple(sorted({
    path for paths in HARDWARE_DEVICE_PATHS.values() for path in paths
}))


@dataclass(frozen=True)
class CapabilityRecord:
    encoder: str
    media_type: str
    path: str
    status: str
    reason: str
    ffmpeg_version: str
    image_identity: str
    worker_architecture: str
    device_path: Optional[str] = None
    smoke_test_id: Optional[str] = None


def run(command: List[str], timeout: float) -> Tuple[int, str]:
    """Run one bounded diagnostic command without leaking exceptions."""
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, timeout=timeout, check=False,
        )
        return result.returncode, result.stdout or ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)


# Keep the injectable alias used by the capability matrix and deterministic tests.
_run = run


def _encoder_names(output: str) -> List[str]:
    names = set()
    for line in output.splitlines():
        match = re.match(r"^\s*[A-Z.]{6}\s+(\S+)", line)
        if match and not match.group(1).startswith("="):
            names.add(match.group(1))
    return sorted(names)


def _device_paths_for_encoder(encoder: str, overrides=None) -> Tuple[str, ...]:
    if overrides is not None:
        return tuple(overrides)
    for suffix, paths in HARDWARE_DEVICE_PATHS.items():
        if encoder.endswith(suffix):
            return paths
    return ()


def probe_capabilities(
    image_identity: str,
    device_paths: Optional[Iterable[str]] = None,
    timeout: float = 3.0,
) -> Dict[str, object]:
    """Return bounded candidate inventory; no candidate is verified by probing."""
    if not isinstance(image_identity, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_identity):
        raise ValueError("image_identity must be an immutable sha256 OCI digest")
    if timeout <= 0 or timeout > 10:
        raise ValueError("timeout must be between 0 and 10 seconds")

    version_rc, version_output = _run(["ffmpeg", "-version"], timeout)
    encoder_rc, encoder_output = _run(
        ["ffmpeg", "-hide_banner", "-encoders"], timeout
    )
    version = version_output.splitlines()[0] if version_output else "unavailable"
    if version_rc != 0 or encoder_rc != 0:
        return {
            "schema_version": 1,
            "status": "unavailable",
            "ffmpeg_version": version,
            "image_identity": image_identity,
            "architecture": platform.machine(),
            "records": [],
            "reason": "FFmpeg version or encoder inventory command failed",
        }

    records = []
    observed_devices = {}
    for encoder in _encoder_names(encoder_output):
        hardware = encoder.endswith(tuple(HARDWARE_DEVICE_PATHS))
        required_paths = _device_paths_for_encoder(encoder, device_paths)
        device_states = []
        for path in required_paths:
            if path not in observed_devices:
                exists = os.path.exists(path)
                observed_devices[path] = {
                    "path": path,
                    "exists": exists,
                    "readable": bool(exists and os.access(path, os.R_OK)),
                    "writable": bool(exists and os.access(path, os.W_OK)),
                }
            device_states.append(observed_devices[path])

        device = required_paths[0] if required_paths else None
        if hardware and not device_states:
            status, reason = "unavailable", "no device paths are defined for this encoder"
        elif hardware and not all(item["exists"] for item in device_states):
            status, reason = "unavailable", "one or more required device nodes are absent"
        elif hardware and not all(
            item["readable"] and item["writable"] for item in device_states
        ):
            status, reason = "unavailable", "required device permissions are insufficient"
        else:
            status, reason = (
                "unprobed",
                "compiled encoder requires a matching runtime smoke test",
            )
        records.append(asdict(CapabilityRecord(
            encoder=encoder,
            media_type="video" if encoder.startswith((
                "libx", "h264", "hevc", "av1", "vp", "mpeg"
            )) or hardware else "unknown",
            path="hardware" if hardware else "software",
            status=status,
            reason=reason,
            ffmpeg_version=version,
            image_identity=image_identity,
            worker_architecture=platform.machine(),
            device_path=device,
        )))

    return {
        "schema_version": 1,
        "status": "candidate_inventory",
        "ffmpeg_version": version,
        "image_identity": image_identity,
        "architecture": platform.machine(),
        "devices": list(observed_devices.values()),
        "records": records,
        "advertised_capabilities": [
            record for record in records if record["status"] == "verified"
        ],
    }


def capability_document_json(document: Dict[str, object]) -> str:
    return json.dumps(document, sort_keys=True, separators=(",", ":"))
