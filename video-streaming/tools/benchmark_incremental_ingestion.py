#!/usr/bin/env python3
"""Measure whole-file upload against durable incremental ingestion.

This is an operator-run measurement tool, not a rollout gate by itself. It
requires a rights-approved ingestion corpus and dedicated PostgreSQL/S3
resources. It never downloads media, creates/deletes buckets, or removes
benchmark objects/rows. The current runner uses one process with bounded upload
threads; multi-process fairness and deployed-provider acceptance remain
separate measurements.
"""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date
import functools
import hashlib
import json
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
VIDEO_STREAMING_ROOT = REPOSITORY_ROOT / "video-streaming"
if str(VIDEO_STREAMING_ROOT) not in sys.path:
    sys.path.insert(0, str(VIDEO_STREAMING_ROOT))

import boto3
import botocore
from botocore.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from video_streaming import settings
from video_streaming.workflows.artifact_store import (
    S3ArtifactStore,
    parse_artifact_uri,
)
from video_streaming.workflows.incremental_ingestion import (
    IngestionBackpressure,
    IncrementalIngestionService,
    InputContract,
)
from video_streaming.workflows.repository import JobRecord


SOURCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_SOURCE_BYTES = 20 * 1024 * 1024 * 1024
MAX_SINGLE_PUT_BYTES = 5_000_000_000
MAX_CHUNK_BYTES = 64 * 1024 * 1024
MAX_IN_FLIGHT_UPLOAD_BYTES = 512 * 1024 * 1024
MAX_UPLOAD_WORKERS = 256
MAX_REPETITIONS = 100
MAX_BACKPRESSURE_TIMEOUT_SECONDS = 3600
PEAK_RSS_SAMPLE_INTERVAL_SECONDS = 0.05


class BenchmarkError(RuntimeError):
    """Raised when a benchmark cannot produce auditable evidence."""


def _current_rss_bytes():
    """Return this process's resident set size on supported local platforms."""
    system = platform.system()
    if system == "Linux":
        fields = Path("/proc/self/statm").read_text(encoding="ascii").split()
        if len(fields) < 2:
            return None
        return int(fields[1]) * int(os.sysconf("SC_PAGE_SIZE"))
    if system == "Darwin":
        result = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(os.getpid())],
            check=True,
            capture_output=True,
            text=True,
            timeout=1,
        )
        value = result.stdout.strip()
        return int(value) * 1024 if value else None
    return None


class PeakRssSampler:
    """Sample process RSS during one benchmark trial (not a hard peak guarantee)."""

    def __init__(self, interval_seconds=PEAK_RSS_SAMPLE_INTERVAL_SECONDS):
        self.interval_seconds = interval_seconds
        self.peak_rss_bytes = None
        self.sample_count = 0
        self._stop_event = threading.Event()
        self._thread = None

    def _sample(self):
        try:
            value = _current_rss_bytes()
        except (OSError, subprocess.SubprocessError, ValueError):
            value = None
        if isinstance(value, int) and value > 0:
            self.peak_rss_bytes = (
                value if self.peak_rss_bytes is None
                else max(self.peak_rss_bytes, value)
            )
            self.sample_count += 1

    def _run(self):
        while not self._stop_event.wait(self.interval_seconds):
            self._sample()

    def start(self):
        self._sample()
        self._thread = threading.Thread(
            target=self._run,
            name="ingestion-benchmark-rss",
            daemon=True,
        )
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, self.interval_seconds * 4))
        self._sample()
        return {
            "peak_rss_bytes": self.peak_rss_bytes,
            "peak_rss_status": (
                "sampled" if self.peak_rss_bytes is not None else "unavailable"
            ),
            "peak_rss_samples": self.sample_count,
            "peak_rss_sampling_interval_ms": int(
                self.interval_seconds * 1000
            ),
        }


def measure_peak_rss(function):
    """Attach sampled per-trial process RSS without hiding trial exceptions."""
    @functools.wraps(function)
    def measured(*args, **kwargs):
        sampler = PeakRssSampler()
        sampler.start()
        try:
            sample = function(*args, **kwargs)
        finally:
            metrics = sampler.stop()
        sample.update(metrics)
        return sample
    return measured


def canonical_sha256(value):
    payload = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _https_reference(value, field):
    if not isinstance(value, str) or not value.strip():
        raise BenchmarkError("{} is required".format(field))
    parsed = urlparse(value)
    if (
        parsed.scheme != "https" or not parsed.netloc
        or parsed.username or parsed.password or parsed.query or parsed.fragment
    ):
        raise BenchmarkError("{} must be a clean HTTPS reference".format(field))



