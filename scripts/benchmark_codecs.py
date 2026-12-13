#!/usr/bin/env python3
"""Repeatable matched-VMAF CPU benchmark for H.264, HEVC and AV1 encoders.

The input corpus must contain media that the operator is licensed to benchmark.
Synthetic correctness fixtures are intentionally not treated as representative
perceptual-quality evidence.
"""

import argparse
import hashlib
import importlib.util
import json
import math
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
VIDEO_STREAMING_ROOT = REPOSITORY_ROOT / "video-streaming"
if str(VIDEO_STREAMING_ROOT) not in sys.path:
    sys.path.insert(0, str(VIDEO_STREAMING_ROOT))

from video_streaming.execution.process_control import run_cancellable_process


CODECS = (
    {
        "codec": "h264",
        "encoder": "libx264",
        "preset": "medium",
        "crf_min": 18,
        "crf_max": 40,
    },
    {
        "codec": "hevc",
        "encoder": "libx265",
        "preset": "medium",
        "crf_min": 20,
        "crf_max": 42,
    },
    {
        "codec": "av1",
        "encoder": "libsvtav1",
        "preset": "6",
        "crf_min": 24,
        "crf_max": 50,
    },
)

BENCHMARK_SCHEMA_VERSION = 1
EXCLUDED_COST_DIMENSIONS = [
    "gpu_compute",
    "network_egress",
    "provider_storage_billing",
    "provider_transcoding_billing",
    "worker_idle_and_control_plane",
]


class BenchmarkError(RuntimeError):
    """Raised when a benchmark cannot produce an auditable measurement."""


def validate_corpus_rights_manifest(data):
    """Fail closed unless every source has an approved, current rights record."""
    validator_path = VIDEO_STREAMING_ROOT / "tools" / "validate_codec_corpus_manifest.py"
    spec = importlib.util.spec_from_file_location(
        "video_service_codec_corpus_validator", str(validator_path)
    )
    if spec is None or spec.loader is None:
        raise BenchmarkError("Codec corpus rights validator is unavailable")
    validator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(validator)
    errors = validator.validate_manifest(data)
    if errors:
        raise BenchmarkError(
            "Invalid licensed corpus manifest: " + "; ".join(errors)
        )


def canonical_sha256(payload):
    """Hash a JSON-compatible configuration independently of key ordering."""
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def ensure_output_paths_available(output_dir):
    """Refuse to destroy an earlier run's evidence."""
    raw_path = Path(output_dir) / "measurements.jsonl"
    report_path = Path(output_dir) / "benchmark-report.json"
    existing = [str(path) for path in (raw_path, report_path) if path.exists()]
    if existing:
        raise BenchmarkError(
            "Benchmark output already exists; choose a new output directory: "
            + ", ".join(existing)
        )


def maximum_available(values):
    """Return the maximum observed numeric value, preserving zero and unknowns."""
    return max((value for value in values if value is not None), default=None)


def resource_measurement_coverage(measurements):
    """Classify each resource dimension using actual recorded observations."""
    dimensions = {
        "encode_wall_seconds": "encode_wall_seconds",
        "encode_cpu_seconds": "encode_cpu_seconds",
        "encode_peak_memory_bytes": "encode_peak_memory_bytes",
        "output_storage_bytes": "output_bytes",
        "output_bitrate": "output_bitrate",
    }
    observations = list(measurements)
    total = len(observations)
    coverage = {}
    for dimension, field in dimensions.items():
        measured = sum(item.get(field) is not None for item in observations)
        status = (
            "unavailable" if measured == 0 else
            "fully_measured" if measured == total else
            "partially_measured"
        )
        coverage[dimension] = {
            "status": status,
            "measured_observations": measured,
            "total_observations": total,
        }
    return coverage


