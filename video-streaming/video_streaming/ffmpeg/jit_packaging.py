"""Experimental packaging-only CMAF cache primitives.

This module is deliberately not wired into the production request path. It
packages already-encoded inputs with stream copy only; it never invokes an
encoder or silently falls back to re-encoding.
"""
from __future__ import annotations

from dataclasses import dataclass
from collections import deque
import math
import fcntl
import hashlib
import logging
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import threading
import time
from typing import Callable, Optional, Union
from urllib.parse import urlsplit
from video_streaming.workflows.tracing import (
    process_context_environment,
    process_correlation_metadata,
)

_MAX_DASH_TIMELINE_SEGMENTS = 100000
_MAX_DASH_NUMBER_WIDTH = 12


@dataclass(frozen=True)
class PackageIdentity:
    """All inputs that can change the bytes or semantics of a package."""

    asset_id: str
    asset_version: str
    profile_version: str
    source_sha256: str
    protocol: str
    packaging_version: str = "jit-cmaf-prototype-v1"
    drm_profile: str = "clear"
    drm_key_version: str = "none"
    segment_duration_seconds: int = 4

    def cache_key(self) -> str:
        if self.protocol not in ("hls", "dash"):
            raise ValueError("protocol must be hls or dash")
        values = {
            "asset_id": self.asset_id,
            "asset_version": self.asset_version,
            "profile_version": self.profile_version,
            "source_sha256": self.source_sha256,
            "protocol": self.protocol,
            "packaging_version": self.packaging_version,
            "drm_profile": self.drm_profile,
            "drm_key_version": self.drm_key_version,
            "segment_duration_seconds": self.segment_duration_seconds,
        }
        if any(not isinstance(value, str) or not value for key, value in values.items() if key != "segment_duration_seconds"):
            raise ValueError("package identity string fields must be non-empty")
        if not isinstance(self.segment_duration_seconds, int) or self.segment_duration_seconds < 1:
            raise ValueError("segment_duration_seconds must be a positive integer")
        canonical = json.dumps(values, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PackageResult:
    directory: Path
    manifest: Path
    cache_hit: bool
    build_seconds: float


class AtomicPackageCache:
    """Publish immutable package directories only after complete validation.

    A per-key advisory file lock coordinates threads and processes on the
    same filesystem. The final directory appears in one rename, so readers
    cannot observe a partially populated package.
    """

    def __init__(self, root: Union[str, Path], lock_timeout_seconds: float = 120.0):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock_timeout_seconds = lock_timeout_seconds

    def _paths(self, key: str):
        return self.root / key, self.root / (key + ".lock")

    def _locked(self, lock_path: Path):
        class Lock:
            def __enter__(inner):
                inner.handle = lock_path.open("a+b")
                deadline = time.monotonic() + self.lock_timeout_seconds
                while True:
                    try:
                        fcntl.flock(inner.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        return inner
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            inner.handle.close()
                            raise TimeoutError("timed out waiting for package cache lock")
                        time.sleep(0.02)

            def __exit__(inner, *_):
                fcntl.flock(inner.handle.fileno(), fcntl.LOCK_UN)
                inner.handle.close()
        return Lock()

    @staticmethod
    def _manifest_path(directory: Path, relative_manifest: str) -> Path:
        unresolved = directory / relative_manifest
        if unresolved.is_symlink():
            raise ValueError("package manifests cannot be symlinks")
        candidate = unresolved.resolve()
        if directory.resolve() not in candidate.parents:
            raise ValueError("manifest must remain inside the package directory")
        return candidate

    def _reclaim_staging_directories(self, key: str):
        """Remove abandoned same-key staging dirs while holding the key lock."""
        for candidate in self.root.glob(key + ".tmp-*"):
            if candidate.is_symlink() or not candidate.is_dir():
                candidate.unlink(missing_ok=True)
            else:
                shutil.rmtree(candidate, ignore_errors=True)

    def get_or_create(
        self,
        identity: PackageIdentity,
        build: Callable[[Path], str],
        validate: Optional[Callable[[Path, Path], None]] = None,
    ) -> PackageResult:
        key = identity.cache_key()
        final_dir, lock_path = self._paths(key)
        manifest_name = (
            "master.m3u8" if identity.protocol == "hls" else "manifest.mpd"
        )

        def validate_candidate(directory, manifest):
            if any(path.is_symlink() for path in directory.rglob("*")):
                raise ValueError("package contains a symlink")
            # Structural validation is mandatory for every cache caller.
            validate_package_files(directory, manifest)
            # Callers may add FFprobe/workload-specific checks, never replace
            # the package-reference and containment checks above.
            if validate is not None:
                validate(directory, manifest)

        with self._locked(lock_path):
            self._reclaim_staging_directories(key)
            existing_manifest = final_dir / manifest_name
            if existing_manifest.is_file() and existing_manifest.stat().st_size:
                try:
                    validate_candidate(final_dir, existing_manifest)
                    return PackageResult(final_dir, existing_manifest, True, 0.0)
                except Exception:
                    # An invalid entry is never served; rebuild it under lock.
                    shutil.rmtree(final_dir, ignore_errors=True)

            started = time.perf_counter()
            staging = Path(tempfile.mkdtemp(prefix=key + ".tmp-", dir=str(self.root)))
            try:
                relative_manifest = build(staging)
                if (
                        not isinstance(relative_manifest, str)
                        or Path(relative_manifest).as_posix() != manifest_name):
                    raise ValueError(
                        "package manifest must use the canonical root name {}"
                        .format(manifest_name)
                    )
                manifest = self._manifest_path(staging, relative_manifest)
                if not manifest.is_file() or manifest.stat().st_size == 0:
                    raise RuntimeError(
                        "packager did not produce a non-empty root manifest"
                    )
                validate_candidate(staging, manifest)
                # The cache key is immutable. A stale/invalid entry is removed
                # only while holding its key lock; publication is one rename.
                if final_dir.exists():
                    shutil.rmtree(final_dir)
                os.replace(str(staging), str(final_dir))
                published_manifest = self._manifest_path(final_dir, relative_manifest)
                return PackageResult(
                    final_dir, published_manifest, False,
                    time.perf_counter() - started,
                )
            finally:
                # Also runs for KeyboardInterrupt/SystemExit; process death is
                # handled by _reclaim_staging_directories on the next lookup.
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)

    def invalidate(self, identity: PackageIdentity) -> bool:
        final_dir, lock_path = self._paths(identity.cache_key())
        with self._locked(lock_path):
            if not final_dir.exists():
                return False
            shutil.rmtree(final_dir)
            return True


def ffmpeg_copy_command(
    ffmpeg_bin: str,
    input_path: Union[str, Path],
    output_dir: Union[str, Path],
    protocol: str,
    segment_seconds: int = 4,
    drm_profile: str = "clear",
) -> list[str]:
    """Build a packaging-only command. -c copy is a hard no-reencode boundary."""
    if protocol not in ("hls", "dash"):
        raise ValueError("protocol must be hls or dash")
    if drm_profile != "clear":
        raise ValueError("DRM packaging is not implemented by this prototype")
    if segment_seconds < 1:
        raise ValueError("segment_seconds must be positive")
    source = str(Path(input_path).resolve())
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    common = [ffmpeg_bin, "-hide_banner", "-nostdin", "-y", "-i", source, "-map", "0", "-c", "copy"]
    if protocol == "hls":
        return common + [
            "-f", "hls",
            "-hls_time", str(segment_seconds),
            "-hls_playlist_type", "vod",
            "-hls_segment_type", "fmp4",
            "-hls_fmp4_init_filename", "init.mp4",
            "-hls_segment_filename", "segment_%05d.m4s",
            "-hls_flags", "independent_segments",
            str(output / "master.m3u8"),
        ]
    return common + [
        "-f", "dash",
        "-seg_duration", str(segment_seconds),
        "-use_template", "1",
        "-use_timeline", "1",
        "-init_seg_name", "init-$RepresentationID$.m4s",
        "-media_seg_name", "chunk-$RepresentationID$-$Number%05d$.m4s",
        str(output / "manifest.mpd"),
    ]


def run_ffmpeg_copy_package(
    ffmpeg_bin: str,
    input_path: Union[str, Path],
    output_dir: Union[str, Path],
    protocol: str,
    segment_seconds: int = 4,
    timeout_seconds: int = 180,
    drm_profile: str = "clear",
) -> dict:
    if not hasattr(os, "wait4"):
        raise RuntimeError("per-process FFmpeg CPU accounting requires os.wait4")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    command = ffmpeg_copy_command(
        ffmpeg_bin, input_path, output_dir, protocol, segment_seconds, drm_profile
    )
    child_env = os.environ.copy()
    for key in (
            "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64",
            "VIDEO_SERVICE_JOB_ID",
            "VIDEO_SERVICE_ATTEMPT_ID",
            "TRACEPARENT"):
        child_env.pop(key, None)
    child_env.update(process_context_environment())
    correlation = process_correlation_metadata()
    if correlation:
        logging.getLogger(__name__).info(
            "starting JIT FFmpeg packaging subprocess",
            extra=correlation,
        )
    process = subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        cwd=str(Path(output_dir).resolve()),
        env=child_env,
    )
    tail_chunks = deque()
    tail_size = [0]
    tail_limit = 2000

    def drain_stderr():
        while True:
            chunk = process.stderr.read(1024)
            if not chunk:
                return
            tail_chunks.append(chunk)
            tail_size[0] += len(chunk)
            while tail_size[0] > tail_limit:
                excess = tail_size[0] - tail_limit
                first = tail_chunks[0]
                if len(first) <= excess:
                    tail_chunks.popleft()
                    tail_size[0] -= len(first)
                else:
                    tail_chunks[0] = first[excess:]
                    tail_size[0] -= excess

    reader = threading.Thread(
        target=drain_stderr, name="ffmpeg-stderr-drain", daemon=True
    )
    reader.start()
    started = time.perf_counter()
    deadline = started + timeout_seconds
    timed_out = False
    while True:
        try:
            child_pid, status, usage = os.wait4(process.pid, os.WNOHANG)
        except InterruptedError:
            continue
        if child_pid == process.pid:
            process.returncode = os.waitstatus_to_exitcode(status)
            break
        if time.monotonic() >= deadline:
            timed_out = True
            try:
                process.kill()
            except ProcessLookupError:
                pass
            while True:
                try:
                    child_pid, status, usage = os.wait4(process.pid, 0)
                    break
                except InterruptedError:
                    continue
            process.returncode = os.waitstatus_to_exitcode(status)
            break
        time.sleep(0.01)

    reader.join(timeout=5)
    if reader.is_alive():
        process.stderr.close()
        reader.join(timeout=1)
    else:
        process.stderr.close()
    elapsed = time.perf_counter() - started
    stderr_tail = "".join(tail_chunks)[-tail_limit:]
    if timed_out:
        raise subprocess.TimeoutExpired(
            command, timeout_seconds, stderr=stderr_tail
        )
    if process.returncode:
        # Only the bounded tail is retained; stdout is discarded while running.
        raise RuntimeError(
            "packaging-only FFmpeg failed (exit {}): {}".format(
                process.returncode, stderr_tail
            )
        )
    return {
        "wall_seconds": elapsed,
        "process_cpu_seconds": max(0.0, usage.ru_utime + usage.ru_stime),
        "command": command,
    }