def probe_media_metadata(source_path):
    """Read container and duration with ffprobe; fail closed if unavailable."""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=format_name,duration", "-of", "json", str(source_path)],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30,
        )
        media_format = (json.loads(result.stdout).get("format") or {})
        names = media_format.get("format_name")
        duration = float(media_format.get("duration"))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, json.JSONDecodeError):
        raise BenchmarkError("ffprobe could not verify media metadata for {}".format(source_path))
    if not isinstance(names, str) or not names or not math.isfinite(duration) or duration <= 0:
        raise BenchmarkError("ffprobe returned incomplete media metadata for {}".format(source_path))
    return {"container_names": [name.strip().lower() for name in names.split(",")], "duration_seconds": duration}


def validate_expected_metadata(source_path, expected):
    if not isinstance(expected, dict) or set(expected) != {"container", "duration_seconds"}:
        raise BenchmarkError("expected_metadata must contain only container and duration_seconds")
    container = expected.get("container")
    duration = expected.get("duration_seconds")
    if not isinstance(container, str) or not container.strip():
        raise BenchmarkError("expected_metadata.container must be non-empty text")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(float(duration)) or float(duration) <= 0:
        raise BenchmarkError("expected_metadata.duration_seconds must be finite and positive")
    actual = probe_media_metadata(source_path)
    expected_container = container.strip().lower()
    aliases = {"mp4": {"mov", "mp4", "m4a", "3gp", "3g2", "mj2"}, "mkv": {"matroska", "webm"}}
    accepted = aliases.get(expected_container, {expected_container})
    if not accepted.intersection(actual["container_names"]):
        raise BenchmarkError("media container metadata mismatch for {}".format(source_path))
    if not math.isclose(actual["duration_seconds"], float(duration), rel_tol=0.01, abs_tol=0.05):
        raise BenchmarkError("media duration metadata mismatch for {}".format(source_path))


