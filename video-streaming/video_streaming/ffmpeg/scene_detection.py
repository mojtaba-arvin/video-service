"""Deterministic, bounded FFmpeg scene analysis for provider planning.

The complexity value is a reproducible encoding-work proxy, not a quality score
or a hardware throughput claim. It is usable by PlanOutputs only after the
runtime image identity has been externally verified.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import selectors
import subprocess
import time
from collections import deque
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Optional


SCENE_MODEL_VERSION = "scdet-entropy-v1"
COMPLEXITY_MODEL_VERSION = "luma-spatiotemporal-entropy-v1"
SAMPLING_POLICY = "all-decoded-frames-v1"
_IMAGE_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_FRAME_RE = re.compile(
    r"^frame:\s*\d+\s+pts:\s*-?\d+\s+pts_time:(?P<pts_time>\S+)"
)
_REQUIRED_METADATA = (
    "lavfi.scd.score",
    "lavfi.entropy.normalized_entropy.normal.Y",
    "lavfi.entropy.normalized_entropy.diff.Y",
)
_SCORE_QUANTUM = Decimal("0.000001")


class SceneDetectionError(RuntimeError):
    """Raised when scene analysis cannot produce complete, bounded evidence."""


@dataclass(frozen=True)
class SceneDetectionLimits:
    max_duration_ms: int = 4 * 60 * 60 * 1000
    max_frames: int = 500_000
    max_shots: int = 5_000
    max_input_bytes: int = 8 * 1024**3
    max_scratch_bytes: int = 8 * 1024**3
    timeout_seconds: float = 180.0
    min_shot_duration_ms: int = 500
    scdet_threshold: float = 10.0

    def __post_init__(self) -> None:
        if self.max_duration_ms <= 0:
            raise ValueError("max_duration_ms must be positive")
        if self.max_frames <= 0:
            raise ValueError("max_frames must be positive")
        if self.max_shots <= 0:
            raise ValueError("max_shots must be positive")
        if self.max_input_bytes <= 0 or self.max_scratch_bytes <= 0:
            raise ValueError("input and scratch byte limits must be positive")
        if self.timeout_seconds <= 0 or self.timeout_seconds > 600:
            raise ValueError("timeout_seconds must be in (0, 600]")
        if self.min_shot_duration_ms <= 0:
            raise ValueError("min_shot_duration_ms must be positive")
        if not math.isfinite(self.scdet_threshold) or not 0 < self.scdet_threshold <= 100:
            raise ValueError("scdet_threshold must be finite and in (0, 100]")


@dataclass(frozen=True)
class SceneAnalysisShot:
    shot_id: str
    start_ms: int
    end_ms: int
    frame_count: int
    complexity_score: float
    mean_luma_spatial_entropy: float
    mean_luma_temporal_entropy: float
    cut_score_at_start: float


@dataclass(frozen=True)
class SceneAnalysisResult:
    schema_version: int
    status: str
    qualified_for_planning: bool
    source_sha256: str
    source_size_bytes: int
    source_duration_ms: int
    width: int
    height: int
    frame_count: int
    observed_cut_count: int
    suppressed_cut_count: int
    merged_short_tail: bool
    scene_model_version: str
    complexity_model_version: str
    sampling_policy: str
    scdet_filter: str
    scdet_threshold: float
    min_shot_duration_ms: int
    complexity_formula: str
    ffmpeg_version: str
    ffprobe_version: str
    ffmpeg_buildconf_sha256: str
    container_image_digest: Optional[str]
    image_qualification_verified: bool
    scratch_space_peak_bytes: int
    shots: tuple[SceneAnalysisShot, ...]
    analysis_fingerprint: str

    def to_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["shots"] = [asdict(shot) for shot in self.shots]
        return result

    def to_planner_shots(self) -> list[dict[str, object]]:
        """Return planner input only when the exact runtime image is verified."""
        if not self.qualified_for_planning:
            raise SceneDetectionError(
                "scene analysis is not planner-qualified: immutable image identity "
                "and external image qualification evidence are required"
            )
        return [
            {
                "shot_id": shot.shot_id,
                "start_ms": shot.start_ms,
                "end_ms": shot.end_ms,
                "complexity_score": shot.complexity_score,
            }
            for shot in self.shots
        ]


def validate_scene_analysis_result(
    document: object,
    *,
    expected_source_sha256: Optional[str] = None,
    expected_image_identity: Optional[str] = None,
) -> SceneAnalysisResult:
    """Validate a persisted, image-qualified SceneAnalysisResult before planning."""
    required = {
        "schema_version", "status", "qualified_for_planning", "source_sha256",
        "source_size_bytes", "source_duration_ms", "width", "height",
        "frame_count", "observed_cut_count", "suppressed_cut_count",
        "merged_short_tail", "scene_model_version", "complexity_model_version",
        "sampling_policy", "scdet_filter", "scdet_threshold",
        "min_shot_duration_ms", "complexity_formula", "ffmpeg_version",
        "ffprobe_version", "ffmpeg_buildconf_sha256", "container_image_digest",
        "image_qualification_verified", "scratch_space_peak_bytes", "shots",
        "analysis_fingerprint",
    }
    if not isinstance(document, dict) or set(document) != required:
        raise SceneDetectionError("persisted scene analysis has an invalid schema")
    if document["schema_version"] != 1 or document["status"] != "qualified":
        raise SceneDetectionError("persisted scene analysis is not a supported qualified result")
    if document["qualified_for_planning"] is not True:
        raise SceneDetectionError("persisted scene analysis is not qualified for planning")
    source_sha256 = document["source_sha256"]
    if not isinstance(source_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise SceneDetectionError("persisted scene analysis source digest is invalid")
    if expected_source_sha256 is not None and source_sha256 != expected_source_sha256:
        raise SceneDetectionError("scene analysis does not match the authorized source asset")
    image_identity = document["container_image_digest"]
    if (
        not isinstance(image_identity, str)
        or not _IMAGE_DIGEST_RE.fullmatch(image_identity)
        or document["image_qualification_verified"] is not True
    ):
        raise SceneDetectionError("scene analysis lacks verified immutable image identity")
    if expected_image_identity is not None and image_identity != expected_image_identity:
        raise SceneDetectionError("scene analysis was produced by a different qualified image")
    fingerprint = document["analysis_fingerprint"]
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise SceneDetectionError("scene analysis fingerprint is invalid")
    fingerprint_payload = dict(document)
    fingerprint_payload.pop("analysis_fingerprint")
    expected_fingerprint = hashlib.sha256(
        json.dumps(
            fingerprint_payload,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    if fingerprint != expected_fingerprint:
        raise SceneDetectionError("scene analysis fingerprint does not match its content")

    positive_integer_fields = (
        "source_size_bytes", "source_duration_ms", "width", "height",
        "frame_count", "scratch_space_peak_bytes", "min_shot_duration_ms",
    )
    for field in positive_integer_fields:
        value = document[field]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise SceneDetectionError(f"scene analysis {field} must be a positive integer")
    for field in ("observed_cut_count", "suppressed_cut_count"):
        value = document[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SceneDetectionError(f"scene analysis {field} must be a nonnegative integer")
    if not isinstance(document["merged_short_tail"], bool):
        raise SceneDetectionError("scene analysis merged_short_tail must be boolean")
    for field in (
        "scene_model_version", "complexity_model_version", "sampling_policy",
        "scdet_filter", "complexity_formula", "ffmpeg_version", "ffprobe_version",
    ):
        if not isinstance(document[field], str) or not document[field].strip():
            raise SceneDetectionError(f"scene analysis {field} is required")
    if not re.fullmatch(r"[0-9a-f]{64}", str(document["ffmpeg_buildconf_sha256"])):
        raise SceneDetectionError("scene analysis FFmpeg build fingerprint is invalid")
    threshold = document["scdet_threshold"]
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise SceneDetectionError("scene analysis threshold is invalid")
    if not math.isfinite(float(threshold)) or not 0 < float(threshold) <= 100:
        raise SceneDetectionError("scene analysis threshold is outside its supported range")

    raw_shots = document["shots"]
    if not isinstance(raw_shots, list) or not 1 <= len(raw_shots) <= 2000:
        raise SceneDetectionError("scene analysis shot list is empty or exceeds its limit")
    shot_fields = {
        "shot_id", "start_ms", "end_ms", "frame_count", "complexity_score",
        "mean_luma_spatial_entropy", "mean_luma_temporal_entropy", "cut_score_at_start",
    }
    shots = []
    for raw in raw_shots:
        if not isinstance(raw, dict) or set(raw) != shot_fields:
            raise SceneDetectionError("scene analysis contains an invalid shot record")
        for field in ("start_ms", "end_ms"):
            value = raw[field]
            if isinstance(value, bool) or not isinstance(value, int):
                raise SceneDetectionError(
                    f"scene analysis shot {field} must be an integer timestamp"
                )
        shot = SceneAnalysisShot(**raw)
        if (
            not isinstance(shot.shot_id, str)
            or not re.fullmatch(r"shot-[0-9]{4}", shot.shot_id)
            or isinstance(shot.frame_count, bool)
            or not isinstance(shot.frame_count, int)
            or shot.frame_count <= 0
        ):
            raise SceneDetectionError("scene analysis shot identity or frame count is invalid")
        for field in (
            "complexity_score", "mean_luma_spatial_entropy",
            "mean_luma_temporal_entropy", "cut_score_at_start",
        ):
            value = getattr(shot, field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise SceneDetectionError(f"scene analysis shot {field} is not finite")
        if not (
            0 <= shot.complexity_score <= 1
            and 0 <= shot.mean_luma_spatial_entropy <= 1
            and 0 <= shot.mean_luma_temporal_entropy <= 1
            and 0 <= shot.cut_score_at_start <= 100
        ):
            raise SceneDetectionError("scene analysis shot metrics are outside supported bounds")
        shots.append(shot)
    _validate_shot_timeline(tuple(shots), document["source_duration_ms"])
    return SceneAnalysisResult(
        **{
            key: value
            for key, value in document.items()
            if key not in ("shots", "analysis_fingerprint")
        },
        shots=tuple(shots),
        analysis_fingerprint=fingerprint,
    )


@dataclass(frozen=True)
class _FrameMetrics:
    pts_ms: int
    scene_score: Decimal
    spatial_entropy: Decimal
    temporal_entropy: Decimal


@dataclass
class _RawShot:
    start_ms: int
    end_ms: int
    cut_score: Decimal
    spatial_sum: Decimal
    temporal_sum: Decimal
    frame_count: int


class _FrameParser:
    def __init__(self) -> None:
        self.current: Optional[dict[str, str]] = None

    def feed(self, line: str) -> Optional[_FrameMetrics]:
        match = _FRAME_RE.match(line)
        if line.startswith("frame:"):
            if match is None:
                raise SceneDetectionError(f"invalid FFmpeg frame metadata line: {line!r}")
            completed = self._finish_current()
            self.current = {"pts_time": match.group("pts_time")}
            return completed
        if self.current is not None and "=" in line:
            key, value = line.split("=", 1)
            if key in _REQUIRED_METADATA:
                self.current[key] = value.strip()
        return None

    def finish(self) -> Optional[_FrameMetrics]:
        return self._finish_current()

    def _finish_current(self) -> Optional[_FrameMetrics]:
        if self.current is None:
            return None
        values = self.current
        self.current = None
        missing = [key for key in _REQUIRED_METADATA if key not in values]
        if missing:
            raise SceneDetectionError(
                "FFmpeg scene-analysis metadata is incomplete: " + ", ".join(missing)
            )
        return _FrameMetrics(
            pts_ms=_seconds_to_ms(values["pts_time"]),
            scene_score=_decimal(values["lavfi.scd.score"], "scene score"),
            spatial_entropy=_bounded_entropy(
                values["lavfi.entropy.normalized_entropy.normal.Y"],
                "spatial luma entropy",
            ),
            temporal_entropy=_bounded_entropy(
                values["lavfi.entropy.normalized_entropy.diff.Y"],
                "temporal luma entropy",
            ),
        )


class _ShotAccumulator:
    def __init__(self, duration_ms: int, limits: SceneDetectionLimits) -> None:
        self.duration_ms = duration_ms
        self.limits = limits
        self.shots: list[_RawShot] = []
        self.start_ms = 0
        self.cut_score = Decimal("0")
        self.spatial_sum = Decimal("0")
        self.temporal_sum = Decimal("0")
        self.current_frames = 0
        self.frame_count = 0
        self.last_pts_ms: Optional[int] = None
        self.observed_cuts = 0
        self.suppressed_cuts = 0
        self.merged_short_tail = False

    def consume(self, frame: _FrameMetrics) -> None:
        if self.last_pts_ms is not None and frame.pts_ms < self.last_pts_ms:
            raise SceneDetectionError("FFmpeg returned non-monotonic presentation timestamps")
        if frame.pts_ms < 0 or frame.pts_ms >= self.duration_ms:
            raise SceneDetectionError(
                f"frame timestamp {frame.pts_ms}ms is outside source duration "
                f"{self.duration_ms}ms"
            )
        self.last_pts_ms = frame.pts_ms
        self.frame_count += 1
        if self.frame_count > self.limits.max_frames:
            raise SceneDetectionError(
                f"frame-count limit exceeded ({self.limits.max_frames})"
            )

        if frame.scene_score >= Decimal(str(self.limits.scdet_threshold)):
            self.observed_cuts += 1
            if (
                frame.pts_ms > self.start_ms
                and frame.pts_ms - self.start_ms >= self.limits.min_shot_duration_ms
            ):
                if len(self.shots) + 2 > self.limits.max_shots:
                    raise SceneDetectionError(
                        f"maximum shot count exceeded ({self.limits.max_shots})"
                    )
                self._finalize(frame.pts_ms)
                self.start_ms = frame.pts_ms
                self.cut_score = frame.scene_score
            else:
                self.suppressed_cuts += 1

        self.spatial_sum += frame.spatial_entropy
        self.temporal_sum += frame.temporal_entropy
        self.current_frames += 1

    def finish(self) -> tuple[tuple[SceneAnalysisShot, ...], bool]:
        if self.frame_count == 0 or self.current_frames == 0:
            raise SceneDetectionError("FFmpeg produced no decodable video frames")
        if self.last_pts_ms is None or self.last_pts_ms >= self.duration_ms:
            raise SceneDetectionError("source duration does not extend beyond the final frame")
        self._finalize(self.duration_ms)

        if (
            len(self.shots) > 1
            and self.shots[-1].end_ms - self.shots[-1].start_ms
            < self.limits.min_shot_duration_ms
        ):
            tail = self.shots.pop()
            previous = self.shots[-1]
            previous.end_ms = self.duration_ms
            previous.spatial_sum += tail.spatial_sum
            previous.temporal_sum += tail.temporal_sum
            previous.frame_count += tail.frame_count
            self.merged_short_tail = True

        if len(self.shots) > self.limits.max_shots:
            raise SceneDetectionError(
                f"maximum shot count exceeded ({self.limits.max_shots})"
            )

        shots = tuple(_public_shot(index, shot) for index, shot in enumerate(self.shots, 1))
        _validate_shot_timeline(shots, self.duration_ms)
        return shots, self.merged_short_tail

    def _finalize(self, end_ms: int) -> None:
        if self.current_frames <= 0 or end_ms <= self.start_ms:
            raise SceneDetectionError("scene detector produced an empty or negative shot")
        self.shots.append(
            _RawShot(
                start_ms=self.start_ms,
                end_ms=end_ms,
                cut_score=self.cut_score,
                spatial_sum=self.spatial_sum,
                temporal_sum=self.temporal_sum,
                frame_count=self.current_frames,
            )
        )
        self.spatial_sum = Decimal("0")
        self.temporal_sum = Decimal("0")
        self.current_frames = 0


def analyze_scene(
    source_path: str | os.PathLike[str],
    *,
    image_identity: Optional[str] = None,
    image_qualification_verified: bool = False,
    limits: Optional[SceneDetectionLimits] = None,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> SceneAnalysisResult:
    """Analyze every decoded frame using pinned, deterministic FFmpeg filters.

    No media-derived score is returned when probing, decoding, metadata parsing,
    or any configured resource limit fails. No scratch output files are written.
    """
    limits = limits or SceneDetectionLimits()
    if image_identity is not None and not _IMAGE_DIGEST_RE.fullmatch(image_identity):
        raise ValueError("image_identity must be an immutable sha256 OCI digest")
    if image_qualification_verified and image_identity is None:
        raise ValueError("verified image qualification requires an image digest")

    path = Path(source_path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("source_path must identify a regular staged media file")
    stat = path.stat()
    if stat.st_size <= 0:
        raise SceneDetectionError("source media is empty")
    if stat.st_size > limits.max_input_bytes:
        raise SceneDetectionError(
            f"input-size limit exceeded ({limits.max_input_bytes} bytes)"
        )
    if stat.st_size > limits.max_scratch_bytes:
        raise SceneDetectionError(
            f"staged source exceeds scratch-space budget ({limits.max_scratch_bytes} bytes)"
        )

    deadline = time.monotonic() + limits.timeout_seconds
    source_sha256 = _sha256_file(path, deadline)
    media = _probe_media(path, ffprobe, deadline, limits)
    ffmpeg_version = _first_line(_run_capture([ffmpeg, "-version"], deadline, "ffmpeg version"))
    ffprobe_version = _first_line(_run_capture([ffprobe, "-version"], deadline, "ffprobe version"))
    buildconf = _run_capture([ffmpeg, "-buildconf"], deadline, "ffmpeg build configuration")
    buildconf_sha256 = hashlib.sha256(buildconf.encode("utf-8")).hexdigest()

    accumulator = _ShotAccumulator(media["duration_ms"], limits)
    _run_scene_filter(path, ffmpeg, deadline, limits, accumulator)

    shots, merged_short_tail = accumulator.finish()
    qualified = bool(image_identity and image_qualification_verified)
    result_without_fingerprint = {
        "schema_version": 1,
        "status": "qualified" if qualified else "unqualified",
        "qualified_for_planning": qualified,
        "source_sha256": source_sha256,
        "source_size_bytes": stat.st_size,
        "source_duration_ms": media["duration_ms"],
        "width": media["width"],
        "height": media["height"],
        "frame_count": accumulator.frame_count,
        "observed_cut_count": accumulator.observed_cuts,
        "suppressed_cut_count": accumulator.suppressed_cuts,
        "merged_short_tail": merged_short_tail,
        "scene_model_version": SCENE_MODEL_VERSION,
        "complexity_model_version": COMPLEXITY_MODEL_VERSION,
        "sampling_policy": SAMPLING_POLICY,
        "scdet_filter": "scdet",
        "scdet_threshold": limits.scdet_threshold,
        "min_shot_duration_ms": limits.min_shot_duration_ms,
        "complexity_formula": (
            "mean((normalized_luma_spatial_entropy + "
            "normalized_luma_frame_difference_entropy) / 2)"
        ),
        "ffmpeg_version": ffmpeg_version,
        "ffprobe_version": ffprobe_version,
        "ffmpeg_buildconf_sha256": buildconf_sha256,
        "container_image_digest": image_identity,
        "image_qualification_verified": image_qualification_verified,
        "scratch_space_peak_bytes": stat.st_size,
        "shots": [asdict(shot) for shot in shots],
    }
    fingerprint = hashlib.sha256(
        json.dumps(
            result_without_fingerprint,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    result_values = {key: value for key, value in result_without_fingerprint.items() if key != "shots"}
    return SceneAnalysisResult(
        **result_values,
        shots=shots,
        analysis_fingerprint=fingerprint,
    )


def _run_scene_filter(
    path: Path,
    ffmpeg: str,
    deadline: float,
    limits: SceneDetectionLimits,
    accumulator: _ShotAccumulator,
) -> None:
    filter_chain = (
        "setpts=PTS-STARTPTS,"
        f"scdet=threshold={limits.scdet_threshold:.6f},"
        "entropy=mode=normal,entropy=mode=diff,metadata=print:file=-"
    )
    command = [
        ffmpeg,
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "error",
        "-threads",
        "1",
        "-filter_threads",
        "1",
        "-i",
        str(path),
        "-vf",
        filter_chain,
        "-an",
        "-f",
        "null",
        "-",
    ]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
    except OSError as exc:
        raise SceneDetectionError(f"cannot start FFmpeg scene analysis: {exc}") from exc

    parser = _FrameParser()
    selector = selectors.DefaultSelector()
    assert process.stdout is not None
    selector.register(process.stdout, selectors.EVENT_READ)
    buffer = b""
    recent_output: deque[str] = deque(maxlen=40)

    try:
        eof = False
        while not eof:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SceneDetectionError("FFmpeg scene analysis timed out")
            events = selector.select(timeout=min(remaining, 0.25))
            if not events:
                if process.poll() is not None:
                    # Drain any bytes already buffered by the pipe before EOF.
                    continue
                continue
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                eof = True
                break
            buffer += chunk
            while b"\n" in buffer:
                raw_line, buffer = buffer.split(b"\n", 1)
                line = raw_line.decode("utf-8", errors="replace").strip()
                recent_output.append(line)
                frame = parser.feed(line)
                if frame is not None:
                    accumulator.consume(frame)
        if buffer:
            line = buffer.decode("utf-8", errors="replace").strip()
            recent_output.append(line)
            frame = parser.feed(line)
            if frame is not None:
                accumulator.consume(frame)
        final_frame = parser.finish()
        if final_frame is not None:
            accumulator.consume(final_frame)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SceneDetectionError("FFmpeg scene analysis timed out")
        return_code = process.wait(timeout=remaining)
        if return_code != 0:
            details = "\n".join(recent_output)
            raise SceneDetectionError(
                f"FFmpeg scene analysis exited with status {return_code}: {details}"
            )
    except subprocess.TimeoutExpired as exc:
        process.kill()
        process.wait()
        raise SceneDetectionError("FFmpeg scene analysis timed out") from exc
    except Exception:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise
    finally:
        selector.close()
        process.stdout.close()


def _probe_media(
    path: Path,
    ffprobe: str,
    deadline: float,
    limits: SceneDetectionLimits,
) -> dict[str, int]:
    output = _run_capture(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,duration:format=duration",
            "-of",
            "json",
            str(path),
        ],
        deadline,
        "ffprobe media inspection",
    )
    try:
        document = json.loads(output)
        streams = document.get("streams") or []
        if not streams:
            raise SceneDetectionError("source has no video stream")
        stream = streams[0]
        width = int(stream["width"])
        height = int(stream["height"])
        duration_value = stream.get("duration") or (document.get("format") or {}).get("duration")
        duration_ms = _seconds_to_ms(duration_value)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        if isinstance(exc, SceneDetectionError):
            raise
        raise SceneDetectionError(f"ffprobe returned invalid video metadata: {exc}") from exc
    if width <= 0 or height <= 0:
        raise SceneDetectionError("ffprobe returned invalid video dimensions")
    if duration_ms <= 0 or duration_ms > limits.max_duration_ms:
        raise SceneDetectionError(
            f"source duration {duration_ms}ms is outside the configured limit"
        )
    return {"width": width, "height": height, "duration_ms": duration_ms}


def _run_capture(command: list[str], deadline: float, label: str) -> str:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SceneDetectionError(f"{label} timed out")
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=remaining,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SceneDetectionError(f"{label} failed: {exc}") from exc
    if result.returncode != 0:
        raise SceneDetectionError(
            f"{label} exited with status {result.returncode}: {(result.stdout or '')[-4000:]}"
        )
    return result.stdout or ""


def _sha256_file(path: Path, deadline: float) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while True:
            if time.monotonic() >= deadline:
                raise SceneDetectionError("source hashing exceeded the analysis timeout")
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _first_line(output: str) -> str:
    lines = output.splitlines()
    if not lines:
        raise SceneDetectionError("FFmpeg tool returned an empty version string")
    return lines[0].strip()


def _decimal(value: object, label: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SceneDetectionError(f"invalid {label}: {value!r}") from exc
    if not parsed.is_finite():
        raise SceneDetectionError(f"non-finite {label}: {value!r}")
    return parsed


def _bounded_entropy(value: object, label: str) -> Decimal:
    parsed = _decimal(value, label)
    if parsed < 0 or parsed > 1:
        raise SceneDetectionError(f"{label} is outside [0, 1]: {parsed}")
    return parsed


def _seconds_to_ms(value: object) -> int:
    parsed = _decimal(value, "timestamp")
    if parsed < 0:
        raise SceneDetectionError(f"negative timestamp is not supported: {parsed}")
    return int((parsed * 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _public_shot(index: int, shot: _RawShot) -> SceneAnalysisShot:
    spatial_mean = shot.spatial_sum / shot.frame_count
    temporal_mean = shot.temporal_sum / shot.frame_count
    complexity = ((spatial_mean + temporal_mean) / 2).quantize(
        _SCORE_QUANTUM, rounding=ROUND_HALF_UP
    )
    if not complexity.is_finite() or complexity < 0 or complexity > 1:
        raise SceneDetectionError("computed shot complexity is outside [0, 1]")
    return SceneAnalysisShot(
        shot_id=f"shot-{index:04d}",
        start_ms=shot.start_ms,
        end_ms=shot.end_ms,
        frame_count=shot.frame_count,
        complexity_score=float(complexity),
        mean_luma_spatial_entropy=float(
            spatial_mean.quantize(_SCORE_QUANTUM, rounding=ROUND_HALF_UP)
        ),
        mean_luma_temporal_entropy=float(
            temporal_mean.quantize(_SCORE_QUANTUM, rounding=ROUND_HALF_UP)
        ),
        cut_score_at_start=float(
            shot.cut_score.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        ),
    )


def _validate_shot_timeline(shots: tuple[SceneAnalysisShot, ...], duration_ms: int) -> None:
    if not shots or shots[0].start_ms != 0 or shots[-1].end_ms != duration_ms:
        raise SceneDetectionError("shot timeline does not cover the complete source")
    previous_end = 0
    for shot in shots:
        if shot.start_ms != previous_end or shot.end_ms <= shot.start_ms:
            raise SceneDetectionError("shot timeline contains a gap, overlap or empty shot")
        if not math.isfinite(shot.complexity_score) or not 0 <= shot.complexity_score <= 1:
            raise SceneDetectionError("shot complexity score is not finite and bounded")
        previous_end = shot.end_ms