def package_or_fallback(jit_package, conventional_package):
    """Use the conventional pre-packaged result if JIT packaging fails."""
    try:
        return jit_package()
    except Exception:
        return conventional_package()


def directory_bytes(directory: Union[str, Path]) -> int:
    root = Path(directory)
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())



def validate_track_timing(streams, tolerance_seconds=0.25):
    """Reject missing, non-finite or materially misaligned track start times."""
    if (
            not isinstance(tolerance_seconds, (int, float))
            or isinstance(tolerance_seconds, bool)
            or not math.isfinite(tolerance_seconds)
            or tolerance_seconds < 0):
        raise ValueError("tolerance_seconds must be finite and non-negative")
    timed = []
    for stream in streams:
        if stream.get("codec_type") not in ("video", "audio", "subtitle"):
            continue
        value = stream.get("start_time")
        if value is None:
            raise ValueError("timed media stream is missing start_time")
        start = float(value)
        if not math.isfinite(start):
            raise ValueError("timed media stream has a non-finite start_time")
        timed.append(start)
    if len(timed) < 2:
        return True
    if max(timed) - min(timed) > tolerance_seconds:
        raise ValueError("audio/video/subtitle start times are not synchronized")
    return True



def validate_package_files(directory, manifest):
    """Validate local HLS/DASH references before an immutable cache publish."""
    root = Path(directory).resolve()
    manifest = Path(manifest).resolve()
    try:
        manifest.relative_to(root)
    except ValueError as err:
        raise ValueError("package manifest escapes its root") from err

    def local_file(reference, base_directory=None):
        if not isinstance(reference, str) or not reference.strip():
            raise ValueError("package contains an empty media reference")
        parsed = urlsplit(reference.strip())
        if parsed.scheme or parsed.netloc or not parsed.path:
            raise ValueError("package contains a non-local media reference")
        if Path(parsed.path).is_absolute():
            raise ValueError("package contains an absolute media reference")
        base = Path(base_directory or root).resolve()
        candidate = (base / parsed.path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as err:
            raise ValueError("package reference escapes its root") from err
        if not candidate.is_file() or candidate.stat().st_size == 0:
            raise ValueError("package reference is missing or empty: {}".format(reference))
        return candidate

    def tag_name(node):
        return node.tag.rsplit("}", 1)[-1]

    if manifest.suffix.lower() in (".m3u8", ".m3u"):
        validated_playlists = {}
        visiting_playlists = set()

        def is_playlist(path):
            with path.open("rb") as source:
                return source.read(8).lstrip().startswith(b"#EXTM3U")

        def validate_hls(playlist):
            playlist = Path(playlist).resolve()
            try:
                playlist.relative_to(root)
            except ValueError as err:
                raise ValueError("HLS playlist escapes its package root") from err
            if playlist in validated_playlists:
                return validated_playlists[playlist]
            if playlist in visiting_playlists:
                raise ValueError("HLS package contains a cyclic playlist reference")
            visiting_playlists.add(playlist)
            lines = playlist.read_text(encoding="utf-8").splitlines()
            if not lines or lines[0].strip() != "#EXTM3U":
                raise ValueError("HLS reference is not a valid playlist")
            media_references = 0
            is_master = False
            has_endlist = False
            pending_variant_playlist = False
            for raw in lines[1:]:
                line = raw.strip()
                if line == "#EXT-X-ENDLIST":
                    has_endlist = True
                elif line.startswith("#EXT-X-MAP:"):
                    match = re.search(r'URI="([^"]+)"', line)
                    if not match:
                        raise ValueError("HLS map tag has no URI")
                    local_file(match.group(1), playlist.parent)
                elif line.startswith("#EXT-X-STREAM-INF:"):
                    is_master = True
                    pending_variant_playlist = True
                elif line.startswith("#EXT-X-MEDIA:"):
                    is_master = True
                    # URI is optional for CLOSED-CAPTIONS and some rendition
                    # declarations. When present it must identify a playlist.
                    match = re.search(r'URI="([^"]+)"', line)
                    if match:
                        referenced = local_file(match.group(1), playlist.parent)
                        media_references += validate_hls(referenced)
                elif line.startswith("#EXT-X-I-FRAME-STREAM-INF:"):
                    is_master = True
                    match = re.search(r'URI="([^"]+)"', line)
                    if not match:
                        raise ValueError("HLS I-frame stream tag has no URI")
                    referenced = local_file(match.group(1), playlist.parent)
                    media_references += validate_hls(referenced)
                elif line and not line.startswith("#"):
                    referenced = local_file(line, playlist.parent)
                    if (
                            pending_variant_playlist
                            or referenced.suffix.lower() in (".m3u8", ".m3u")
                            or is_playlist(referenced)):
                        media_references += validate_hls(referenced)
                    else:
                        media_references += 1
                    pending_variant_playlist = False
            if pending_variant_playlist:
                raise ValueError("HLS variant stream tag has no playlist URI")
            visiting_playlists.remove(playlist)
            if media_references < 1:
                raise ValueError(
                    "HLS playlist contains no media segment references: {}"
                    .format(playlist.relative_to(root))
                )
            if not is_master and not has_endlist:
                raise ValueError(
                    "HLS VOD media playlist is missing #EXT-X-ENDLIST: {}"
                    .format(playlist.relative_to(root))
                )
            validated_playlists[playlist] = media_references
            return media_references

        if validate_hls(manifest) < 1:
            raise ValueError("HLS package contains no media segment references")
        return True

    if manifest.suffix.lower() != ".mpd":
        raise ValueError("unsupported package manifest")
    tree = ET.parse(str(manifest))
    mpd = tree.getroot()
    parent = {child: node for node in mpd.iter() for child in node}
    def effective_base_directory(node):
        """Resolve relative DASH BaseURL ancestry inside the package only."""
        chain = []
        current = node
        while current is not None:
            chain.append(current)
            current = parent.get(current)
        # Relative references without BaseURL are resolved from the MPD's
        # directory, not the package root.
        base_directory = manifest.parent
        for ancestor in reversed(chain):
            base_urls = [
                child for child in ancestor if tag_name(child) == "BaseURL"
            ]
            if len(base_urls) > 1:
                raise ValueError("multiple DASH BaseURL alternatives are unsupported")
            if not base_urls:
                continue
            value = (base_urls[0].text or "").strip()
            parsed = urlsplit(value)
            if (
                not parsed.path
                or parsed.scheme
                or parsed.netloc
                or parsed.query
                or parsed.fragment
                or Path(parsed.path).is_absolute()
                or "$" in parsed.path
                or not parsed.path.endswith("/")
            ):
                raise ValueError(
                    "unsupported DASH BaseURL form; directory URLs must end with /"
                )
            base_directory = (base_directory / parsed.path).resolve()
            try:
                base_directory.relative_to(root)
            except ValueError as err:
                raise ValueError("DASH BaseURL escapes the package root") from err
        return base_directory

    media_references = 0

    def record_media_reference():
        nonlocal media_references
        media_references += 1
        if media_references > _MAX_DASH_TIMELINE_SEGMENTS:
            raise ValueError(
                "DASH package exceeds the {} media reference limit".format(
                    _MAX_DASH_TIMELINE_SEGMENTS
                )
            )

    def timeline_points(template_attributes, timeline):
        if timeline is None:
            return None

        def expand():
            try:
                number = int(template_attributes.get("startNumber", "1"))
            except (TypeError, ValueError):
                raise ValueError("DASH startNumber must be an integer") from None
            if number < 0:
                raise ValueError("DASH startNumber must be non-negative")
            current_time = None
            expanded = 0
            for segment in timeline:
                if tag_name(segment) != "S":
                    continue
                duration = int(segment.attrib.get("d", "0"))
                repeat = int(segment.attrib.get("r", "0"))
                if duration <= 0 or repeat < 0:
                    # An open-ended negative repeat needs Period-boundary
                    # expansion. Reject it rather than silently accepting a
                    # partial segment set.
                    raise ValueError("DASH timeline has an unsupported duration or repeat")
                count = repeat + 1
                if expanded + count > _MAX_DASH_TIMELINE_SEGMENTS:
                    raise ValueError(
                        "DASH timeline exceeds the {} segment expansion limit".format(
                            _MAX_DASH_TIMELINE_SEGMENTS
                        )
                    )
                if "t" in segment.attrib:
                    current_time = int(segment.attrib["t"])
                elif current_time is None:
                    current_time = 0
                for _ in range(count):
                    yield number, current_time
                    number += 1
                    current_time += duration
                expanded += count

        return expand

    def substitute_template(value, representation_id, bandwidth, number=None, time_value=None):
        value = value.replace("$RepresentationID$", representation_id)
        value = value.replace("$Bandwidth$", bandwidth)

        def replace_number(match):
            if number is None:
                raise ValueError("DASH Number template has no finite timeline")
            width = match.group(1)
            if width and (
                    len(width) > len(str(_MAX_DASH_NUMBER_WIDTH))
                    or int(width) > _MAX_DASH_NUMBER_WIDTH):
                raise ValueError(
                    "DASH Number template width exceeds the {} digit limit"
                    .format(_MAX_DASH_NUMBER_WIDTH)
                )
            return str(number).zfill(int(width)) if width else str(number)

        value = re.sub(r"\$Number(?:%0(\d+)d)?\$", replace_number, value)
        if "$Time$" in value:
            if time_value is None:
                raise ValueError("DASH Time template has no finite timeline")
            value = value.replace("$Time$", str(time_value))
        if "$" in value:
            raise ValueError("DASH template contains an unsupported placeholder")
        return value

    representations = [
        node for node in mpd.iter() if tag_name(node) == "Representation"
    ]
    for representation in representations:
        ancestry = []
        current = representation
        while current is not None:
            ancestry.append(current)
            current = parent.get(current)
        effective_attributes = {}
        effective_timeline = None
        for ancestor in reversed(ancestry):
            inherited_templates = [
                child for child in ancestor if tag_name(child) == "SegmentTemplate"
            ]
            if len(inherited_templates) > 1:
                raise ValueError("multiple DASH SegmentTemplate elements at one level")
            if not inherited_templates:
                continue
            inherited = inherited_templates[0]
            effective_attributes.update(inherited.attrib)
            inherited_timeline = next(
                (
                    child for child in inherited
                    if tag_name(child) == "SegmentTimeline"
                ),
                None,
            )
            if inherited_timeline is not None:
                effective_timeline = inherited_timeline

        if not effective_attributes:
            continue
        rep_id = representation.attrib.get("id", "")
        bandwidth = representation.attrib.get("bandwidth", "")
        reference_base = effective_base_directory(representation)
        points_factory = timeline_points(
            effective_attributes, effective_timeline
        )
        initialization = effective_attributes.get("initialization")
        media = effective_attributes.get("media")
        if initialization:
            init_reference = substitute_template(
                initialization, rep_id, bandwidth
            )
            local_file(init_reference, reference_base)
        if media:
            if re.search(r"\$(?:Number(?:%0\d+d)?|Time)\$", media):
                if points_factory is None:
                    raise ValueError(
                        "DASH media template requires a finite SegmentTimeline"
                    )
                found_segment = False
                for number, time_value in points_factory():
                    found_segment = True
                    reference = substitute_template(
                        media, rep_id, bandwidth, number, time_value
                    )
                    local_file(reference, reference_base)
                    record_media_reference()
                if not found_segment:
                    raise ValueError("DASH SegmentTimeline contains no segments")
            else:
                reference = substitute_template(media, rep_id, bandwidth)
                local_file(reference, reference_base)
                record_media_reference()

    for node in mpd.iter():
        tag = tag_name(node)
        if tag in ("Initialization", "SegmentURL"):
            reference = node.attrib.get("sourceURL") or node.attrib.get("media")
            if reference:
                local_file(reference, effective_base_directory(node))
                if tag == "SegmentURL":
                    record_media_reference()

    if media_references < 1:
        raise ValueError("DASH package contains no media segment references")
    return True