def load_manifest(manifest_path):
    """Load a source-specific rights manifest and verify pre-acquired bytes."""
    manifest_path = Path(manifest_path).expanduser()
    if manifest_path.is_symlink():
        raise BenchmarkError("manifest must not be a symlink")
    manifest_path = manifest_path.resolve()
    if not manifest_path.is_file():
        raise BenchmarkError("manifest must be an existing regular file")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BenchmarkError("manifest could not be read as JSON")

    if not isinstance(data, dict):
        raise BenchmarkError("manifest top-level value must be an object")
    if data.get("schema_version") != 1:
        raise BenchmarkError("unsupported ingestion corpus manifest schema")
    if data.get("purpose") != "incremental_ingestion_benchmark":
        raise BenchmarkError("manifest purpose must be incremental_ingestion_benchmark")
    if data.get("approved_for_benchmark") is not True:
        raise BenchmarkError("corpus is not approved for benchmark use")
    if not isinstance(data.get("corpus_id"), str) or not data["corpus_id"].strip():
        raise BenchmarkError("corpus_id is required")
    if not isinstance(data.get("approved_by"), str) or not data["approved_by"].strip():
        raise BenchmarkError("corpus approver is required")
    _https_reference(data.get("approval_reference"), "corpus approval_reference")
    sources = data.get("sources")
    if not isinstance(sources, list) or not sources:
        raise BenchmarkError("manifest must contain at least one source")

    normalized = []
    seen = set()
    for item in sources:
        if not isinstance(item, dict):
            raise BenchmarkError("each source must be an object")
        source_id = item.get("source_id")
        if not isinstance(source_id, str) or not SOURCE_ID.fullmatch(source_id):
            raise BenchmarkError("source_id must be a bounded safe identifier")
        if source_id in seen:
            raise BenchmarkError("duplicate source_id: {}".format(source_id))
        seen.add(source_id)
        for field in (
            "license_spdx_id", "rights_holder", "attribution", "approved_by",
            "content_class", "source_uri", "local_path", "acquired_at",
        ):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise BenchmarkError("{} is required for {}".format(field, source_id))
        if item["license_spdx_id"].strip().upper() in {"NOASSERTION", "NONE", "UNLICENSED"}:
            raise BenchmarkError("source license is not an affirmative grant: {}".format(source_id))
        _https_reference(item.get("source_uri"), "source_uri")
        _https_reference(item.get("license_url"), "license_url")
        _https_reference(item.get("approval_reference"), "source approval_reference")
        if item.get("ci_use_allowed") is not True:
            raise BenchmarkError("CI-use permission is not approved for {}".format(source_id))
        if item.get("processing_allowed") is not True:
            raise BenchmarkError("processing permission is not approved for {}".format(source_id))
        if item.get("storage_use_allowed") is not True:
            raise BenchmarkError("storage permission is not approved for {}".format(source_id))
        if item.get("derivatives_allowed") is not True:
            raise BenchmarkError("derivative permission is not approved for {}".format(source_id))
        try:
            acquired_at = date.fromisoformat(item["acquired_at"])
        except (TypeError, ValueError):
            raise BenchmarkError("acquired_at must be an ISO date")
        if acquired_at > date.today():
            raise BenchmarkError("acquired_at cannot be in the future")
        if item.get("expires_at"):
            try:
                expiry = date.fromisoformat(item["expires_at"])
            except (TypeError, ValueError):
                raise BenchmarkError("expires_at must be an ISO date")
            if expiry < date.today():
                raise BenchmarkError("rights approval has expired for {}".format(source_id))
        expected_hash = item.get("sha256")
        if not isinstance(expected_hash, str) or not SHA256.fullmatch(expected_hash):
            raise BenchmarkError("sha256 must be lowercase SHA-256 for {}".format(source_id))
        source_path = Path(item["local_path"]).expanduser()
        if not source_path.is_absolute():
            source_path = manifest_path.parent / source_path
        if source_path.is_symlink():
            raise BenchmarkError("source media must not be a symlink: {}".format(source_id))
        source_path = source_path.resolve()
        if not source_path.is_file():
            raise BenchmarkError("pre-acquired source is missing: {}".format(source_id))
        size_bytes = source_path.stat().st_size
        declared_size = item.get("source_length_bytes")
        if (
            isinstance(declared_size, bool)
            or not isinstance(declared_size, int)
            or declared_size != size_bytes
        ):
            raise BenchmarkError("source_length_bytes must match the pre-acquired file for {}".format(source_id))
        expected_segment_count = item.get("expected_segment_count")
        if (
            isinstance(expected_segment_count, bool)
            or not isinstance(expected_segment_count, int)
            or expected_segment_count < 1
        ):
            raise BenchmarkError("expected_segment_count must be a positive integer for {}".format(source_id))
        expected_metadata = item.get("expected_metadata")
        if not isinstance(expected_metadata, dict) or not expected_metadata:
            raise BenchmarkError("non-empty expected_metadata is required for {}".format(source_id))
        if size_bytes < 1 or size_bytes > min(MAX_SOURCE_BYTES, MAX_SINGLE_PUT_BYTES):
            raise BenchmarkError("source size is outside the supported bound: {}".format(source_id))
        actual_hash = sha256_file(source_path)
        if actual_hash != expected_hash:
            raise BenchmarkError("source SHA-256 mismatch: {}".format(source_id))
        validate_expected_metadata(source_path, expected_metadata)
        normalized.append({
            "source_id": source_id,
            "path": str(source_path),
            "size_bytes": size_bytes,
            "source_length_bytes": size_bytes,
            "expected_segment_count": expected_segment_count,
            "expected_metadata": expected_metadata,
            "sha256": actual_hash,
            "content_class": item["content_class"].strip(),
            "license_spdx_id": item["license_spdx_id"].strip(),
            "license_url": item["license_url"],
            "rights_holder": item["rights_holder"].strip(),
            "attribution": item["attribution"].strip(),
            "source_uri": item["source_uri"],
            "approved_by": item["approved_by"].strip(),
            "approval_reference": item["approval_reference"],
            "ci_use_allowed": item["ci_use_allowed"],
            "processing_allowed": item["processing_allowed"],
            "storage_use_allowed": item["storage_use_allowed"],
            "derivatives_allowed": item["derivatives_allowed"],
            "acquired_at": item["acquired_at"],
            "expires_at": item.get("expires_at"),
        })
    return data, normalized, sha256_file(manifest_path)


def percentile(values, probability):
    ordered = sorted(float(value) for value in values if value is not None)
    if not ordered:
        return None
    rank = max(1, int(math.ceil(probability * len(ordered))))
    return ordered[rank - 1]


def summarize(values):
    observed = [float(value) for value in values if value is not None]
    if not observed:
        return {
            "status": "unavailable",
            "observations": 0,
            "p50": None,
            "p95": None,
        }
    return {
        "status": "measured",
        "observations": len(observed),
        "p50": statistics.median(observed),
        "p95": percentile(observed, 0.95),
    }