def resource_measurement_fields(cpu_seconds, peak_memory_bytes,
                                 output_bytes, output_bitrate):
    """Return explicit measured/unknown resource dimensions; unknown is not zero."""
    return {
        "encode_cpu_seconds": cpu_seconds,
        "encode_peak_memory_bytes": peak_memory_bytes,
        "processing_latency_seconds": None,
        "output_storage_bytes": output_bytes,
        "gpu_compute_seconds": None,
        "gpu_utilization_percent": None,
        "scratch_peak_bytes": None,
        "resource_coverage": {
            "cpu_seconds": cpu_seconds is not None,
            "peak_memory_bytes": peak_memory_bytes is not None,
            "output_storage_bytes": output_bytes is not None,
            "output_bitrate": output_bitrate is not None,
            "gpu_compute_seconds": False,
            "gpu_utilization_percent": False,
            "scratch_peak_bytes": False,
        },
        "gpu_measurement_status": "not_measured_software_encoder",
    }


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(manifest_path):
    """Load a rights-approved corpus manifest and resolve pre-acquired media."""
    manifest_path = Path(manifest_path).expanduser().resolve()
    if not manifest_path.is_file():
        raise BenchmarkError("Source manifest does not exist: {}".format(manifest_path))

    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BenchmarkError("Could not parse source manifest")

    validate_corpus_rights_manifest(data)
    corpus_id = data["corpus_id"]
    normalized = []
    for item in data["sources"]:
        source_id = item["source_id"]
        content_class = str(item.get("content_class") or item["asset_type"]).strip()
        if not content_class:
            raise BenchmarkError(
                "Source {} requires a non-empty content_class".format(source_id)
            )
        if item.get("expires_at") and date.fromisoformat(
                item["expires_at"]) < date.today():
            raise BenchmarkError(
                "Corpus rights approval has expired for source {}".format(source_id)
            )

        # Media is never downloaded by this tool. The operator must supply an
        # already-acquired local file whose hash matches the approved record.
        local_path = item.get("local_path")
        if not isinstance(local_path, str) or not local_path.strip():
            raise BenchmarkError(
                "Source {} requires a pre-acquired local_path".format(source_id)
            )
        source_path = Path(local_path).expanduser()
        if not source_path.is_absolute():
            source_path = manifest_path.parent / source_path
        source_path = source_path.resolve()
        if not source_path.is_file():
            raise BenchmarkError(
                "Source media is missing for source {}".format(source_id)
            )
        source_hash = sha256_file(source_path)
        expected_hash = item["sha256"].lower()
        if expected_hash != source_hash:
            raise BenchmarkError(
                "SHA-256 mismatch for source {}".format(source_id)
            )

        normalized.append({
            "id": source_id,
            "path": str(source_path),
            "content_class": content_class,
            "license": item["license_spdx_id"],
            "sha256": source_hash,
            "source_uri": item["source_uri"],
            "asset_type": item["asset_type"],
            "license_url": item["license_url"],
            "license_text_uri": item.get("license_text_uri"),
            "license_text_sha256": item.get("license_text_sha256"),
            "rights_holder": item["rights_holder"],
            "attribution": item["attribution"],
            "approved_by": item["approved_by"],
            "approval_reference": item["approval_reference"],
            "acquired_at": item["acquired_at"],
            "expires_at": item.get("expires_at"),
            "redistribution_allowed": item["redistribution_allowed"],
            "derivatives_allowed": item["derivatives_allowed"],
        })

    return {
        "schema_version": 1,
        "dataset_id": corpus_id,
        "corpus_id": corpus_id,
        "purpose": data["purpose"],
        "approved_for_ci": data["approved_for_ci"],
        "approved_by": data["approved_by"],
        "approval_reference": data["approval_reference"],
        "manifest_path": str(manifest_path),
        "manifest_sha256": sha256_file(manifest_path),
        "sources": normalized,
    }


