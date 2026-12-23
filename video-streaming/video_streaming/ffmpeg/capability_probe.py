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


DEFAULT_DEVICE_PATHS = ("/dev/dri/renderD128", "/dev/nvidia0", "/dev/nvidiactl")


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


def _run(command: List[str], timeout: float) -> Tuple[int, str]:
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, timeout=timeout, check=False,
        )
        return result.returncode, result.stdout or ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)


def _encoder_names(output: str) -> List[str]:
    names = set()
    for line in output.splitlines():
        match = re.match(r"^\\s*[VAS.] {0,3}[A-Z.]\\s+(\\S+)", line)
        if match and not match.group(1).startswith("="):
            names.add(match.group(1))
    return sorted(names)


def probe_capabilities(
    image_identity: str,
    device_paths: Iterable[str] = DEFAULT_DEVICE_PATHS,
    timeout: float = 3.0,
) -> Dict[str, object]:
    """Return bounded candidate inventory; no candidate is verified by probing."""
    if not isinstance(image_identity, str) or not image_identity.strip():
        raise ValueError("image_identity is required")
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

    devices = []
    for path in device_paths:
        exists = os.path.exists(path)
        readable = os.access(path, os.R_OK) if exists else False
        writable = os.access(path, os.W_OK) if exists else False
        devices.append({"path": path, "exists": exists,
                        "readable": readable, "writable": writable})

    records = []
    for encoder in _encoder_names(encoder_output):
        hardware = encoder.endswith((
            "_nvenc", "_qsv", "_vaapi", "_videotoolbox", "_amf",
            "_v4l2m2m", "_omx",
        ))
        matching = next((d for d in devices if d["exists"]), None)
        if hardware and matching is None:
            status, reason, device = "unavailable", "no candidate device node exists", None
        elif hardware and matching and not (matching["readable"] and matching["writable"]):
            status, reason, device = "unavailable", "candidate device permissions are insufficient", matching["path"]
        else:
            status, reason, device = "unprobed", "compiled encoder requires a matching runtime smoke test", matching["path"] if hardware and matching else None
        records.append(asdict(CapabilityRecord(
            encoder=encoder,
            media_type="video" if encoder.startswith(("libx", "h264", "hevc", "av1", "vp", "mpeg")) or hardware else "unknown",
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
        "devices": devices,
        "records": records,
        "advertised_capabilities": [
            r for r in records if r["status"] == "verified"
        ],
    }


def capability_document_json(document: Dict[str, object]) -> str:
    return json.dumps(document, sort_keys=True, separators=(",", ":"))