def _create_benchmark_job(engine, run_id, source_id, repetition, source_hash):
    job_id = str(uuid.uuid4())
    Session = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    with Session.begin() as session:
        session.add(JobRecord(
            id=job_id,
            idempotency_key="ingestion-benchmark:{}:{}:{}".format(
                run_id, source_id, repetition
            ),
            request_hash=source_hash,
            reference_id="ingestion-benchmark:{}:{}".format(run_id, source_id),
        ))
    return job_id


def _head_size(store, uri):
    bucket, key = parse_artifact_uri(uri)
    response = store.client.head_object(Bucket=bucket, Key=key)
    return int(response["ContentLength"])


@measure_peak_rss
def run_baseline(store, source, run_id, repetition):
    """Whole-file upload plus checksum-verified read-back."""
    attempt_id = uuid.uuid4().hex
    logical_key = "benchmark/{}/{}/source".format(run_id, source["source_id"])
    wall_started = time.perf_counter()
    cpu_started = time.process_time()
    result = store.put_file(
        source["path"], logical_key, attempt_id,
        media_type="application/octet-stream",
    )
    with tempfile.TemporaryDirectory(prefix="ingestion-benchmark-readback-") as directory:
        destination = str(Path(directory) / "source")
        readback = store.download_file(
            result["uri"], destination, expected_sha256=source["sha256"],
        )
    wall_seconds = time.perf_counter() - wall_started
    cpu_seconds = time.process_time() - cpu_started
    if (
        result["size_bytes"] != source["size_bytes"]
        or result["checksum_sha256"] != source["sha256"]
        or readback["size_bytes"] != source["size_bytes"]
        or readback["checksum_sha256"] != source["sha256"]
    ):
        raise BenchmarkError("whole-file baseline failed immutable read-back validation")
    return {
        "method": "whole_file",
        "source_id": source["source_id"],
        "repetition": repetition,
        "time_to_first_prefix_seconds": None,
        "time_to_final_artifact_seconds": wall_seconds,
        "full_completion_seconds": wall_seconds,
        "finalization_seconds": None,
        "throughput_bytes_per_second": source["size_bytes"] / wall_seconds,
        "cpu_seconds": cpu_seconds,
        "peak_rss_bytes": None,
        "peak_rss_status": "pending_sampler",
        "backpressure_retries": None,
        "backpressure_wait_seconds": None,
        "worker_process_count": 1,
        "upload_workers": 1,
        "logical_object_bytes_written": result["size_bytes"],
        "final_artifact_storage_bytes": _head_size(store, result["uri"]),
        "final_artifact_uri": result["uri"],
        "final_artifact_sha256": result["checksum_sha256"],
        "final_artifact_size_bytes": result["size_bytes"],
        "chunk_count": None,
        "objects_written": 1,
    }