def run_command(command, timeout_seconds):
    try:
        result = subprocess.run(
            command,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise BenchmarkError(
            "Command exceeded {} seconds: {}".format(timeout_seconds, command[0])
        ) from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise BenchmarkError(
            "Command failed ({}): {}\n{}".format(
                exc.returncode, " ".join(str(part) for part in command), detail[-4000:]
            )
        ) from exc
    return result


def discover_environment(ffmpeg_path, ffprobe_path, vmaf_model):
    version_output = run_command(
        [ffmpeg_path, "-version"], timeout_seconds=30
    ).stdout
    version = version_output.splitlines()[0]
    build_config = run_command(
        [ffmpeg_path, "-buildconf"], timeout_seconds=30
    ).stdout
    encoders = run_command(
        [ffmpeg_path, "-hide_banner", "-encoders"], timeout_seconds=30
    ).stdout
    decoders = run_command(
        [ffmpeg_path, "-hide_banner", "-decoders"], timeout_seconds=30
    ).stdout
    filters = run_command(
        [ffmpeg_path, "-hide_banner", "-filters"], timeout_seconds=30
    ).stdout
    ffprobe_version_output = run_command(
        [ffprobe_path, "-version"], timeout_seconds=30
    ).stdout
    if "libvmaf" not in filters:
        raise BenchmarkError(
            "This FFmpeg build has no libvmaf filter. Use a pinned FFmpeg build "
            "compiled with libvmaf; do not substitute SSIM/PSNR for this run."
        )

    missing = [
        item["encoder"] for item in CODECS
        if item["encoder"] not in encoders
    ]
    if missing:
        raise BenchmarkError(
            "FFmpeg is missing required encoders: {}".format(", ".join(missing))
        )
    if "libdav1d" not in decoders:
        raise BenchmarkError(
            "FFmpeg is missing the required libdav1d AV1 decoder. "
            "Use a pinned FFmpeg build compiled with libdav1d so AV1 output "
            "can be decoded consistently for VMAF scoring."
        )

    gpu = None
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            gpu = run_command([
                nvidia_smi,
                "--query-gpu=name,driver_version,memory.total",
                "--format=csv,noheader",
            ], timeout_seconds=10).stdout.strip()
        except BenchmarkError:
            gpu = "nvidia-smi available but GPU metadata query failed"

    build_hash = hashlib.sha256(build_config.encode("utf-8")).hexdigest()
    return {
        "ffmpeg_version": version,
        "ffmpeg_version_output_sha256": hashlib.sha256(
            version_output.encode("utf-8")
        ).hexdigest(),
        "ffmpeg_build_config_sha256": build_hash,
        "ffmpeg_encoder_registry_sha256": hashlib.sha256(
            encoders.encode("utf-8")
        ).hexdigest(),
        "ffmpeg_decoder_registry_sha256": hashlib.sha256(
            decoders.encode("utf-8")
        ).hexdigest(),
        "ffmpeg_filter_registry_sha256": hashlib.sha256(
            filters.encode("utf-8")
        ).hexdigest(),
        "ffprobe_version": ffprobe_version_output.splitlines()[0],
        "ffprobe_version_output_sha256": hashlib.sha256(
            ffprobe_version_output.encode("utf-8")
        ).hexdigest(),
        "vmaf_filter": "libvmaf",
        "vmaf_model": vmaf_model,
        "cpu": {
            "processor": platform.processor() or platform.machine(),
            "platform": platform.platform(),
            "logical_cores": os.cpu_count(),
        },
        "gpu": gpu,
        "execution_mode": "software_encoders_cpu_measurement",
    }


def probe_media(ffprobe_path, media_path, timeout_seconds):
    result = run_command([
        ffprobe_path,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height,avg_frame_rate,codec_name:"
                        "format=duration,bit_rate,size",
        "-of", "json",
        str(media_path),
    ], timeout_seconds)
    document = json.loads(result.stdout)
    streams = document.get("streams", [])
    if len(streams) != 1:
        raise BenchmarkError(
            "Expected exactly one video stream in {}".format(media_path)
        )
    info = document.get("format", {})
    duration = float(info.get("duration") or 0)
    if not math.isfinite(duration) or duration <= 0:
        raise BenchmarkError("Invalid source duration: {}".format(media_path))
    return {
        "width": int(streams[0].get("width") or 0),
        "height": int(streams[0].get("height") or 0),
        "frame_rate": streams[0].get("avg_frame_rate"),
        "duration_seconds": duration,
        "bit_rate": (
            int(info["bit_rate"]) if info.get("bit_rate") else None
        ),
        "codec": streams[0].get("codec_name"),
    }


def measure_vmaf(ffmpeg_path, distorted_path, reference_path,
                 vmaf_model, output_log, timeout_seconds,
                 distorted_decoder=None):
    filter_graph = (
        "[0:v:0]setpts=PTS-STARTPTS[dist];"
        "[1:v:0]setpts=PTS-STARTPTS[ref];"
        "[dist][ref]libvmaf=model=version={}:log_fmt=json:log_path={}"
    ).format(vmaf_model, output_log)
    command = [ffmpeg_path, "-hide_banner", "-nostats"]
    if distorted_decoder:
        # Force the pinned software AV1 decoder for the encoded input. The
        # reference input keeps FFmpeg's normal decoder selection.
        command.extend(["-c:v", distorted_decoder])
    command.extend([
        "-i", str(distorted_path),
        "-i", str(reference_path),
        "-lavfi", filter_graph,
        "-f", "null",
        "-",
    ])
    run_command(command, timeout_seconds)
    try:
        document = json.loads(Path(output_log).read_text(encoding="utf-8"))
        metric = document["pooled_metrics"]["vmaf"]
        score = float(metric.get("mean"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BenchmarkError("Could not read pooled VMAF result: {}".format(exc))
    if not math.isfinite(score):
        raise BenchmarkError("VMAF returned a non-finite score")
    return score


def encode_and_score(source, source_info, codec, crf, ffmpeg_path,
                     ffprobe_path, vmaf_model, temp_dir, timeout_seconds):
    output_path = Path(temp_dir) / (
        "{}-crf-{}-{}.mp4".format(codec["codec"], crf, uuid.uuid4().hex[:8])
    )
    encode_command = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-i", source["path"],
        "-map", "0:v:0",
        "-an", "-sn", "-dn",
        "-c:v", codec["encoder"],
        "-preset", codec["preset"],
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(output_path),
    ]

    usage_samples = []
    started = time.monotonic()
    run_cancellable_process(
        encode_command,
        timeout_seconds=timeout_seconds,
        poll_interval=0.1,
        on_usage=usage_samples.append,
    )
    encode_wall_seconds = time.monotonic() - started
    cpu_seconds = maximum_available(
        item["cpu_seconds"] for item in usage_samples
    )
    peak_memory_bytes = maximum_available(
        item["peak_memory_bytes"] for item in usage_samples
    )

    output_info = probe_media(ffprobe_path, output_path, timeout_seconds)
    output_bytes = output_path.stat().st_size
    vmaf_log = Path(temp_dir) / (
        "{}-crf-{}-{}.vmaf.json".format(codec["codec"], crf, uuid.uuid4().hex[:8])
    )
    vmaf = measure_vmaf(
        ffmpeg_path,
        output_path,
        source["path"],
        vmaf_model,
        vmaf_log,
        timeout_seconds,
        distorted_decoder=(
            "libdav1d" if codec["codec"] == "av1" else None
        ),
    )
    resources = resource_measurement_fields(
        cpu_seconds, peak_memory_bytes, output_bytes, output_info.get("bit_rate")
    )
    resources["processing_latency_seconds"] = encode_wall_seconds
    return {
        "codec": codec["codec"],
        "encoder": codec["encoder"],
        "preset": codec["preset"],
        "crf": crf,
        "vmaf": vmaf,
        "encode_wall_seconds": encode_wall_seconds,
        **resources,
        "output_sha256": sha256_file(output_path),
        "input_duration_seconds": source_info["duration_seconds"],
        "throughput_x_realtime": (
            source_info["duration_seconds"] / encode_wall_seconds
            if encode_wall_seconds > 0 else None
        ),
        "output_bytes": output_bytes,
        "output_bitrate": output_info.get("bit_rate"),
        "output_codec": output_info.get("codec"),
        "output_width": output_info.get("width"),
        "output_height": output_info.get("height"),
    }


def median_or_none(values):
    clean = [float(value) for value in values if value is not None]
    return statistics.median(clean) if clean else None


def run_benchmark(args):
    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    if not ffmpeg_path or not ffprobe_path:
        raise BenchmarkError("FFmpeg and FFprobe must both be available on PATH")
    if args.repetitions < 1:
        raise BenchmarkError("--repetitions must be at least 1")
    if args.max_crf_evaluations < 1:
        raise BenchmarkError("--max-crf-evaluations must be at least 1")
    if not (0 < args.target_vmaf <= 100):
        raise BenchmarkError("--target-vmaf must be greater than 0 and at most 100")

    manifest = load_manifest(args.manifest)
    environment = discover_environment(
        ffmpeg_path, ffprobe_path, args.vmaf_model
    )
    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    ensure_output_paths_available(output_dir)
    raw_path = output_dir / "measurements.jsonl"
    report_path = output_dir / "benchmark-report.json"
    summaries = []
    run_id = uuid.uuid4().hex
    configuration = {
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "dataset_id": manifest["dataset_id"],
        "manifest_sha256": manifest["manifest_sha256"],
        "sources": [
            {"id": item["id"], "sha256": item["sha256"],
             "content_class": item["content_class"]}
            for item in manifest["sources"]
        ],
        "target_vmaf": args.target_vmaf,
        "vmaf_model": args.vmaf_model,
        "repetitions": args.repetitions,
        "max_crf_evaluations": args.max_crf_evaluations,
        "timeout_seconds": args.timeout_seconds,
        "codecs": list(CODECS),
    }
    configuration_sha256 = canonical_sha256(configuration)
    environment_sha256 = canonical_sha256(environment)

    with raw_path.open("x", encoding="utf-8") as raw:
        def record(payload):
            payload.update({
                "run_id": run_id,
                "configuration_sha256": configuration_sha256,
                "environment_sha256": environment_sha256,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
            })
            raw.write(json.dumps(payload, sort_keys=True) + "\n")
            raw.flush()
            os.fsync(raw.fileno())

        for source in manifest["sources"]:
            source_info = probe_media(
                ffprobe_path, source["path"], args.timeout_seconds
            )
            source_result = {
                "source_id": source["id"],
                "source_sha256": source["sha256"],
                "content_class": source["content_class"],
                "asset_type": source["asset_type"],
                "source_uri": source["source_uri"],
                "license": source["license"],
                "license_url": source["license_url"],
                "license_text_uri": source["license_text_uri"],
                "license_text_sha256": source["license_text_sha256"],
                "rights_holder": source["rights_holder"],
                "attribution": source["attribution"],
                "approved_by": source["approved_by"],
                "approval_reference": source["approval_reference"],
                "acquired_at": source["acquired_at"],
                "expires_at": source["expires_at"],
                "redistribution_allowed": source["redistribution_allowed"],
                "derivatives_allowed": source["derivatives_allowed"],
                "source_info": source_info,
                "codecs": [],
            }

            for codec in CODECS:
                low, high = codec["crf_min"], codec["crf_max"]
                search_trials = []
                qualifying = []
                for iteration in range(args.max_crf_evaluations):
                    if low > high:
                        break
                    crf = (low + high) // 2
                    with tempfile.TemporaryDirectory(
                        prefix="codec-bench-search-"
                    ) as temp_dir:
                        measurement = encode_and_score(
                            source, source_info, codec, crf,
                            ffmpeg_path, ffprobe_path, args.vmaf_model,
                            temp_dir, args.timeout_seconds,
                        )
                    measurement.update({
                        "phase": "quality_search",
                        "source_id": source["id"],
                        "source_sha256": source["sha256"],
                        "iteration": iteration + 1,
                        "target_vmaf": args.target_vmaf,
                    })
                    search_trials.append(measurement)
                    record(measurement)

                    if measurement["vmaf"] >= args.target_vmaf:
                        qualifying.append(measurement)
                        low = crf + 1
                    else:
                        high = crf - 1

                if qualifying:
                    selected = max(qualifying, key=lambda item: item["crf"])
                    target_achieved = True
                else:
                    selected = max(search_trials, key=lambda item: item["vmaf"])
                    target_achieved = False

                repeated = []
                for repetition in range(args.repetitions):
                    with tempfile.TemporaryDirectory(
                        prefix="codec-bench-repeat-"
                    ) as temp_dir:
                        measurement = encode_and_score(
                            source, source_info, codec,
                            selected["crf"], ffmpeg_path, ffprobe_path,
                            args.vmaf_model, temp_dir, args.timeout_seconds,
                        )
                    measurement.update({
                        "phase": "selected_crf_repetition",
                        "source_id": source["id"],
                        "source_sha256": source["sha256"],
                        "repetition": repetition + 1,
                        "target_vmaf": args.target_vmaf,
                    })
                    repeated.append(measurement)
                    record(measurement)

                summary = {
                    "codec": codec["codec"],
                    "encoder": codec["encoder"],
                    "preset": codec["preset"],
                    "selected_crf": selected["crf"],
                    "target_vmaf": args.target_vmaf,
                    "target_achieved": target_achieved,
                    "search_evaluations": len(search_trials),
                    "repetitions": len(repeated),
                    "median_vmaf": median_or_none(
                        item["vmaf"] for item in repeated
                    ),
                    "vmaf_population_stddev": (
                        statistics.pstdev(item["vmaf"] for item in repeated)
                        if len(repeated) > 1 else 0.0
                    ),
                    "median_encode_wall_seconds": median_or_none(
                        item["encode_wall_seconds"] for item in repeated
                    ),
                    "encode_wall_population_stddev": (
                        statistics.pstdev(
                            item["encode_wall_seconds"] for item in repeated
                        ) if len(repeated) > 1 else 0.0
                    ),
                    "median_encode_cpu_seconds": median_or_none(
                        item["encode_cpu_seconds"] for item in repeated
                    ),
                    "median_output_bytes": median_or_none(
                        item["output_bytes"] for item in repeated
                    ),
                    "median_output_bitrate": median_or_none(
                        item["output_bitrate"] for item in repeated
                    ),
                    "search_trials": search_trials,
                    "repetitions_raw": repeated,
                }
                source_result["codecs"].append(summary)

            summaries.append(source_result)

    all_measurements = [
        measurement
        for source in summaries
        for codec_summary in source["codecs"]
        for measurement in (
            codec_summary["search_trials"] + codec_summary["repetitions_raw"]
        )
    ]
    resource_coverage = resource_measurement_coverage(all_measurements)
    measured_dimensions = [
        dimension for dimension, coverage in resource_coverage.items()
        if coverage["measured_observations"] > 0
    ]
    partially_measured_dimensions = [
        dimension for dimension, coverage in resource_coverage.items()
        if coverage["status"] == "partially_measured"
    ]
    unavailable_dimensions = [
        dimension for dimension, coverage in resource_coverage.items()
        if coverage["status"] == "unavailable"
    ]

    report = {
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "benchmark_id": "matched-vmaf-codec-cost-v1",
        "run_id": run_id,
        "configuration": configuration,
        "configuration_sha256": configuration_sha256,
        "environment_sha256": environment_sha256,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target_vmaf": args.target_vmaf,
        "vmaf_model": args.vmaf_model,
        "repetitions": args.repetitions,
        "max_crf_evaluations": args.max_crf_evaluations,
        "dataset": manifest,
        "environment": environment,
        "measurements_file": str(raw_path),
        "excluded_cost_dimensions": EXCLUDED_COST_DIMENSIONS,
        "cost_coverage": {
            "provider_cost_estimated": False,
            "provider_billing_reconciled": False,
            "measured_resource_dimensions": measured_dimensions,
            "partially_measured_dimensions": partially_measured_dimensions,
            "unmeasured_dimensions": (
                unavailable_dimensions + EXCLUDED_COST_DIMENSIONS + [
                    "scratch_peak_bytes", "gpu_utilization_percent",
                    "gpu_compute_seconds", "queue_wait", "worker_idle_time"
                ]
            ),
            "measurement_coverage": resource_coverage,
            "interpretation": (
                "Resource measurements only; no provider billing or complete "
                "cost total is inferred by this benchmark."
            ),
        },
        "resource_measurement_policy": {
            "unknown_values_are_null": True,
            "software_encoder_gpu_usage": "not_measured",
            "output_storage_bytes": "encoded output file size; not provider retention billing",
            "processing_latency_seconds": "encode wall-clock duration",
        },
        "decision_policy": (
            "No encoder default is selected automatically. Compare only results "
            "that reached the same VMAF target and review compatibility and "
            "variance before changing production policy."
        ),
        "results": summaries,
    }
    with report_path.open("x", encoding="utf-8") as report_file:
        report_file.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
        report_file.flush()
        os.fsync(report_file.fileno())
    return report_path, raw_path, summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--target-vmaf", type=float, default=93.0)
    parser.add_argument("--vmaf-model", default="vmaf_v0.6.1")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--max-crf-evaluations", type=int, default=7)
    parser.add_argument("--timeout-seconds", type=int, default=3600)
    args = parser.parse_args()

    report_path, raw_path, summaries = run_benchmark(args)
    print(json.dumps({
        "report": str(report_path),
        "raw_measurements": str(raw_path),
        "source_count": len(summaries),
        "codec_count": len(CODECS),
        "all_targets_achieved": all(
            codec["target_achieved"]
            for source in summaries
            for codec in source["codecs"]
        ),
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, BenchmarkError, subprocess.TimeoutExpired) as exc:
        print("Codec benchmark failed: {}".format(exc), file=sys.stderr)
        sys.exit(1)