def accept_chunk_with_backpressure(
    service, ingestion_id, chunk_id, index, offset, payload,
    retry_timeout_seconds, sleep=time.sleep,
):
    """Retry only the service's explicit bounded-capacity refusal."""
    deadline = time.monotonic() + retry_timeout_seconds
    retries = 0
    retry_wait = 0.0
    first_attempt = True
    while True:
        if not first_attempt and time.monotonic() >= deadline:
            raise BenchmarkError("backpressure retry deadline exceeded for chunk {}".format(index))
        first_attempt = False
        call_started = time.perf_counter()
        try:
            service.accept_chunk(
                ingestion_id,
                chunk_id,
                index,
                offset,
                payload,
                hashlib.sha256(payload).hexdigest(),
            )
            return retries, retry_wait
        except IngestionBackpressure:
            retry_wait += time.perf_counter() - call_started
            retries += 1
            if time.monotonic() >= deadline:
                raise BenchmarkError(
                    "backpressure retry deadline exceeded for chunk {}".format(index)
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BenchmarkError("backpressure retry deadline exceeded for chunk {}".format(index))
            delay = min(0.01 * (2 ** min(retries, 5)), 0.25, remaining)
            sleep(delay)
            retry_wait += delay
            if time.monotonic() >= deadline:
                raise BenchmarkError("backpressure retry deadline exceeded for chunk {}".format(index))


@measure_peak_rss
def run_incremental(
    database_url, store, source, run_id, repetition, chunk_size_bytes,
    max_pending_chunks, upload_concurrency, upload_workers,
    first_prefix_min_bytes,
    backpressure_timeout_seconds,
):
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    service = None
    try:
        job_id = _create_benchmark_job(
            engine, run_id, source["source_id"], repetition, source["sha256"],
        )
        service = IncrementalIngestionService(
            artifact_store=store,
            engine=engine,
            max_chunk_size_bytes=chunk_size_bytes,
            max_concurrent_uploads=upload_concurrency,
            upload_wait_seconds=0.02,
            max_source_size_bytes=MAX_SOURCE_BYTES,
        )
        started = time.perf_counter()
        cpu_started = time.process_time()
        ingestion = service.create(
            job_id,
            "{}.bin".format(source["source_id"]),
            chunk_size_bytes,
            expected_size_bytes=source["size_bytes"],
            expected_sha256=source["sha256"],
            max_pending_chunks=max_pending_chunks,
        )
        ingestion_id = ingestion["id"]
        chunk_count = (
            source["size_bytes"] + chunk_size_bytes - 1
        ) // chunk_size_bytes
        contract = InputContract(min_bytes=first_prefix_min_bytes)
        first_prefix_seconds = [None]
        first_prefix_lock = threading.Lock()

        def upload_chunk(index):
            offset = index * chunk_size_bytes
            expected_size = min(
                chunk_size_bytes, source["size_bytes"] - offset,
            )
            with open(source["path"], "rb") as stream:
                stream.seek(offset)
                payload = stream.read(expected_size)
            if len(payload) != expected_size:
                raise BenchmarkError("source changed while reading a chunk")
            chunk_id = str(uuid.uuid4())
            retries, retry_wait = accept_chunk_with_backpressure(
                service, ingestion_id, chunk_id, index, offset, payload,
                backpressure_timeout_seconds,
            )
            with first_prefix_lock:
                if (
                    first_prefix_seconds[0] is None
                    and service.input_contract_satisfied(ingestion_id, contract)
                ):
                    first_prefix_seconds[0] = time.perf_counter() - started
            return {"retries": retries, "retry_wait_seconds": retry_wait}

        retry_count = 0
        retry_wait_seconds = 0.0
        pending = set()
        next_index = 0
        with ThreadPoolExecutor(max_workers=upload_workers) as pool:
            while next_index < chunk_count or pending:
                while next_index < chunk_count and len(pending) < upload_workers * 2:
                    pending.add(pool.submit(upload_chunk, next_index))
                    next_index += 1
                completed, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in completed:
                    outcome = future.result()
                    retry_count += outcome["retries"]
                    retry_wait_seconds += outcome["retry_wait_seconds"]

        provisional = service.progressive_view(ingestion_id)
        provisional_storage_bytes = sum(
            _head_size(store, chunk["artifact_uri"])
            for chunk in provisional["chunks"]
        )
        finalize_started = time.perf_counter()
        final = service.finalize(ingestion_id)
        finalization_seconds = time.perf_counter() - finalize_started
        wall_seconds = time.perf_counter() - started
        cpu_seconds = time.process_time() - cpu_started
        if (
            final["state"] != "COMPLETE"
            or final["final_size_bytes"] != source["size_bytes"]
            or final["final_sha256"] != source["sha256"]
        ):
            raise BenchmarkError("incremental final Artifact failed validation")
        final_storage_bytes = _head_size(store, final["final_artifact_uri"])
        return {
            "method": "incremental",
            "source_id": source["source_id"],
            "repetition": repetition,
            "time_to_first_prefix_seconds": first_prefix_seconds[0],
            "time_to_final_artifact_seconds": wall_seconds,
            "full_completion_seconds": wall_seconds,
            "finalization_seconds": finalization_seconds,
            "throughput_bytes_per_second": source["size_bytes"] / wall_seconds,
            "cpu_seconds": cpu_seconds,
            "peak_rss_bytes": None,
            "peak_rss_status": "pending_sampler",
            "backpressure_retries": retry_count,
            "backpressure_wait_seconds": retry_wait_seconds,
            "worker_process_count": 1,
            "upload_workers": upload_workers,
            "logical_object_bytes_written": (
                provisional_storage_bytes + final_storage_bytes
            ),
            "provisional_storage_bytes": provisional_storage_bytes,
            "final_artifact_storage_bytes": final_storage_bytes,
            "final_artifact_uri": final["final_artifact_uri"],
            "final_artifact_sha256": final["final_sha256"],
            "final_artifact_size_bytes": final["final_size_bytes"],
            "chunk_count": chunk_count,
            "objects_written": chunk_count + 1,
        }
    finally:
        if service is not None:
            service.close()
        else:
            engine.dispose()


def _safe_endpoint_identity(endpoint_url):
    """Fingerprint an endpoint without recording credentials or query tokens."""
    if not endpoint_url:
        return "aws-default-endpoint"
    parsed = urlparse(endpoint_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise BenchmarkError("S3 endpoint must be an HTTP(S) URL with a hostname")
    host = parsed.hostname
    if parsed.port:
        host = "{}:{}".format(host, parsed.port)
    path_hash = hashlib.sha256(parsed.path.rstrip("/").encode("utf-8")).hexdigest() if parsed.path else "none"
    return "{}://{}#path-sha256={}".format(parsed.scheme, host, path_hash)


def _environment(database_url, endpoint_url, region, bucket, image_digest):
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    try:
        if engine.dialect.name != "postgresql":
            raise BenchmarkError("benchmark evidence requires PostgreSQL, not {}".format(engine.dialect.name))
        required_columns = {
            "workflow_jobs": {"id", "idempotency_key", "request_hash", "reference_id", "owner_tenant_id", "project_id", "project_revision_id", "owner_issuer", "owner_subject", "state", "metadata_json", "created_at", "updated_at", "version"},
            "workflow_ingestions": {
                "id", "job_id", "source_name", "chunk_size_bytes", "max_pending_chunks",
                "expected_size_bytes", "expected_sha256", "state", "revision",
                "final_artifact_id", "final_artifact_uri", "final_size_bytes", "final_sha256",
                "finalization_token_sha256", "finalization_lease_expires_at",
                "finalization_worker_id", "finalization_boot_id", "finalization_process_pid",
                "finalization_process_start_ticks", "finalization_pid_namespace_inode",
                "finalization_attempts", "cleanup_pending", "created_at", "updated_at",
            },
            "workflow_ingestion_chunks": {
                "id", "ingestion_id", "chunk_id", "chunk_index", "byte_offset",
                "size_bytes", "checksum_sha256", "object_uri", "start_seconds", "end_seconds", "created_at",
            },
            "workflow_artifacts": {
                "id", "job_id", "stage_id", "attempt_id", "artifact_type",
                "logical_name", "uri", "media_type", "size_bytes", "checksum_sha256",
                "status", "metadata_json", "created_at",
            },
        }
        inspector = inspect(engine)
        missing_tables = sorted(name for name in required_columns if not inspector.has_table(name))
        missing_columns = {
            name: sorted(required - {column["name"] for column in inspector.get_columns(name)})
            for name, required in required_columns.items() if name not in missing_tables
        }
        missing_columns = {name: columns for name, columns in missing_columns.items() if columns}
        if missing_tables or missing_columns:
            details = []
            if missing_tables:
                details.append("tables=" + ",".join(missing_tables))
            details.extend("{} missing columns: {}".format(name, ",".join(columns)) for name, columns in sorted(missing_columns.items()))
            raise BenchmarkError("database workflow schema is incompatible: {}".format("; ".join(details)))
        with engine.connect() as connection:
            version = connection.exec_driver_sql("SELECT version()").scalar_one()
        Session = sessionmaker(bind=engine, expire_on_commit=False, future=True)
        with Session() as session:
            session.add(JobRecord(
                id=str(uuid.uuid4()),
                idempotency_key="ingestion-benchmark-preflight:{}".format(uuid.uuid4().hex),
                request_hash="0" * 64,
                reference_id="ingestion-benchmark-preflight",
            ))
            session.flush()
            session.rollback()
        database = {
            "dialect": engine.dialect.name,
            "driver": engine.dialect.driver,
            "version": version,
            "write_preflight": "insert_flush_rollback",
        }
    finally:
        engine.dispose()
    try:
        git_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPOSITORY_ROOT),
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
    except Exception:
        git_sha = None
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "git_sha": git_sha,
        "image_digest": image_digest,
        "database": database,
        "object_store_endpoint": _safe_endpoint_identity(endpoint_url),
        "object_store_region": region,
        "object_store_bucket": bucket,
        "boto3_version": boto3.__version__,
        "botocore_version": botocore.__version__,
    }


def _summary(samples):
    output = {}
    fields = (
        "time_to_first_prefix_seconds",
        "time_to_final_artifact_seconds",
        "full_completion_seconds",
        "finalization_seconds",
        "throughput_bytes_per_second",
        "cpu_seconds",
        "peak_rss_bytes",
        "backpressure_retries",
        "backpressure_wait_seconds",
        "logical_object_bytes_written",
        "chunk_count",
        "objects_written",
        "provisional_storage_bytes",
        "final_artifact_storage_bytes",
    )
    for method in ("whole_file", "incremental"):
        selected = [item for item in samples if item["method"] == method]
        output[method] = {
            field: summarize([item.get(field) for item in selected])
            for field in fields
        }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--database-url", default=settings.WORKFLOW_DATABASE_URL)
    parser.add_argument("--s3-endpoint-url", default=settings.S3_ENDPOINT_URL or None)
    parser.add_argument("--s3-region", default=(
        settings.S3_REGION_NAME or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    ))
    parser.add_argument("--image-digest", default=os.environ.get("VIDEO_SERVICE_IMAGE_DIGEST"))
    parser.add_argument("--run-id", default=uuid.uuid4().hex)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--chunk-size-bytes", type=int, default=8 * 1024 * 1024)
    parser.add_argument("--max-pending-chunks", type=int, default=4)
    parser.add_argument("--upload-concurrency", type=int, default=4)
    parser.add_argument("--upload-workers", type=int, default=4)
    parser.add_argument("--first-prefix-min-bytes", type=int)
    parser.add_argument("--backpressure-timeout-seconds", type=float, default=120.0)
    parser.add_argument(
        "--confirm-dedicated-resources", action="store_true", required=True,
        help="confirm that the database and bucket are dedicated benchmark resources",
    )
    args = parser.parse_args()

    if not args.database_url:
        parser.error("--database-url or WORKFLOW_DATABASE_URL is required")
    if not RUN_ID.fullmatch(args.run_id):
        parser.error("--run-id must contain only letters, digits, underscore or hyphen")
    if min(
        args.repetitions, args.chunk_size_bytes, args.max_pending_chunks,
        args.upload_concurrency, args.upload_workers,
    ) < 1:
        parser.error("repetitions and all concurrency/chunk bounds must be positive")
    if (
        not math.isfinite(args.backpressure_timeout_seconds)
        or args.backpressure_timeout_seconds <= 0
        or args.backpressure_timeout_seconds > MAX_BACKPRESSURE_TIMEOUT_SECONDS
    ):
        parser.error("--backpressure-timeout-seconds must be between 0 and 3600")

    manifest, sources, manifest_sha = load_manifest(args.manifest)
    first_prefix_bytes = (
        args.chunk_size_bytes if args.first_prefix_min_bytes is None
        else args.first_prefix_min_bytes
    )
    if first_prefix_bytes < 1 or any(
        first_prefix_bytes > source["size_bytes"] for source in sources
    ):
        parser.error("first-prefix byte contract must fit every source")
    if args.chunk_size_bytes > MAX_SOURCE_BYTES:
        parser.error("chunk size exceeds the service source bound")
    if args.max_pending_chunks > 1024:
        parser.error("--max-pending-chunks cannot exceed the service limit of 1024")
    if args.repetitions > MAX_REPETITIONS:
        parser.error("--repetitions cannot exceed 100")
    if args.upload_workers > MAX_UPLOAD_WORKERS or args.upload_concurrency > MAX_UPLOAD_WORKERS:
        parser.error("upload worker and concurrency limits cannot exceed 256")
    if args.chunk_size_bytes > MAX_CHUNK_BYTES:
        parser.error("--chunk-size-bytes cannot exceed 64 MiB")
    if args.upload_workers * args.chunk_size_bytes > MAX_IN_FLIGHT_UPLOAD_BYTES:
        parser.error("upload_workers * chunk_size_bytes cannot exceed 512 MiB")
    if any(
        (source["size_bytes"] + args.chunk_size_bytes - 1) // args.chunk_size_bytes > 100000
        for source in sources
    ):
        parser.error("a source would exceed the service limit of 100000 chunks")

    output_dir = Path(args.output_dir).expanduser().resolve()
    if output_dir.exists():
        parser.error("--output-dir must not already exist")
    output_dir.mkdir(parents=True, exist_ok=False)

    access_key = settings.S3_ACCESS_KEY_ID or os.environ.get("AWS_ACCESS_KEY_ID")
    secret_key = settings.S3_SECRET_ACCESS_KEY or os.environ.get("AWS_SECRET_ACCESS_KEY")
    client_options = {
        "endpoint_url": args.s3_endpoint_url,
        "aws_access_key_id": access_key or None,
        "aws_secret_access_key": secret_key or None,
        "aws_session_token": os.environ.get("AWS_SESSION_TOKEN") or None,
        "region_name": args.s3_region,
    }
    client_options["config"] = Config(
        connect_timeout=5,
        read_timeout=60,
        retries={"total_max_attempts": 3, "mode": "standard"},
        s3={"addressing_style": "path"} if args.s3_endpoint_url else {},
    )
    s3 = boto3.client("s3", **client_options)
    s3.head_bucket(Bucket=args.bucket)
    store = S3ArtifactStore(s3, args.bucket)

    configuration = {
        "repetitions": args.repetitions,
        "chunk_size_bytes": args.chunk_size_bytes,
        "max_pending_chunks": args.max_pending_chunks,
        "upload_concurrency": args.upload_concurrency,
        "upload_workers": args.upload_workers,
        "worker_process_count": 1,
        "estimated_max_inflight_payload_bytes": args.upload_workers * args.chunk_size_bytes,
        "first_prefix_min_bytes": first_prefix_bytes,
        "backpressure_timeout_seconds": args.backpressure_timeout_seconds,
        "s3_connect_timeout_seconds": 5,
        "s3_read_timeout_seconds": 60,
        "s3_retry_mode": "standard",
        "s3_total_max_attempts": 3,
        "run_order": "alternating_baseline_first_and_incremental_first",
        "peak_rss_sampling_interval_ms": int(PEAK_RSS_SAMPLE_INTERVAL_SECONDS * 1000),
    }
    environment = _environment(
        args.database_url, args.s3_endpoint_url, args.s3_region,
        args.bucket, args.image_digest,
    )
    samples = []
    raw_path = output_dir / "measurements.jsonl"
    with raw_path.open("x", encoding="utf-8") as raw:
        for source in sources:
            for repetition in range(1, args.repetitions + 1):
                baseline_first = repetition % 2 == 1
                methods = ("whole_file", "incremental") if baseline_first else (
                    "incremental", "whole_file"
                )
                for method in methods:
                    if method == "whole_file":
                        sample = run_baseline(store, source, args.run_id, repetition)
                    else:
                        sample = run_incremental(
                            args.database_url, store, source, args.run_id, repetition,
                            args.chunk_size_bytes, args.max_pending_chunks,
                            args.upload_concurrency, args.upload_workers,
                            first_prefix_bytes,
                            args.backpressure_timeout_seconds,
                        )
                    sample.update({
                        "run_id": args.run_id,
                        "corpus_id": manifest["corpus_id"],
                        "manifest_sha256": manifest_sha,
                        "source_sha256": source["sha256"],
                        "source_size_bytes": source["size_bytes"],
                        "configuration_sha256": canonical_sha256(configuration),
                        "environment_sha256": canonical_sha256(environment),
                    })
                    samples.append(sample)
                    raw.write(json.dumps(sample, sort_keys=True) + "\n")
                    raw.flush()

    report = {
        "schema_version": 1,
        "benchmark": "incremental-ingestion-v1",
                "run_id": args.run_id,
        "corpus_id": manifest["corpus_id"],
        "manifest_sha256": manifest_sha,
        "corpus_approval": {
            "purpose": manifest["purpose"],
            "approved_for_benchmark": manifest["approved_for_benchmark"],
            "approved_by": manifest["approved_by"],
            "approval_reference": manifest["approval_reference"],
        },
        "sources": sources,
        "configuration": configuration,
        "configuration_sha256": canonical_sha256(configuration),
        "environment": environment,
        "environment_sha256": canonical_sha256(environment),
        "resource_coverage": {
            "cpu_seconds": "measured_per_trial",
            "peak_rss_bytes": "sampled_per_trial_when_supported",
            "scratch_peak_bytes": "not_measured",
            "queue_wait_seconds": "not_measured",
            "network_egress_bytes": "not_measured",
            "provider_billing": "not_measured",
            "multi_process_fairness": "not_measured_single_process_runner",
        },
        "summary": _summary(samples),
        "limitations": [
            "The runner uses one process with bounded upload threads; it does not prove multi-process fairness.",
            "A single S3-compatible endpoint does not establish provider-specific production behavior.",
            "Observed object bytes are logical stored-object measurements, not provider billing or network egress.",
            "Peak RSS is sampled every 50 ms and can miss shorter-lived spikes; scratch peak, queue wait, network egress and provider billing remain unmeasured.",
            "Do not change production defaults or claim rollout readiness from this run alone.",
        ],
        "samples": samples,
    }
    (output_dir / "benchmark-report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "run_id": args.run_id,
        "output_dir": str(output_dir),
        "samples": len(samples),
        "configuration_sha256": report["configuration_sha256"],
        "environment_sha256": report["environment_sha256"],
    }, sort_keys=True))


if __name__ == "__main__":
    main()
