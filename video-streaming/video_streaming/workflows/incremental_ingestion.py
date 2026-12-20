"""Durable, resumable ingestion and contract-gated provisional Stage dispatch.

Chunks remain private provisional objects. A satisfied versioned InputContract
creates a PostgreSQL outbox intent with the exact source revision and evidence;
the durable consumer re-checks the current contract before claiming an Attempt.
Only a complete, ordered, checksum-verified source is promoted to an immutable
final Artifact URI.
"""
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import timedelta, timezone
from dataclasses import dataclass

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey,
    ForeignKeyConstraint, Index, Integer, String, UniqueConstraint, text,
)
from sqlalchemy.exc import (
    OperationalError, SQLAlchemyError, TimeoutError as SQLAlchemyTimeoutError,
)
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from video_streaming import settings
from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    ensure_private_scratch_directory,
    ensure_safe_scratch_root,
    read_boot_id,
    read_process_identity,
)
from video_streaming.execution.ingestion_scratch import ingestion_temporary_directory

from .artifact_store import ArtifactStoreError, parse_artifact_uri
from .repository import (
    ArtifactRecord, Base, JobRecord, OutboxRecord, StageRecord,
    WorkflowRecord, WorkflowScratchOwnershipRecord,
    _ensure_tenant_dispatch_cursor, _record_event, new_id, utcnow,
)


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_INGESTION_ID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,254}$")
_MAX_CHUNKS = 100000
_FINALIZATION_LEASE_SECONDS = 300
_SCRATCH_ERROR_CODE = re.compile(r"^[a-z0-9_]{1,128}$")


def _is_retryable_admission_connection_error(exc):
    """Recognize PostgreSQL capacity exhaustion and connection timeouts only."""
    original = getattr(exc, "orig", None)
    sqlstate = (
        getattr(original, "pgcode", None)
        or getattr(original, "sqlstate", None)
    )
    if sqlstate == "53300":
        return True
    message = str(original if original is not None else exc).lower()
    return any(fragment in message for fragment in (
        "too many connections",
        "too many clients already",
        "remaining connection slots are reserved",
        "connection limit exceeded",
        "timeout expired",
        "connection timed out",
    ))



def _as_utc(value):
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _previous_finalizer_is_terminal(row, worker_id, boot_id, current_pid_namespace_inode):
    if (
        not isinstance(worker_id, str)
        or not worker_id.strip()
        or not isinstance(boot_id, str)
        or not boot_id
        or boot_id == "unknown"
        or row.finalization_worker_id != worker_id.strip()
        or not row.finalization_boot_id
    ):
        return False
    if row.finalization_boot_id != boot_id:
        return True
    if (
        not row.finalization_process_pid
        or not row.finalization_process_start_ticks
        or not row.finalization_pid_namespace_inode
    ):
        return False
    if row.finalization_pid_namespace_inode != current_pid_namespace_inode:
        return False
    try:
        identity = read_process_identity(row.finalization_process_pid)
    except ScratchPathIdentityError:
        return False
    if identity is None:
        return True
    if (
        identity["pid_namespace_inode"] != row.finalization_pid_namespace_inode
        or identity["current_pid_namespace_inode"] != current_pid_namespace_inode
    ):
        return False
    if identity["start_ticks"] != row.finalization_process_start_ticks:
        return True
    return identity["state"] in {"Z", "X", "x"}


class IngestionError(RuntimeError):
    """Base class for incremental-ingestion failures."""


class IngestionConflict(IngestionError):
    """A replay reused a chunk identity with different content or metadata."""


class IngestionBackpressure(IngestionError):
    """The bounded out-of-order window or local upload capacity is exhausted."""


class IngestionFinalizationBusy(IngestionBackpressure):
    """Another worker currently holds the ingestion finalization lease."""


class IncompleteIngestion(IngestionError):
    """Finalization was requested while one or more chunks are missing."""


class IngestionCancelled(IngestionError):
    """The ingestion no longer accepts new chunks."""


class IngestionSessionRecord(Base):
    __tablename__ = "workflow_ingestions"
    __table_args__ = (
        CheckConstraint("revision >= 0", name="ck_workflow_ingestion_revision"),
        CheckConstraint(
            "(finalization_token_sha256 IS NULL AND finalization_lease_expires_at IS NULL) OR "
            "(finalization_token_sha256 IS NOT NULL AND "
            "length(finalization_token_sha256) = 64 AND "
            "finalization_lease_expires_at IS NOT NULL)",
            name="ck_workflow_ingestion_finalization_lease",
        ),
        CheckConstraint(
            "(finalization_worker_id IS NULL AND finalization_boot_id IS NULL) OR "
            "(finalization_worker_id IS NOT NULL AND length(finalization_worker_id) > 0 "
            "AND finalization_boot_id IS NOT NULL AND length(finalization_boot_id) > 0)",
            name="ck_workflow_ingestion_finalization_host_identity",
        ),
        CheckConstraint(
            "(finalization_process_pid IS NULL AND "
            "finalization_process_start_ticks IS NULL AND "
            "finalization_pid_namespace_inode IS NULL) OR "
            "(finalization_process_pid > 0 AND "
            "finalization_process_start_ticks > 0 AND "
            "finalization_pid_namespace_inode > 0 AND "
            "finalization_worker_id IS NOT NULL AND "
            "finalization_boot_id IS NOT NULL AND "
            "finalization_token_sha256 IS NOT NULL AND "
            "finalization_lease_expires_at IS NOT NULL)",
            name="ck_workflow_ingestion_finalization_process_identity",
        ),
        CheckConstraint(
            "finalization_attempts >= 0",
            name="ck_workflow_ingestion_finalization_attempts",
        ),
        CheckConstraint("chunk_size_bytes > 0", name="ck_workflow_ingestion_chunk_size"),
        CheckConstraint("max_pending_chunks > 0", name="ck_workflow_ingestion_pending_limit"),
        CheckConstraint(
            "expected_size_bytes IS NULL OR expected_size_bytes > 0",
            name="ck_workflow_ingestion_expected_size",
        ),
        CheckConstraint(
            "state IN ('OPEN', 'FINALIZING', 'COMPLETE', 'CANCELLED', 'FAILED')",
            name="ck_workflow_ingestion_state",
        ),
        CheckConstraint(
            "state != 'COMPLETE' OR (final_artifact_id IS NOT NULL "
            "AND final_artifact_uri IS NOT NULL AND final_size_bytes IS NOT NULL "
            "AND final_sha256 IS NOT NULL)",
            name="ck_workflow_ingestion_complete_artifact",
        ),
        UniqueConstraint("id", "job_id", name="uq_workflow_ingestion_job_identity"),
        ForeignKeyConstraint(
            ["final_artifact_id", "job_id"],
            ["workflow_artifacts.id", "workflow_artifacts.job_id"],
            name="fk_workflow_ingestion_final_artifact_job",
            ondelete="RESTRICT",
        ),
        Index("ix_workflow_ingestions_job_state", "job_id", "state"),
    )

    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey("workflow_jobs.id", ondelete="CASCADE"), nullable=False)
    source_name = Column(String(255), nullable=False)
    chunk_size_bytes = Column(Integer, nullable=False)
    max_pending_chunks = Column(Integer, nullable=False)
    expected_size_bytes = Column(BigInteger, nullable=True)
    expected_sha256 = Column(String(64), nullable=True)
    state = Column(String(16), nullable=False, default="OPEN")
    revision = Column(Integer, nullable=False, default=0)
    final_artifact_id = Column(String(36), nullable=True)
    final_artifact_uri = Column(String(2048), nullable=True)
    final_size_bytes = Column(BigInteger, nullable=True)
    final_sha256 = Column(String(64), nullable=True)
    finalization_token_sha256 = Column(String(64), nullable=True)
    finalization_lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    finalization_worker_id = Column(String(255), nullable=True)
    finalization_boot_id = Column(String(64), nullable=True)
    finalization_process_pid = Column(BigInteger, nullable=True)
    finalization_process_start_ticks = Column(BigInteger, nullable=True)
    finalization_pid_namespace_inode = Column(BigInteger, nullable=True)
    finalization_attempts = Column(Integer, nullable=False, default=0)
    cleanup_pending = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class IngestionChunkRecord(Base):
    __tablename__ = "workflow_ingestion_chunks"
    __table_args__ = (
        CheckConstraint("chunk_index >= 0", name="ck_workflow_ingestion_chunk_index"),
        CheckConstraint("byte_offset >= 0", name="ck_workflow_ingestion_chunk_offset"),
        CheckConstraint("size_bytes > 0", name="ck_workflow_ingestion_chunk_size"),
        CheckConstraint("length(checksum_sha256) = 64", name="ck_workflow_ingestion_chunk_hash"),
        CheckConstraint(
            "(start_seconds IS NULL AND end_seconds IS NULL) OR "
            "(start_seconds IS NOT NULL AND end_seconds IS NOT NULL AND "
            "start_seconds >= 0 AND end_seconds > start_seconds)",
            name="ck_workflow_ingestion_chunk_time_range",
        ),
        UniqueConstraint("ingestion_id", "chunk_index", name="uq_workflow_ingestion_chunk_index"),
        UniqueConstraint("ingestion_id", "chunk_id", name="uq_workflow_ingestion_chunk_identity"),
        Index("ix_workflow_ingestion_chunks_order", "ingestion_id", "chunk_index"),
    )

    id = Column(String(36), primary_key=True)
    ingestion_id = Column(String(36), ForeignKey("workflow_ingestions.id", ondelete="CASCADE"), nullable=False)
    chunk_id = Column(String(36), nullable=False)
    chunk_index = Column(Integer, nullable=False)
    byte_offset = Column(BigInteger, nullable=False)
    size_bytes = Column(Integer, nullable=False)
    checksum_sha256 = Column(String(64), nullable=False)
    object_uri = Column(String(2048), nullable=False)
    start_seconds = Column(Float, nullable=True)
    end_seconds = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


@dataclass(frozen=True)
class InputContract:
    """Minimum verified contiguous input required by a downstream operation."""

    min_bytes: int = 1
    min_duration_seconds: int = 0
    require_complete_source: bool = False

    def __post_init__(self):
        duration = self.min_duration_seconds
        if (
                isinstance(self.min_bytes, bool)
                or not isinstance(self.min_bytes, int)
                or self.min_bytes < 1
                or isinstance(duration, bool)
                or not isinstance(duration, (int, float))
                or duration < 0
                or duration > 7 * 24 * 60 * 60
                or (isinstance(duration, float) and not math.isfinite(duration))
        ):
            raise ValueError("input contract bounds are invalid")



class UploadAdmissionTenantCursorRecord(Base):
    """Independent durable LRU cursor for incremental-upload tenant fairness."""

    __tablename__ = "workflow_upload_admission_tenant_cursors"
    __table_args__ = (
        CheckConstraint(
            "length(tenant_key) BETWEEN 1 AND 264",
            name="ck_workflow_upload_admission_cursor_key",
        ),
        CheckConstraint(
            "(tenant_id IS NULL AND tenant_key = 'system') OR "
            "(tenant_id IS NOT NULL AND tenant_key = 'tenant:' || tenant_id)",
            name="ck_workflow_upload_admission_cursor_tenant_key",
        ),
        UniqueConstraint(
            "tenant_id",
            name="uq_workflow_upload_admission_cursor_tenant",
        ),
        Index(
            "ix_workflow_upload_admission_cursor_lru",
            "last_admitted_at",
            "tenant_key",
        ),
    )

    tenant_key = Column(String(264), primary_key=True)
    tenant_id = Column(String(255), nullable=True)
    last_admitted_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class UploadAdmissionHostFenceCounterRecord(Base):
    """Monotonic fencing epoch for one stable worker identity."""

    __tablename__ = "workflow_upload_admission_host_fence_counters"
    __table_args__ = (
        CheckConstraint(
            "length(worker_id) BETWEEN 1 AND 255",
            name="ck_workflow_upload_admission_fence_counter_worker",
        ),
        CheckConstraint(
            "fence_epoch >= 0",
            name="ck_workflow_upload_admission_fence_counter_epoch",
        ),
    )

    worker_id = Column(String(255), primary_key=True)
    fence_epoch = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class UploadAdmissionHostFenceRecord(Base):
    """Append-only operator evidence fencing one exact worker boot epoch."""

    __tablename__ = "workflow_upload_admission_host_fences"
    __table_args__ = (
        UniqueConstraint(
            "worker_id", "boot_id",
            name="uq_workflow_upload_admission_host_fence_boot",
        ),
        UniqueConstraint(
            "worker_id", "fence_epoch",
            name="uq_workflow_upload_admission_host_fence_epoch",
        ),
        CheckConstraint(
            "length(worker_id) BETWEEN 1 AND 255",
            name="ck_workflow_upload_admission_host_fence_worker",
        ),
        CheckConstraint(
            "length(boot_id) BETWEEN 1 AND 64",
            name="ck_workflow_upload_admission_host_fence_boot_id",
        ),
        CheckConstraint(
            "fence_epoch > 0",
            name="ck_workflow_upload_admission_host_fence_epoch",
        ),
        CheckConstraint(
            "length(operator_id) BETWEEN 1 AND 255",
            name="ck_workflow_upload_admission_host_fence_operator",
        ),
        CheckConstraint(
            "length(reason) BETWEEN 1 AND 1000",
            name="ck_workflow_upload_admission_host_fence_reason",
        ),
        CheckConstraint(
            "length(evidence_ref) BETWEEN 1 AND 2048",
            name="ck_workflow_upload_admission_host_fence_evidence",
        ),
        Index(
            "ix_workflow_upload_admission_host_fence_lookup",
            "worker_id", "boot_id", "fence_epoch",
        ),
    )

    id = Column(String(36), primary_key=True)
    worker_id = Column(String(255), nullable=False)
    boot_id = Column(String(64), nullable=False)
    fence_epoch = Column(Integer, nullable=False)
    operator_id = Column(String(255), nullable=False)
    reason = Column(String(1000), nullable=False)
    evidence_ref = Column(String(2048), nullable=False)
    fenced_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class UploadAdmissionRequestRecord(Base):
    """Durable, fenced identity for one actual provisional object upload attempt."""

    __tablename__ = "workflow_upload_admission_requests"
    __table_args__ = (
        UniqueConstraint(
            "ingestion_id", "chunk_id", "attempt_number",
            name="uq_workflow_upload_admission_attempt",
        ),
        UniqueConstraint(
            "idempotency_key_sha256",
            name="uq_workflow_upload_admission_idempotency",
        ),
        ForeignKeyConstraint(
            ["ingestion_id", "job_id"],
            ["workflow_ingestions.id", "workflow_ingestions.job_id"],
            ondelete="CASCADE",
            name="fk_workflow_upload_admission_ingestion_job",
        ),
        ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["workflow_jobs.id", "workflow_jobs.owner_tenant_id"],
            ondelete="CASCADE",
            name="fk_workflow_upload_admission_job_tenant",
        ),
        CheckConstraint(
            "tenant_id IS NULL OR length(tenant_id) > 0",
            name="ck_workflow_upload_admission_tenant",
        ),
        CheckConstraint(
            "length(tenant_key) BETWEEN 1 AND 264",
            name="ck_workflow_upload_admission_tenant_key_length",
        ),
        CheckConstraint(
            "(tenant_id IS NULL AND tenant_key = 'system') OR "
            "(tenant_id IS NOT NULL AND tenant_key = 'tenant:' || tenant_id)",
            name="ck_workflow_upload_admission_tenant_key",
        ),
        CheckConstraint(
            "length(chunk_id) = 36",
            name="ck_workflow_upload_admission_chunk_id",
        ),
        CheckConstraint(
            "attempt_number >= 0 AND attempts >= 0 AND generation >= 0 "
            "AND owner_fence_epoch >= 0",
            name="ck_workflow_upload_admission_counters",
        ),
        CheckConstraint(
            "length(idempotency_key_sha256) = 64",
            name="ck_workflow_upload_admission_idempotency_hash",
        ),
        CheckConstraint(
            "state IN ('QUEUED', 'RESERVED', 'RELEASED', 'CANCELLED', "
            "'EXPIRED', 'RECONCILE_REQUIRED')",
            name="ck_workflow_upload_admission_state",
        ),
        CheckConstraint(
            "((state IN ('RESERVED', 'RECONCILE_REQUIRED') "
            "AND worker_id IS NOT NULL AND length(worker_id) > 0 "
            "AND boot_id IS NOT NULL AND length(boot_id) > 0 "
            "AND process_pid > 0 AND process_start_ticks > 0 "
            "AND pid_namespace_inode > 0 "
            "AND lease_token_sha256 IS NOT NULL "
            "AND length(lease_token_sha256) = 64 "
            "AND lease_expires_at IS NOT NULL AND reserved_at IS NOT NULL) "
            "OR (state IN ('QUEUED', 'RELEASED', 'CANCELLED', 'EXPIRED') "
            "AND worker_id IS NULL AND boot_id IS NULL "
            "AND process_pid IS NULL AND process_start_ticks IS NULL "
            "AND pid_namespace_inode IS NULL "
            "AND lease_token_sha256 IS NULL AND lease_expires_at IS NULL))",
            name="ck_workflow_upload_admission_lease_state",
        ),
        CheckConstraint(
            "upload_finished_at IS NULL OR upload_started_at IS NOT NULL",
            name="ck_workflow_upload_admission_upload_timestamps",
        ),
        CheckConstraint(
            "reconciliation_result IS NULL OR "
            "reconciliation_result IN ('COMMITTED', 'CLEANED')",
            name="ck_workflow_upload_admission_reconciliation_result",
        ),
        CheckConstraint(
            "(reconciliation_result IS NULL AND reconciliation_result_at IS NULL) "
            "OR (reconciliation_result IS NOT NULL AND reconciliation_result_at IS NOT NULL)",
            name="ck_workflow_upload_admission_reconciliation_result_timestamp",
        ),
        Index(
            "ix_workflow_upload_admission_ready",
            "state", "available_at", "created_at", "id",
            postgresql_where=text("state = 'QUEUED'"),
        ),
        Index(
            "ix_workflow_upload_admission_tenant_head",
            "tenant_key", "state", "available_at", "created_at", "id",
            postgresql_where=text("state = 'QUEUED'"),
        ),
        Index(
            "ix_workflow_upload_admission_expired_lease",
            "state", "lease_expires_at", "created_at", "id",
            postgresql_where=text(
                "state IN ('RESERVED', 'RECONCILE_REQUIRED') "
                "AND lease_expires_at IS NOT NULL"
            ),
        ),
        Index(
            "ix_workflow_upload_admission_ingestion",
            "ingestion_id", "state",
        ),
        Index(
            "ix_workflow_upload_admission_owner",
            "worker_id", "boot_id", "state",
            postgresql_where=text(
                "state IN ('RESERVED', 'RECONCILE_REQUIRED')"
            ),
        ),
    )

    id = Column(String(36), primary_key=True)
    ingestion_id = Column(String(36), nullable=False)
    job_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=True)
    tenant_key = Column(String(264), nullable=False)
    chunk_id = Column(String(36), nullable=False)
    attempt_number = Column(Integer, nullable=False, default=0)
    idempotency_key_sha256 = Column(String(64), nullable=False)
    state = Column(String(24), nullable=False, default="QUEUED")
    attempts = Column(Integer, nullable=False, default=0)
    available_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    deadline_at = Column(DateTime(timezone=True), nullable=True)
    worker_id = Column(String(255), nullable=True)
    boot_id = Column(String(64), nullable=True)
    owner_fence_epoch = Column(Integer, nullable=False, default=0)
    last_heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    process_pid = Column(BigInteger, nullable=True)
    process_start_ticks = Column(BigInteger, nullable=True)
    pid_namespace_inode = Column(BigInteger, nullable=True)
    lease_token_sha256 = Column(String(64), nullable=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    generation = Column(Integer, nullable=False, default=0)
    reserved_at = Column(DateTime(timezone=True), nullable=True)
    upload_started_at = Column(DateTime(timezone=True), nullable=True)
    upload_finished_at = Column(DateTime(timezone=True), nullable=True)
    reconciliation_result = Column(String(16), nullable=True)
    reconciliation_result_at = Column(DateTime(timezone=True), nullable=True)
    object_uri = Column(String(2048), nullable=True)
    last_error = Column(String(128), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    released_at = Column(DateTime(timezone=True), nullable=True)


class IncrementalIngestionService:
    """PostgreSQL-backed chunk ledger with immutable S3 provisional/final objects."""

    def __init__(
        self, database_url=None, artifact_store=None, engine=None,
        max_chunk_size_bytes=8 * 1024 * 1024,
        max_concurrent_uploads=4, upload_wait_seconds=0.05,
        max_source_size_bytes=20 * 1024 * 1024 * 1024,
        max_concurrent_uploads_per_tenant=None,
        upload_admission_coordinator=None,
    ):
        if artifact_store is None:
            raise ValueError("artifact_store is required")
        if engine is None and not database_url:
            raise ValueError("database_url or engine is required")
        self._upload_wait = float(upload_wait_seconds)
        if not math.isfinite(self._upload_wait) or self._upload_wait < 0:
            raise ValueError("upload_wait_seconds must be finite and non-negative")
        from sqlalchemy import create_engine
        self._engine = engine or create_engine(database_url, future=True, pool_pre_ping=True)
        # Advisory-lock sessions must not consume connections from the ledger
        # pool: concurrent uploads can otherwise starve commits when that pool
        # is intentionally small. NullPool gives each bounded local upload its
        # own short-lived admission session; PostgreSQL owns the shared limit.
        self._admission_engine = (
            create_engine(
                self._engine.url,
                future=True,
                poolclass=NullPool,
                pool_pre_ping=True,
                connect_args={
                    "connect_timeout": max(1, int(math.ceil(self._upload_wait)))
                },
            )
            if self._engine.dialect.name == "postgresql" else None
        )
        self._sessions = sessionmaker(bind=self._engine, expire_on_commit=False, future=True)
        self._store = artifact_store
        self._max_chunk_size = int(max_chunk_size_bytes)
        self._max_source_size = int(max_source_size_bytes)
        self._upload_slots = threading.BoundedSemaphore(int(max_concurrent_uploads))
        self._max_concurrent_uploads = int(max_concurrent_uploads)
        self._max_concurrent_uploads_per_tenant = int(
            max_concurrent_uploads if max_concurrent_uploads_per_tenant is None
            else max_concurrent_uploads_per_tenant
        )
        if (
            self._max_chunk_size < 1 or self._max_source_size < 1
            or self._max_concurrent_uploads < 1
            or self._max_concurrent_uploads_per_tenant < 1
        ):
            raise ValueError("ingestion resource bounds must be positive")

        self._upload_admission = upload_admission_coordinator
        if (
            self._upload_admission is not None
            and self._engine.dialect.name != "postgresql"
        ):
            raise ValueError("durable upload admission requires PostgreSQL")
        if self._upload_admission is None and settings.WORKFLOW_UPLOAD_ADMISSION_ENABLED:
            if self._engine.dialect.name != "postgresql":
                raise ValueError("durable upload admission requires PostgreSQL")
            if self._upload_wait <= 0:
                raise ValueError("durable upload admission requires a positive wait deadline")
            worker_id = settings.WORKFLOW_HOST_WORKER_ID
            boot_id = read_boot_id()
            if not worker_id or not boot_id or boot_id == "unknown":
                raise ValueError("durable upload admission requires stable host and boot identity")
            from .upload_admission import UploadAdmissionCoordinator
            self._upload_admission = UploadAdmissionCoordinator(
                self._sessions,
                self._acquire_distributed_upload_slot,
                self._release_distributed_upload_slot,
                worker_id=worker_id,
                boot_id=boot_id,
                max_concurrent_uploads=self._max_concurrent_uploads,
                max_concurrent_uploads_per_tenant=self._max_concurrent_uploads_per_tenant,
                max_queued_uploads=settings.WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED,
                max_queued_uploads_per_tenant=(
                    settings.WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED_PER_TENANT
                ),
                lease_ttl_seconds=settings.WORKFLOW_UPLOAD_ADMISSION_LEASE_TTL_SECONDS,
                discovery_tenants=settings.WORKFLOW_UPLOAD_ADMISSION_DISCOVERY_TENANTS,
                process_identity_reader=read_process_identity,
                reconcile_object=self._reconcile_upload_admission_object,
                reaper_batch_size=settings.WORKFLOW_UPLOAD_ADMISSION_REAPER_BATCH_SIZE,
            )

    def _try_upload_advisory_lock(self, connection, scope, slot):
        acquired = connection.execute(
            text(
                "SELECT pg_try_advisory_lock("
                "hashtextextended(:scope, :slot))"
            ),
            {"scope": scope, "slot": slot},
        ).scalar()
        connection.commit()
        return bool(acquired)

    def _release_upload_advisory_lock(self, connection, scope, slot):
        connection.execute(
            text(
                "SELECT pg_advisory_unlock("
                "hashtextextended(:scope, :slot))"
            ),
            {"scope": scope, "slot": slot},
        )
        connection.commit()

    def _acquire_distributed_upload_slot(self, tenant_id, wait=True):
        """Hold PostgreSQL session locks across one upload on a dedicated connection.

        PostgreSQL releases session locks immediately if the admission connection
        dies. An object-store request already in progress can continue until its
        bounded client call returns, so the shared ceiling is best-effort during
        admission-session loss and may be transiently exceeded in that failure
        window. The immutable unique object key prevents overwrites; #569 owns the
        stronger durable-lease/fencing design. Every replica must use identical
        global and per-tenant slot counts. SQLite remains process-local only.
        """
        if self._engine.dialect.name != "postgresql":
            return None

        try:
            connection = self._admission_engine.connect()
        except SQLAlchemyTimeoutError as exc:
            raise IngestionBackpressure(
                "database connection capacity is exhausted for upload admission"
            ) from exc
        except OperationalError as exc:
            if _is_retryable_admission_connection_error(exc):
                raise IngestionBackpressure(
                    "PostgreSQL upload admission is temporarily unavailable"
                ) from exc
            raise
        deadline = time.monotonic() + (self._upload_wait if wait else 0.0)
        global_scope = "video-service:ingestion:global"
        tenant_scope = "video-service:ingestion:tenant:" + str(tenant_id or "system")
        while True:
            global_slot = None
            tenant_slot = None
            try:
                for slot in range(self._max_concurrent_uploads):
                    if self._try_upload_advisory_lock(
                        connection, global_scope, slot
                    ):
                        global_slot = slot
                        break
                if global_slot is not None:
                    for slot in range(self._max_concurrent_uploads_per_tenant):
                        if self._try_upload_advisory_lock(
                            connection, tenant_scope, slot
                        ):
                            tenant_slot = slot
                            break
                    if tenant_slot is not None:
                        return {
                            "connection": connection,
                            "global_scope": global_scope,
                            "global_slot": global_slot,
                            "tenant_scope": tenant_scope,
                            "tenant_slot": tenant_slot,
                        }
                    self._release_upload_advisory_lock(
                        connection, global_scope, global_slot
                    )
                if time.monotonic() >= deadline:
                    connection.close()
                    return None
                time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
            except SQLAlchemyError:
                connection.invalidate()
                raise

    def _release_distributed_upload_slot(self, reservation):
        if reservation is None:
            return
        connection = reservation["connection"]
        try:
            self._release_upload_advisory_lock(
                connection,
                reservation["tenant_scope"],
                reservation["tenant_slot"],
            )
            self._release_upload_advisory_lock(
                connection,
                reservation["global_scope"],
                reservation["global_slot"],
            )
        except SQLAlchemyError:
            # Closing the server session releases every remaining advisory lock.
            # Invalidate rather than return a possibly lock-bearing connection to
            # the pool, and do not mask the upload's original exception.
            connection.invalidate()
        finally:
            connection.close()

    def _delete_uri(self, uri, ingestion_id, chunk_id):
        """Delete only the provisional object owned by this failed chunk write."""
        bucket, key = parse_artifact_uri(uri)
        existing = self._store.client.head_object(Bucket=bucket, Key=key)
        metadata = existing.get("Metadata", {})
        if (
            metadata.get("ingestion_id") != ingestion_id
            or metadata.get("chunk_id") != chunk_id
        ):
            raise ArtifactStoreError(
                "provisional chunk object ownership metadata does not match"
            )
        self._store.client.delete_object(Bucket=bucket, Key=key)


    def _reconcile_upload_admission_object(self, snapshot):
        """Reconcile a terminal worker's provisional chunk without guessing ownership."""
        if not snapshot.get("object_uri"):
            raise ArtifactStoreError("upload admission row has no provisional object URI")
        with self._sessions() as session:
            committed = session.query(IngestionChunkRecord).filter_by(
                ingestion_id=snapshot["ingestion_id"],
                chunk_id=snapshot["chunk_id"],
            ).one_or_none()
        if committed is not None and committed.object_uri == snapshot["object_uri"]:
            return "COMMITTED"
        # A concurrent writer may have committed the same chunk identity under
        # another URI. The reserved URI is then provisional and is deleted only
        # after _delete_uri verifies its ingestion/chunk ownership metadata.
        try:
            self._delete_uri(
                snapshot["object_uri"],
                snapshot["ingestion_id"],
                snapshot["chunk_id"],
            )
        except Exception as exc:
            response = getattr(exc, "response", {}) or {}
            status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            code = response.get("Error", {}).get("Code")
            if status != 404 and code not in ("404", "NoSuchKey", "NotFound"):
                raise
        return "CLEANED"

    def create(self, job_id, source_name, chunk_size_bytes, expected_size_bytes=None,
               expected_sha256=None, max_pending_chunks=4, ingestion_id=None):
        if not isinstance(source_name, str) or not _NAME.fullmatch(source_name.strip()):
            raise ValueError("source_name must be a plain bounded filename")
        if isinstance(chunk_size_bytes, bool) or not isinstance(chunk_size_bytes, int) or not 1 <= chunk_size_bytes <= self._max_chunk_size:
            raise ValueError("chunk_size_bytes exceeds the configured bound")
        if expected_size_bytes is None or (
            not isinstance(expected_size_bytes, int) or isinstance(expected_size_bytes, bool) or not 1 <= expected_size_bytes <= self._max_source_size
        ):
            raise ValueError("expected_size_bytes must be positive")
        if (expected_size_bytes + chunk_size_bytes - 1) // chunk_size_bytes > _MAX_CHUNKS:
            raise ValueError("source exceeds the configured chunk-count bound")
        if expected_sha256 is not None and (
            not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256)
        ):
            raise ValueError("expected_sha256 must be lowercase SHA-256")
        if isinstance(max_pending_chunks, bool) or not isinstance(max_pending_chunks, int) or not 1 <= max_pending_chunks <= 1024:
            raise ValueError("max_pending_chunks is outside the supported bound")
        identifier = ingestion_id or new_id()
        with self._sessions.begin() as session:
            if session.get(JobRecord, job_id) is None:
                raise ValueError("job_id does not identify a durable Job")
            row = IngestionSessionRecord(
                id=identifier, job_id=job_id, source_name=source_name.strip(),
                chunk_size_bytes=chunk_size_bytes, max_pending_chunks=max_pending_chunks,
                expected_size_bytes=expected_size_bytes, expected_sha256=expected_sha256,
                state="OPEN", created_at=utcnow(), updated_at=utcnow(),
            )
            session.add(row)
        return self.get(identifier)

    def get(self, ingestion_id):
        # The parent row is the ingestion revision fence. Writers update it in
        # the same transaction as chunk inserts; FOR SHARE prevents a writer
        # from committing between this revision read and the chunk-prefix read.
        with self._sessions.begin() as session:
            row = session.query(IngestionSessionRecord).filter_by(
                id=ingestion_id
            ).with_for_update(read=True).one_or_none()
            if row is None:
                raise KeyError("ingestion not found")
            chunks = session.query(IngestionChunkRecord).filter_by(
                ingestion_id=ingestion_id
            ).order_by(IngestionChunkRecord.chunk_index).all()
            return self._snapshot(row, chunks)

    @staticmethod
    def _snapshot(row, chunks):
        return {
            "id": row.id, "job_id": row.job_id, "source_name": row.source_name,
            "state": row.state, "revision": row.revision,
            "chunk_size_bytes": row.chunk_size_bytes,
            "expected_size_bytes": row.expected_size_bytes,
            "expected_sha256": row.expected_sha256,
            "chunks": [{
                "chunk_id": c.chunk_id, "index": c.chunk_index,
                "offset": c.byte_offset, "size_bytes": c.size_bytes,
                "checksum_sha256": c.checksum_sha256,
                "start_seconds": c.start_seconds, "end_seconds": c.end_seconds,
                "status": "PROVISIONAL",
            } for c in chunks],
            "contiguous_bytes": IncrementalIngestionService._contiguous_bytes(chunks),
            "final_artifact_id": row.final_artifact_id,
            "final_artifact_uri": row.final_artifact_uri,
            "final_size_bytes": row.final_size_bytes,
            "final_sha256": row.final_sha256,
            "cleanup_pending": row.cleanup_pending,
        }

    @staticmethod
    def _contiguous_bytes(chunks):
        total = 0
        for expected, chunk in enumerate(chunks):
            if chunk.chunk_index != expected or chunk.byte_offset != total:
                break
            total += chunk.size_bytes
        return total

    @staticmethod
    def _contiguous_duration_seconds(chunks):
        """Return timed coverage from media time zero, stopping at the first gap."""
        covered_start = None
        covered_end = None
        expected_index = 0
        expected_offset = 0
        for chunk in chunks:
            if (
                    chunk.chunk_index != expected_index
                    or chunk.byte_offset != expected_offset
            ):
                break
            start = chunk.start_seconds
            end = chunk.end_seconds
            if start is None or end is None:
                break
            if covered_start is None:
                if abs(start) > 1e-6:
                    return None
                covered_start = start
                covered_end = end
            elif abs(start - covered_end) > 1e-6:
                break
            else:
                covered_end = end
            expected_index += 1
            expected_offset += chunk.size_bytes
        if covered_start is None or covered_end is None:
            return None
        return max(0.0, covered_end - covered_start)

    def accept_chunk(self, ingestion_id, chunk_id, chunk_index, byte_offset,
                     payload, checksum_sha256, start_seconds=None, end_seconds=None):
        try:
            chunk_id = str(uuid.UUID(str(chunk_id)))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("chunk_id must be a UUID")
        if isinstance(chunk_index, bool) or not isinstance(chunk_index, int) or chunk_index < 0:
            raise ValueError("chunk_index must be a non-negative integer")
        if chunk_index >= _MAX_CHUNKS:
            raise ValueError("chunk_index exceeds the configured chunk-count bound")
        if isinstance(byte_offset, bool) or not isinstance(byte_offset, int) or byte_offset < 0:
            raise ValueError("byte_offset must be non-negative")
        if not isinstance(payload, bytes) or not payload or len(payload) > self._max_chunk_size:
            raise ValueError("payload must be non-empty bytes within the configured chunk limit")
        actual = hashlib.sha256(payload).hexdigest()
        if not isinstance(checksum_sha256, str) or not _SHA256.fullmatch(checksum_sha256):
            raise ValueError("checksum_sha256 must be lowercase SHA-256")
        if actual != checksum_sha256:
            raise IngestionConflict("chunk checksum mismatch")
        if (start_seconds is None) != (end_seconds is None):
            raise ValueError("both time-range endpoints are required")
        if start_seconds is not None and (
            not isinstance(start_seconds, (int, float)) or isinstance(start_seconds, bool)
            or not isinstance(end_seconds, (int, float)) or isinstance(end_seconds, bool)
            or not math.isfinite(start_seconds) or not math.isfinite(end_seconds)
            or start_seconds < 0 or end_seconds <= start_seconds
        ):
            raise ValueError("chunk time range is invalid")

        if not self._upload_slots.acquire(timeout=self._upload_wait):
            raise IngestionBackpressure("concurrent chunk upload capacity is exhausted")
        distributed_reservation = None
        durable_reservation = None
        admission_completed = False
        completion_obligation_retained = False
        ledger_committed = False
        object_uri = None
        stored = None
        try:
            if self._upload_admission is not None:
                self._upload_admission.reap_terminal()
            with self._sessions() as session:
                row = session.get(IngestionSessionRecord, ingestion_id)
                if row is None:
                    raise KeyError("ingestion not found")
                if row.state != "OPEN":
                    raise IngestionCancelled("ingestion does not accept chunks")
                if byte_offset != chunk_index * row.chunk_size_bytes:
                    raise IngestionConflict("chunk offset does not match its stable index")
                if len(payload) > row.chunk_size_bytes:
                    raise IngestionConflict("chunk exceeds the session chunk size")
                if row.expected_size_bytes is not None:
                    if byte_offset + len(payload) > row.expected_size_bytes:
                        raise IngestionConflict("chunk extends beyond declared source size")
                    if byte_offset + len(payload) < row.expected_size_bytes and len(payload) != row.chunk_size_bytes:
                        raise IngestionConflict("non-final chunks must have the declared chunk size")
                existing = session.query(IngestionChunkRecord).filter_by(
                    ingestion_id=ingestion_id, chunk_index=chunk_index
                ).one_or_none()
                identity = session.query(IngestionChunkRecord).filter_by(
                    ingestion_id=ingestion_id, chunk_id=chunk_id
                ).one_or_none()
                if identity is not None and identity.chunk_index != chunk_index:
                    raise IngestionConflict("chunk identity was already committed at a different index")
                if existing:
                    same = (
                        existing.chunk_id == chunk_id and existing.byte_offset == byte_offset
                        and existing.size_bytes == len(payload)
                        and existing.checksum_sha256 == actual
                        and existing.start_seconds == start_seconds
                        and existing.end_seconds == end_seconds
                    )
                    if same:
                        return {"accepted": True, "replayed": True, "chunk_id": chunk_id}
                    raise IngestionConflict("chunk index was already committed with different identity or content")
                ordered = session.query(IngestionChunkRecord).filter_by(
                    ingestion_id=ingestion_id
                ).order_by(IngestionChunkRecord.chunk_index).all()
                contiguous = 0
                for item in ordered:
                    if item.chunk_index != contiguous:
                        break
                    contiguous += 1
                if chunk_index >= contiguous + row.max_pending_chunks:
                    raise IngestionBackpressure("chunk is outside the bounded reorder window")
                if row.state == "FINALIZING":
                    raise IngestionConflict("finalization has already started")
                chunk_size = row.chunk_size_bytes
                job_id = row.job_id
                job = session.get(JobRecord, row.job_id)
                owner_tenant_id = (
                    job.owner_tenant_id if job is not None else None
                )
                tenant_id = owner_tenant_id or "system"

            if self._upload_admission is not None:
                from .upload_admission import (
                    UploadAdmissionBackpressure,
                    UploadAdmissionIdentityError,
                )
                logical_key = "chunks/{:08d}".format(chunk_index)
                object_uri = self._store.uri_for_ingestion(logical_key, ingestion_id)
                try:
                    request_id = self._upload_admission.enqueue(
                        ingestion_id,
                        job_id,
                        owner_tenant_id,
                        chunk_id,
                        object_uri,
                        wait_seconds=max(self._upload_wait, 0.01),
                    )
                    durable_reservation = self._upload_admission.wait_for_reservation(
                        request_id,
                        max(self._upload_wait, 0.01),
                    )
                except (UploadAdmissionBackpressure, UploadAdmissionIdentityError) as exc:
                    try:
                        if "request_id" in locals():
                            self._upload_admission.cancel(
                                request_id, "admission_identity_or_capacity_unavailable"
                            )
                    except Exception:
                        pass
                    raise IngestionBackpressure(str(exc)) from exc
                except Exception:
                    try:
                        if "request_id" in locals():
                            self._upload_admission.cancel(
                                request_id, "admission_reservation_failed"
                            )
                    except Exception:
                        pass
                    raise
                if durable_reservation is None:
                    raise IngestionBackpressure(
                        "fair upload admission queue did not reserve capacity before its deadline"
                    )
                distributed_reservation = durable_reservation["slot"]
            else:
                distributed_reservation = self._acquire_distributed_upload_slot(tenant_id)
                if self._engine.dialect.name == "postgresql" and distributed_reservation is None:
                    raise IngestionBackpressure(
                        "shared global or tenant upload capacity is exhausted"
                    )

            configured_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT or tempfile.gettempdir()
            scratch_root = ensure_safe_scratch_root(
                os.path.realpath(configured_root),
                create=False,
                reject_percent=False,
            )
            session_key = hashlib.sha256(
                str(ingestion_id).encode("utf-8")
            ).hexdigest()[:16]
            with tempfile.TemporaryDirectory(
                    prefix="video-ingestion-{}-chunk-".format(session_key),
                    dir=scratch_root) as scratch_directory:
                ensure_private_scratch_directory(scratch_directory, scratch_root)
                stored = self._store.put_bytes_for_ingestion(
                    payload,
                    "chunks/{:08d}".format(chunk_index),
                    ingestion_id,
                    scratch_directory,
                    scratch_root,
                    media_type="application/octet-stream",
                    chunk_id=chunk_id,
                )
            if durable_reservation is not None:
                if stored["uri"] != durable_reservation["object_uri"]:
                    raise IngestionConflict(
                        "uploaded object URI differs from its durable admission reservation"
                    )
                self._upload_admission.release_connection(durable_reservation)
                distributed_reservation = None
            else:
                # The distributed reservation protects the object-store upload,
                # not the subsequent ledger transaction. Release its dedicated
                # connection before opening a ledger session so small SQLAlchemy
                # pools (including pool_size=1) retain capacity for commit/cleanup.
                self._release_distributed_upload_slot(distributed_reservation)
                distributed_reservation = None

            replayed = False
            try:
                with self._sessions.begin() as session:
                    if durable_reservation is not None:
                        admission = (
                            session.query(UploadAdmissionRequestRecord)
                            .filter_by(id=durable_reservation["request_id"])
                            .with_for_update()
                            .one_or_none()
                        )
                        if (
                            admission is None
                            or admission.state != "RESERVED"
                            or admission.generation != durable_reservation["generation"]
                            or admission.lease_token_sha256
                            != durable_reservation["lease_token_sha256"]
                        ):
                            raise IngestionConflict(
                                "durable upload admission lease was fenced before ledger commit"
                            )
                    row = session.query(IngestionSessionRecord).filter_by(
                        id=ingestion_id
                    ).with_for_update().one()
                    if row.state != "OPEN":
                        raise IngestionCancelled("ingestion stopped while chunk was uploading")
                    existing = session.query(IngestionChunkRecord).filter_by(
                        ingestion_id=ingestion_id, chunk_index=chunk_index
                    ).one_or_none()
                    if existing:
                        same = (
                            existing.chunk_id == chunk_id and existing.checksum_sha256 == actual
                            and existing.byte_offset == byte_offset and existing.size_bytes == len(payload)
                            and existing.start_seconds == start_seconds
                            and existing.end_seconds == end_seconds
                        )
                        if same:
                            replayed = True
                        else:
                            raise IngestionConflict("concurrent chunk writer committed a conflicting chunk")
                    else:
                        identity = session.query(IngestionChunkRecord).filter_by(
                            ingestion_id=ingestion_id, chunk_id=chunk_id
                        ).one_or_none()
                        if identity is not None:
                            raise IngestionConflict("chunk identity was concurrently committed at a different index")
                        ordered = session.query(IngestionChunkRecord).filter_by(
                            ingestion_id=ingestion_id
                        ).order_by(IngestionChunkRecord.chunk_index).all()
                        contiguous = 0
                        for item in ordered:
                            if item.chunk_index != contiguous:
                                break
                            contiguous += 1
                        if chunk_index >= contiguous + row.max_pending_chunks:
                            raise IngestionBackpressure("chunk is outside the bounded reorder window")
                        session.add(IngestionChunkRecord(
                            id=new_id(), ingestion_id=ingestion_id, chunk_id=chunk_id,
                            chunk_index=chunk_index, byte_offset=byte_offset,
                            size_bytes=len(payload), checksum_sha256=actual,
                            object_uri=stored["uri"], start_seconds=start_seconds,
                            end_seconds=end_seconds, created_at=utcnow(),
                        ))
                        row.revision += 1
                        row.updated_at = utcnow()
                        self._enqueue_eligible_stage_dispatches(session, row)
                ledger_committed = True
            except Exception:
                with self._sessions() as session:
                    committed = session.query(IngestionChunkRecord).filter_by(
                        ingestion_id=ingestion_id, chunk_id=chunk_id
                    ).one_or_none()
                if committed is not None and committed.object_uri == stored["uri"]:
                    ledger_committed = True
                    cleanup_succeeded = True
                else:
                    cleanup_succeeded = False
                    try:
                        self._delete_uri(stored["uri"], ingestion_id, chunk_id)
                        cleanup_succeeded = True
                    except Exception as exc:
                        response = getattr(exc, "response", {}) or {}
                        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                        code = response.get("Error", {}).get("Code")
                        cleanup_succeeded = status == 404 or code in (
                            "404", "NoSuchKey", "NotFound"
                        )
                if durable_reservation is not None and not admission_completed:
                    outcome = (
                        "RELEASED" if ledger_committed
                        else "EXPIRED" if cleanup_succeeded
                        else "RECONCILE_REQUIRED"
                    )
                    error_code = (
                        None if ledger_committed or cleanup_succeeded
                        else "object_cleanup_pending"
                    )
                    admission_completed = self._upload_admission.complete_with_retry(
                        durable_reservation,
                        outcome=outcome,
                        error_code=error_code,
                    )
                    completion_obligation_retained = not admission_completed
                raise

            if durable_reservation is not None and not admission_completed:
                admission_completed = self._upload_admission.complete_with_retry(
                    durable_reservation,
                    outcome="RELEASED",
                )
                completion_obligation_retained = not admission_completed
            return {"accepted": True, "replayed": replayed, "chunk_id": chunk_id}
        except Exception:
            if (
                durable_reservation is not None
                and not admission_completed
                and not completion_obligation_retained
            ):
                cleanup_uris = []
                if stored is not None and stored.get("uri"):
                    cleanup_uris.append(stored["uri"])
                if object_uri is not None and object_uri not in cleanup_uris:
                    cleanup_uris.append(object_uri)
                cleanup_succeeded = True
                for cleanup_uri in cleanup_uris:
                    try:
                        with self._sessions() as session:
                            committed = session.query(IngestionChunkRecord).filter_by(
                                ingestion_id=ingestion_id,
                                chunk_id=chunk_id,
                            ).one_or_none()
                        if committed is not None and committed.object_uri == cleanup_uri:
                            ledger_committed = True
                            continue
                        self._delete_uri(cleanup_uri, ingestion_id, chunk_id)
                    except Exception as exc:
                        response = getattr(exc, "response", {}) or {}
                        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                        code = response.get("Error", {}).get("Code")
                        if status != 404 and code not in (
                            "404", "NoSuchKey", "NotFound"
                        ):
                            cleanup_succeeded = False
                            break
                if ledger_committed and cleanup_succeeded:
                    outcome = "RELEASED"
                    error_code = None
                else:
                    outcome = "EXPIRED" if cleanup_succeeded else "RECONCILE_REQUIRED"
                    error_code = None if cleanup_succeeded else "object_cleanup_pending"
                admission_completed = self._upload_admission.complete_with_retry(
                    durable_reservation,
                    outcome=outcome,
                    error_code=error_code,
                )
                completion_obligation_retained = not admission_completed
            raise
        finally:
            try:
                try:
                    if durable_reservation is not None:
                        self._upload_admission.release_connection(durable_reservation)
                    else:
                        self._release_distributed_upload_slot(distributed_reservation)
                except Exception:
                    # A lost admission connection releases PostgreSQL session locks;
                    # the durable RESERVED row remains counted until owner recovery.
                    pass
            finally:
                self._upload_slots.release()

    def progressive_view(self, ingestion_id):
        snapshot = self.get(ingestion_id)
        if snapshot["state"] in ("CANCELLED", "FAILED"):
            return {
                "status": "UNAVAILABLE",
                "revision": snapshot["revision"],
                "chunks": [],
                "contiguous_bytes": 0,
                "duration_seconds": None,
                "final_artifact_uri": None,
            }
        chunks = snapshot["chunks"]
        with self._sessions() as session:
            uris = {c.chunk_index: c.object_uri for c in session.query(IngestionChunkRecord).filter_by(ingestion_id=ingestion_id).all()}
        for chunk in chunks:
            chunk["artifact_uri"] = uris[chunk["index"]]
        contiguous = []
        expected_index = 0
        expected_offset = 0
        duration_start = None
        duration_end = None
        duration_contiguous = True
        for chunk in chunks:
            if chunk["index"] != expected_index or chunk["offset"] != expected_offset:
                break
            start = chunk["start_seconds"]
            end = chunk["end_seconds"]
            if duration_contiguous:
                if start is None or end is None:
                    duration_contiguous = False
                elif duration_start is None:
                    if abs(start) > 1e-6:
                        duration_contiguous = False
                    else:
                        duration_start = start
                        duration_end = end
                elif abs(start - duration_end) > 1e-6:
                    duration_contiguous = False
                else:
                    duration_end = end
            contiguous.append(chunk)
            expected_index += 1
            expected_offset += chunk["size_bytes"]
        covered_duration = (
            max(0.0, duration_end - duration_start)
            if duration_start is not None and duration_end is not None
            else None
        )
        return {
            "status": "PROVISIONAL" if contiguous else "UNAVAILABLE",
            "revision": snapshot["revision"],
            "chunks": contiguous,
            "contiguous_bytes": expected_offset,
            "duration_seconds": covered_duration,
            "final_artifact_uri": None,
        }

    @classmethod
    def _enqueue_eligible_stage_dispatches(cls, session, ingestion):
        """Persist/coalesce one pending plan wake-up with per-Stage evidence."""
        if ingestion.state in ("CANCELLED", "FAILED"):
            return 0
        workflow = session.query(WorkflowRecord).filter_by(
            job_id=ingestion.job_id
        ).one_or_none()
        job = session.get(JobRecord, ingestion.job_id)
        if (
            job is None
            or job.state in ("CANCEL_REQUESTED", "CANCELLED", "FAILED", "FINISHED")
            or workflow is None
            or not workflow.dispatch_enabled
            or workflow.state in ("CANCELLED", "FAILED", "FINISHED")
            or workflow.execution_plan_json is None
            or workflow.execution_plan_fingerprint is None
            or workflow.workflow_version is None
        ):
            return 0

        # Serialize wake-up coalescing for this workflow without acquiring the
        # Workflow row lock (which would invert the Outbox -> Workflow order
        # used by capacity refusal and cancellation paths).
        if session.bind.dialect.name == "postgresql":
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:workflow_id))"),
                {"workflow_id": workflow.id},
            )

        chunks = session.query(IngestionChunkRecord).filter_by(
            ingestion_id=ingestion.id
        ).order_by(IngestionChunkRecord.chunk_index).all()
        contiguous_bytes = 0
        expected_index = 0
        expected_offset = 0
        for chunk in chunks:
            if (
                chunk.chunk_index != expected_index
                or chunk.byte_offset != expected_offset
            ):
                break
            contiguous_bytes += chunk.size_bytes
            expected_offset += chunk.size_bytes
            expected_index += 1
        duration_seconds = cls._contiguous_duration_seconds(chunks)

        stages = session.query(StageRecord).filter_by(
            workflow_id=workflow.id
        ).order_by(StageRecord.ordinal).all()
        enqueued = 0
        tenant_id = _ensure_tenant_dispatch_cursor(
            session, ingestion.job_id, now=utcnow()
        )
        for stage in stages:
            if stage.status not in ("PENDING", "RETRY_WAIT"):
                continue
            contract = (stage.input_contract_json or {}).get(
                "provisional_input"
            )
            if (
                not isinstance(contract, dict)
                or contract.get("ingestion_id") != ingestion.id
                or contract.get("version") != 1
            ):
                continue
            if contract.get("mode") == "COMPLETE_SOURCE":
                if ingestion.state != "COMPLETE":
                    continue
            elif contract.get("mode") != "PROVISIONAL_PREFIX":
                continue
            if contiguous_bytes < contract.get("min_bytes", 1):
                continue
            minimum_duration = contract.get("min_duration_seconds", 0)
            if minimum_duration and (
                duration_seconds is None
                or duration_seconds < minimum_duration
            ):
                continue

            evaluated_at = utcnow()
            contract_hash = hashlib.sha256(
                json.dumps(
                    contract, sort_keys=True, separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
            ).hexdigest()
            evidence = {
                "eligible_stage_key": stage.stage_key,
                "eligible_stage_id": stage.id,
                "source_ingestion_id": ingestion.id,
                "source_revision": ingestion.revision,
                "source_state": ingestion.state,
                "input_contract_version": contract["version"],
                "input_contract_sha256": contract_hash,
                "eligibility_decision": "SATISFIED",
                "contiguous_prefix_bytes": contiguous_bytes,
                "contiguous_prefix_duration_seconds": duration_seconds,
                "minimum_bytes": contract.get("min_bytes", 1),
                "minimum_duration_seconds": minimum_duration,
                "evaluated_at": evaluated_at.isoformat(),
            }

            # Only a still-PENDING wake-up can safely observe a later Stage
            # transition. PROCESSING/PUBLISHED deliveries may already have
            # copied their payload, so a new wake-up is required for them.
            existing = session.query(OutboxRecord).filter_by(
                workflow_id=workflow.id,
                event_type="WORKFLOW_PLAN_DISPATCH",
                state="PENDING",
            ).order_by(
                OutboxRecord.created_at, OutboxRecord.id
            ).with_for_update().first()
            if existing is not None:
                payload = dict(existing.payload_json or {})
                entries = payload.get("eligible_stages")
                if not isinstance(entries, list):
                    legacy = {
                        key: payload.get(key)
                        for key in (
                            "eligible_stage_key", "eligible_stage_id",
                            "source_ingestion_id", "source_revision",
                            "source_state", "input_contract_version",
                            "input_contract_sha256", "eligibility_decision",
                            "contiguous_prefix_bytes",
                            "contiguous_prefix_duration_seconds",
                            "minimum_bytes", "minimum_duration_seconds",
                            "evaluated_at",
                        )
                    }
                    entries = [legacy] if legacy.get("eligible_stage_id") else []
                entries = [
                    entry for entry in entries
                    if entry.get("eligible_stage_id") != stage.id
                ]
                entries.append(evidence)
                payload["eligible_stages"] = entries
                payload.update({
                    "schema_version": workflow.execution_plan_schema_version,
                    "job_id": ingestion.job_id,
                    "workflow_version": workflow.workflow_version,
                    "plan_fingerprint": workflow.execution_plan_fingerprint,
                })
                # Preserve the version-1 top-level fields for older consumers.
                payload.update(entries[0])
                existing.payload_json = payload
                existing.tenant_id = existing.tenant_id or tenant_id
                existing.updated_at = evaluated_at
                outbox_id = existing.id
                coalesced = True
            else:
                outbox_id = new_id()
                payload = {
                    "schema_version": workflow.execution_plan_schema_version,
                    "job_id": ingestion.job_id,
                    "workflow_version": workflow.workflow_version,
                    "plan_fingerprint": workflow.execution_plan_fingerprint,
                    "eligible_stages": [evidence],
                    **evidence,
                }
                session.add(OutboxRecord(
                    id=outbox_id,
                    job_id=ingestion.job_id,
                    workflow_id=workflow.id,
                    tenant_id=tenant_id,
                    event_type="WORKFLOW_PLAN_DISPATCH",
                    schema_version=workflow.execution_plan_schema_version,
                    plan_version=workflow.workflow_version,
                    plan_fingerprint=workflow.execution_plan_fingerprint,
                    dedupe_key="workflow.input-ready:{}:{}".format(
                        workflow.id, outbox_id
                    ),
                    payload_json=payload,
                    state="PENDING",
                    attempts=0,
                    available_at=evaluated_at,
                    created_at=evaluated_at,
                    updated_at=evaluated_at,
                ))
                coalesced = False

            _record_event(
                session,
                ingestion.job_id,
                workflow.id,
                "STAGE_INPUT_CONTRACT_SATISFIED",
                stage_id=stage.id,
                payload={
                    "outbox_id": outbox_id,
                    "coalesced": coalesced,
                    "ingestion_id": ingestion.id,
                    "ingestion_revision": ingestion.revision,
                    "contiguous_bytes": contiguous_bytes,
                    "duration_seconds": duration_seconds,
                },
            )
            if not coalesced:
                enqueued += 1
        return enqueued

    def input_contract_satisfied(self, ingestion_id, contract):
        if not isinstance(contract, InputContract):
            raise TypeError("contract must be an InputContract")
        view = self.progressive_view(ingestion_id)
        snapshot = self.get(ingestion_id)
        if contract.require_complete_source and snapshot["state"] != "COMPLETE":
            return False
        if view["contiguous_bytes"] < contract.min_bytes:
            return False
        if contract.min_duration_seconds:
            if view["duration_seconds"] is None or view["duration_seconds"] < contract.min_duration_seconds:
                return False
        return True

    def register_scratch(
        self,
        ingestion_id,
        token_hash,
        purpose,
        root_path,
        root_info,
        child_name,
        worker_id,
        boot_id,
        process_pid,
        process_start_ticks,
        pid_namespace_inode,
    ):
        """Commit ingestion scratch ownership before creating its child."""
        now = utcnow()
        if not isinstance(ingestion_id, str) or not _INGESTION_ID.fullmatch(ingestion_id):
            raise ValueError("ingestion_id is invalid")
        if not isinstance(token_hash, str) or not _SHA256.fullmatch(token_hash):
            raise ValueError("finalization token hash must be lowercase SHA-256")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id.strip()) > 255:
            raise ValueError("stable host worker identity is required")
        if not isinstance(boot_id, str) or not boot_id or len(boot_id) > 64 or boot_id == "unknown":
            raise ValueError("known host boot identity is required")
        process_identity = (process_pid, process_start_ticks, pid_namespace_inode)
        if any(
            not isinstance(value, int) or isinstance(value, bool) or value <= 0
            for value in process_identity
        ):
            raise ValueError("verified finalizer process identity is required")
        if not isinstance(purpose, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", purpose):
            raise ValueError("scratch purpose is invalid")
        if not isinstance(child_name, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,255}", child_name
        ):
            raise ValueError("scratch child name is invalid")
        if not os.path.isabs(root_path) or root_info.st_dev <= 0 or root_info.st_ino <= 0:
            raise ValueError("scratch root identity is invalid")

        with self._sessions.begin() as session:
            owner = session.query(IngestionSessionRecord).filter_by(
                id=ingestion_id
            ).with_for_update().one_or_none()
            if owner is None:
                raise KeyError("ingestion not found")
            if (
                owner.state != "FINALIZING"
                or owner.finalization_token_sha256 != token_hash
                or owner.finalization_lease_expires_at is None
                or _as_utc(owner.finalization_lease_expires_at) <= now
                or owner.finalization_worker_id != worker_id.strip()
                or owner.finalization_boot_id != boot_id
                or owner.finalization_process_pid != process_pid
                or owner.finalization_process_start_ticks != process_start_ticks
                or owner.finalization_pid_namespace_inode != pid_namespace_inode
            ):
                raise IngestionFinalizationBusy(
                    "ingestion finalization lease was lost before scratch registration"
                )

            existing = session.query(WorkflowScratchOwnershipRecord).filter_by(
                owner_kind="INGESTION",
                owner_id=ingestion_id,
                ingestion_id=ingestion_id,
                purpose=purpose,
                lease_identity_sha256=token_hash,
            ).with_for_update().all()
            if len(existing) > 1:
                raise IngestionConflict(
                    "one finalization lease has multiple scratch ownership records"
                )
            if existing:
                record = existing[0]
                if (
                    record.root_path != root_path
                    or record.root_device != root_info.st_dev
                    or record.root_inode != root_info.st_ino
                    or record.worker_id != worker_id.strip()
                    or record.boot_id != boot_id
                    or record.process_pid != process_pid
                    or record.process_start_ticks != process_start_ticks
                    or record.pid_namespace_inode != pid_namespace_inode
                ):
                    raise IngestionConflict(
                        "finalization scratch registration changed its root or host identity"
                    )
                if record.state != "ALLOCATING":
                    raise IngestionFinalizationBusy(
                        "finalization scratch registration is no longer allocatable"
                    )
                return {
                    "record_id": record.id,
                    "child_name": record.child_name,
                    "state": record.state,
                }

            record = WorkflowScratchOwnershipRecord(
                id=new_id(),
                owner_kind="INGESTION",
                owner_id=ingestion_id,
                attempt_id=None,
                stage_id=None,
                ingestion_id=ingestion_id,
                purpose=purpose,
                root_path=root_path,
                root_device=root_info.st_dev,
                root_inode=root_info.st_ino,
                child_name=child_name,
                child_device=None,
                child_inode=None,
                worker_id=worker_id.strip(),
                boot_id=boot_id,
                lease_identity_sha256=token_hash,
                process_pid=process_pid,
                process_start_ticks=process_start_ticks,
                pid_namespace_inode=pid_namespace_inode,
                state="ALLOCATING",
                cleanup_attempts=0,
                registered_at=now,
                updated_at=now,
            )
            session.add(record)
            session.flush()
            return {
                "record_id": record.id,
                "child_name": record.child_name,
                "state": record.state,
            }

    def activate_scratch(
        self,
        record_id,
        ingestion_id,
        token_hash,
        process_pid,
        process_start_ticks,
        pid_namespace_inode,
        root_info,
        child_info,
    ):
        """Fence ACTIVE publication on the current ingestion finalization lease."""
        now = utcnow()
        with self._sessions.begin() as session:
            owner = session.query(IngestionSessionRecord).filter_by(
                id=ingestion_id
            ).with_for_update().one_or_none()
            if owner is None:
                raise KeyError("ingestion not found")
            if (
                owner.state != "FINALIZING"
                or owner.finalization_token_sha256 != token_hash
                or owner.finalization_lease_expires_at is None
                or _as_utc(owner.finalization_lease_expires_at) <= now
                or owner.finalization_process_pid != process_pid
                or owner.finalization_process_start_ticks != process_start_ticks
                or owner.finalization_pid_namespace_inode != pid_namespace_inode
            ):
                raise IngestionFinalizationBusy(
                    "ingestion finalization lease or process identity was lost before scratch activation"
                )
            record = session.query(WorkflowScratchOwnershipRecord).filter_by(
                id=record_id,
                owner_kind="INGESTION",
                owner_id=ingestion_id,
                ingestion_id=ingestion_id,
                lease_identity_sha256=token_hash,
            ).with_for_update().one_or_none()
            if record is None:
                raise IngestionConflict("ingestion scratch ownership record was lost")
            if (
                record.worker_id != owner.finalization_worker_id
                or record.boot_id != owner.finalization_boot_id
                or record.process_pid != process_pid
                or record.process_start_ticks != process_start_ticks
                or record.pid_namespace_inode != pid_namespace_inode
                or record.process_pid != owner.finalization_process_pid
                or record.process_start_ticks != owner.finalization_process_start_ticks
                or record.pid_namespace_inode != owner.finalization_pid_namespace_inode
                or root_info.st_dev != record.root_device
                or root_info.st_ino != record.root_inode
                or child_info.st_dev != record.root_device
                or child_info.st_ino <= 0
            ):
                raise IngestionConflict(
                    "ingestion scratch child or host identity does not match its registration"
                )
            if record.state == "ACTIVE":
                if (
                    record.child_device == child_info.st_dev
                    and record.child_inode == child_info.st_ino
                ):
                    return record.id
                raise IngestionConflict(
                    "ingestion scratch activation attempted to replace a child identity"
                )
            if record.state != "ALLOCATING":
                raise IngestionConflict(
                    "ingestion scratch record is not in the allocating state"
                )
            record.child_device = child_info.st_dev
            record.child_inode = child_info.st_ino
            record.state = "ACTIVE"
            record.updated_at = now
            return record.id

    def finish_scratch(
        self, record_id, ingestion_id, token_hash, outcome, reason=None, child_info=None
    ):
        """Record cleanup for this exact lease-owned directory, never a newer one."""
        transitions = {
            "ALLOCATING": {"MISSING", "QUARANTINED"},
            "ACTIVE": {"CLEANED", "MISSING", "QUARANTINED", "CLEANUP_PENDING"},
            "CLEANUP_PENDING": {"CLEANED", "MISSING", "QUARANTINED"},
        }
        if outcome not in {"CLEANED", "MISSING", "QUARANTINED", "CLEANUP_PENDING"}:
            raise ValueError("scratch cleanup outcome is invalid")
        if reason is not None and (
            not isinstance(reason, str) or not _SCRATCH_ERROR_CODE.fullmatch(reason)
        ):
            raise ValueError("scratch cleanup reason must be a bounded safe error code")
        if outcome in {"QUARANTINED", "CLEANUP_PENDING"} and reason is None:
            raise ValueError("quarantine and retry states require a safe error code")
        if outcome == "CLEANED" and reason is not None:
            raise ValueError("cleaned scratch records cannot retain an error code")
        now = utcnow()
        with self._sessions.begin() as session:
            record = session.query(WorkflowScratchOwnershipRecord).filter_by(
                id=record_id,
                owner_kind="INGESTION",
                owner_id=ingestion_id,
                ingestion_id=ingestion_id,
                lease_identity_sha256=token_hash,
            ).with_for_update().one_or_none()
            if record is None:
                raise IngestionConflict("ingestion scratch ownership record was lost")
            has_child_identity = (
                record.child_device is not None and record.child_inode is not None
            )
            if has_child_identity:
                if child_info is None or (
                    record.child_device != child_info.st_dev
                    or record.child_inode != child_info.st_ino
                ):
                    raise IngestionConflict(
                        "ingestion scratch cleanup child identity does not match its owner record"
                    )
            elif child_info is not None and outcome not in {"MISSING", "QUARANTINED"}:
                raise IngestionConflict(
                    "uncommitted ingestion scratch cannot supply this cleanup child identity"
                )
            if record.state == outcome:
                return record.state
            if outcome not in transitions.get(record.state, set()):
                raise IngestionConflict(
                    "ingestion scratch cleanup attempted an invalid state transition"
                )
            if outcome in {"CLEANED", "CLEANUP_PENDING"} and (
                record.child_device is None or record.child_inode is None
            ):
                raise IngestionConflict(
                    "ingestion scratch cleanup requires a committed child identity"
                )
            record.state = outcome
            record.last_error_code = reason
            record.updated_at = now
            record.cleanup_completed_at = now if outcome == "CLEANED" else None
            if outcome == "CLEANUP_PENDING":
                record.cleanup_attempts = (record.cleanup_attempts or 0) + 1
                record.next_retry_at = now + timedelta(seconds=30)
            else:
                record.next_retry_at = None
            return record.state

    def _renew_finalization_lease(
        self,
        ingestion_id,
        token_hash,
        worker_id,
        boot_id,
        process_pid,
        process_start_ticks,
        pid_namespace_inode,
    ):
        now = utcnow()
        with self._sessions.begin() as session:
            updated = session.query(IngestionSessionRecord).filter(
                IngestionSessionRecord.id == ingestion_id,
                IngestionSessionRecord.state == "FINALIZING",
                IngestionSessionRecord.finalization_token_sha256 == token_hash,
                IngestionSessionRecord.finalization_lease_expires_at > now,
                IngestionSessionRecord.finalization_worker_id == worker_id,
                IngestionSessionRecord.finalization_boot_id == boot_id,
                IngestionSessionRecord.finalization_process_pid == process_pid,
                IngestionSessionRecord.finalization_process_start_ticks == process_start_ticks,
                IngestionSessionRecord.finalization_pid_namespace_inode == pid_namespace_inode,
            ).update({
                IngestionSessionRecord.finalization_lease_expires_at:
                    now + timedelta(seconds=_FINALIZATION_LEASE_SECONDS),
                IngestionSessionRecord.updated_at: now,
            }, synchronize_session=False)
            if updated != 1:
                raise IngestionFinalizationBusy(
                    "finalization lease expired or was acquired by another worker"
                )

    def _release_finalization_lease(self, ingestion_id, token_hash):
        now = utcnow()
        with self._sessions.begin() as session:
            session.query(IngestionSessionRecord).filter(
                IngestionSessionRecord.id == ingestion_id,
                IngestionSessionRecord.state == "FINALIZING",
                IngestionSessionRecord.finalization_token_sha256 == token_hash,
            ).update({
                IngestionSessionRecord.state: "OPEN",
                IngestionSessionRecord.finalization_token_sha256: None,
                IngestionSessionRecord.finalization_lease_expires_at: None,
                IngestionSessionRecord.finalization_worker_id: None,
                IngestionSessionRecord.finalization_boot_id: None,
                IngestionSessionRecord.finalization_process_pid: None,
                IngestionSessionRecord.finalization_process_start_ticks: None,
                IngestionSessionRecord.finalization_pid_namespace_inode: None,
                IngestionSessionRecord.revision:
                    IngestionSessionRecord.revision + 1,
                IngestionSessionRecord.updated_at: now,
            }, synchronize_session=False)

    def finalize(self, ingestion_id):
        configured_root = settings.WORKFLOW_INGESTION_SCRATCH_ROOT or tempfile.gettempdir()
        scratch_root = ensure_safe_scratch_root(
            configured_root,
            create=False,
            reject_percent=False,
        )
        token_hash = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
        worker_id = (
            settings.WORKFLOW_HOST_WORKER_ID
            or settings.ATTEMPT_CGROUP_V2_WORKER_ID
            or None
        )
        boot_id = read_boot_id() if worker_id else None
        if not boot_id or boot_id == "unknown":
            worker_id = None
            boot_id = None
        process_identity = None
        if worker_id and boot_id:
            try:
                process_identity = read_process_identity(os.getpid())
            except ScratchPathIdentityError:
                process_identity = None
            if (
                process_identity is None
                or process_identity["pid"] != os.getpid()
                or process_identity["pid_namespace_inode"]
                != process_identity["current_pid_namespace_inode"]
            ):
                process_identity = None
        process_pid = process_identity["pid"] if process_identity else None
        process_start_ticks = (
            process_identity["start_ticks"] if process_identity else None
        )
        pid_namespace_inode = (
            process_identity["pid_namespace_inode"] if process_identity else None
        )
        current_pid_namespace_inode = (
            process_identity["current_pid_namespace_inode"]
            if process_identity else None
        )
        now = utcnow()
        with self._sessions.begin() as session:
            row = session.query(IngestionSessionRecord).filter_by(
                id=ingestion_id
            ).with_for_update().one()
            if row.state == "COMPLETE":
                chunks = session.query(IngestionChunkRecord).filter_by(
                    ingestion_id=ingestion_id
                ).order_by(IngestionChunkRecord.chunk_index).all()
                return self._snapshot(row, chunks)
            if row.state not in ("OPEN", "FINALIZING"):
                raise IngestionCancelled("ingestion cannot be finalized")
            if row.expected_size_bytes is None:
                raise ValueError("expected_size_bytes is required before finalization")
            if row.state == "FINALIZING":
                lease_expires_at = _as_utc(row.finalization_lease_expires_at)
                if lease_expires_at is None or lease_expires_at > now:
                    raise IngestionFinalizationBusy(
                        "another worker currently owns ingestion finalization"
                    )
                if not _previous_finalizer_is_terminal(
                    row,
                    worker_id,
                    boot_id,
                    current_pid_namespace_inode,
                ):
                    raise IngestionFinalizationBusy(
                        "expired finalization lease still has a live or unverifiable process owner"
                    )
            chunks = session.query(IngestionChunkRecord).filter_by(
                ingestion_id=ingestion_id
            ).order_by(IngestionChunkRecord.chunk_index).all()
            expected_count = (row.expected_size_bytes + row.chunk_size_bytes - 1) // row.chunk_size_bytes
            if len(chunks) != expected_count:
                raise IncompleteIngestion("one or more source chunks are missing")
            offset = 0
            for index, chunk in enumerate(chunks):
                if chunk.chunk_index != index or chunk.byte_offset != offset:
                    raise IncompleteIngestion("source chunks contain an ordering gap")
                expected_chunk_size = min(row.chunk_size_bytes, row.expected_size_bytes - offset)
                if chunk.size_bytes != expected_chunk_size:
                    raise IncompleteIngestion("source chunk size does not match its declared range")
                offset += chunk.size_bytes
            if offset != row.expected_size_bytes:
                raise IncompleteIngestion("source byte ranges do not cover the declared source")
            source_name = row.source_name
            expected_size = row.expected_size_bytes
            expected_hash = row.expected_sha256
            chunk_rows = [{
                "uri": c.object_uri, "sha256": c.checksum_sha256,
                "size": c.size_bytes,
            } for c in chunks]
            row.state = "FINALIZING"
            row.finalization_token_sha256 = token_hash
            row.finalization_lease_expires_at = now + timedelta(
                seconds=_FINALIZATION_LEASE_SECONDS
            )
            row.finalization_worker_id = worker_id
            row.finalization_boot_id = boot_id
            row.finalization_process_pid = process_pid
            row.finalization_process_start_ticks = process_start_ticks
            row.finalization_pid_namespace_inode = pid_namespace_inode
            row.finalization_attempts = (row.finalization_attempts or 0) + 1
            row.revision += 1
            row.updated_at = now

        # The durable lease is acquired before any expensive assembly. A worker
        # crash leaves an expiring claim that another worker can safely reclaim.
        with ingestion_temporary_directory(
            self,
            ingestion_id,
            token_hash,
            worker_id,
            boot_id,
            process_pid,
            process_start_ticks,
            pid_namespace_inode,
            scratch_root,
            bool(settings.WORKFLOW_INGESTION_SCRATCH_ROOT),
            purpose="finalize",
        ) as directory:
            assembled = os.path.join(directory, "source")
            digest = hashlib.sha256()
            total = 0
            for index, chunk in enumerate(chunk_rows):
                self._renew_finalization_lease(
                    ingestion_id,
                    token_hash,
                    worker_id,
                    boot_id,
                    process_pid,
                    process_start_ticks,
                    pid_namespace_inode,
                )
                path = os.path.join(directory, "chunk-{:08d}".format(index))
                self._store.download_file(chunk["uri"], path, expected_sha256=chunk["sha256"])
                with open(path, "rb") as source, open(assembled, "ab") as target:
                    while True:
                        block = source.read(1024 * 1024)
                        if not block:
                            break
                        target.write(block)
                        digest.update(block)
                        total += len(block)
                os.unlink(path)
            final_hash = digest.hexdigest()
            if total != expected_size:
                self._release_finalization_lease(ingestion_id, token_hash)
                raise IngestionConflict("assembled source size does not match the declared size")
            if expected_hash is not None and final_hash != expected_hash:
                self._release_finalization_lease(ingestion_id, token_hash)
                raise IngestionConflict("assembled source checksum mismatch")

            self._renew_finalization_lease(
                ingestion_id,
                token_hash,
                worker_id,
                boot_id,
                process_pid,
                process_start_ticks,
                pid_namespace_inode,
            )
            published = self._store.put_file_for_ingestion(
                assembled,
                "source/{}".format(source_name),
                ingestion_id,
                directory,
                scratch_root,
                media_type="application/octet-stream",
            )
            readback = self._store.download_file(
                published["uri"],
                os.path.join(directory, "published-readback"),
                expected_sha256=final_hash,
            )
            if (
                readback["size_bytes"] != total
                or readback["checksum_sha256"] != final_hash
            ):
                raise IngestionConflict("final source readback validation failed")

        with self._sessions.begin() as session:
            row = session.query(IngestionSessionRecord).filter_by(
                id=ingestion_id
            ).with_for_update().one()
            if row.state == "COMPLETE":
                chunks = session.query(IngestionChunkRecord).filter_by(
                    ingestion_id=ingestion_id
                ).order_by(IngestionChunkRecord.chunk_index).all()
                if row.final_sha256 != final_hash or row.final_size_bytes != total:
                    raise IngestionConflict("completed ingestion differs from this finalization")
                return self._snapshot(row, chunks)
            active_lease = session.query(IngestionSessionRecord.id).filter(
                IngestionSessionRecord.id == ingestion_id,
                IngestionSessionRecord.state == "FINALIZING",
                IngestionSessionRecord.finalization_token_sha256 == token_hash,
                IngestionSessionRecord.finalization_lease_expires_at > utcnow(),
                IngestionSessionRecord.finalization_worker_id == worker_id,
                IngestionSessionRecord.finalization_boot_id == boot_id,
                IngestionSessionRecord.finalization_process_pid == process_pid,
                IngestionSessionRecord.finalization_process_start_ticks == process_start_ticks,
                IngestionSessionRecord.finalization_pid_namespace_inode == pid_namespace_inode,
            ).first()
            if active_lease is None:
                raise IngestionFinalizationBusy(
                    "finalization lease expired or was acquired by another worker"
                )
            artifact_id = new_id()
            session.add(ArtifactRecord(
                id=artifact_id, job_id=row.job_id, stage_id=None, attempt_id=None,
                artifact_type="source", logical_name=row.source_name,
                uri=published["uri"], media_type="application/octet-stream",
                size_bytes=total, checksum_sha256=final_hash, status="AVAILABLE",
                metadata_json={"ingestion_id": ingestion_id, "publication_state": "VALIDATED"},
                created_at=utcnow(),
            ))
            session.flush()
            row.final_artifact_id = artifact_id
            row.final_artifact_uri = published["uri"]
            row.final_size_bytes = total
            row.final_sha256 = final_hash
            row.state = "COMPLETE"
            row.finalization_token_sha256 = None
            row.finalization_lease_expires_at = None
            row.finalization_worker_id = None
            row.finalization_boot_id = None
            row.finalization_process_pid = None
            row.finalization_process_start_ticks = None
            row.finalization_pid_namespace_inode = None
            row.revision += 1
            row.updated_at = utcnow()
            self._enqueue_eligible_stage_dispatches(session, row)
        return self.get(ingestion_id)

    def cancel(self, ingestion_id):
        worker_id = (
            settings.WORKFLOW_HOST_WORKER_ID
            or settings.ATTEMPT_CGROUP_V2_WORKER_ID
            or None
        )
        boot_id = read_boot_id() if worker_id else None
        current_identity = None
        if worker_id and boot_id and boot_id != "unknown":
            try:
                current_identity = read_process_identity(os.getpid())
            except ScratchPathIdentityError:
                current_identity = None
        current_pid_namespace_inode = None
        if (
            current_identity is not None
            and current_identity["pid"] == os.getpid()
            and current_identity["pid_namespace_inode"]
            == current_identity["current_pid_namespace_inode"]
        ):
            current_pid_namespace_inode = current_identity["pid_namespace_inode"]
        now = utcnow()
        with self._sessions.begin() as session:
            row = session.query(IngestionSessionRecord).filter_by(
                id=ingestion_id
            ).with_for_update().one()
            if row.state == "COMPLETE":
                raise IngestionConflict("a completed source cannot be cancelled")
            if row.state == "FINALIZING":
                lease_expires_at = _as_utc(row.finalization_lease_expires_at)
                if lease_expires_at is None or lease_expires_at > now:
                    raise IngestionFinalizationBusy(
                        "finalization lease has not expired; cancellation cannot win yet"
                    )
                if not _previous_finalizer_is_terminal(
                    row,
                    worker_id,
                    boot_id,
                    current_pid_namespace_inode,
                ):
                    raise IngestionFinalizationBusy(
                        "prior finalizer process is live or its terminality cannot be verified"
                    )
            if row.state != "CANCELLED":
                row.state = "CANCELLED"
                row.finalization_token_sha256 = None
                row.finalization_lease_expires_at = None
                row.finalization_worker_id = None
                row.finalization_boot_id = None
                row.finalization_process_pid = None
                row.finalization_process_start_ticks = None
                row.finalization_pid_namespace_inode = None
                row.revision += 1
                row.cleanup_pending = True
                row.updated_at = now

            # Remove only this ingestion's eligibility evidence. A coalesced
            # pending wake-up may still be needed by another Stage/ingestion.
            pending_intents = session.query(OutboxRecord).filter_by(
                job_id=row.job_id,
                event_type="WORKFLOW_PLAN_DISPATCH",
                state="PENDING",
            ).order_by(OutboxRecord.id).with_for_update().all()
            for intent in pending_intents:
                payload = dict(intent.payload_json or {})
                entries = payload.get("eligible_stages")
                if isinstance(entries, list):
                    remaining = [
                        entry for entry in entries
                        if entry.get("source_ingestion_id") != ingestion_id
                    ]
                    if len(remaining) == len(entries):
                        continue
                    payload["eligible_stages"] = remaining
                    if not remaining:
                        intent.payload_json = payload
                        intent.state = "CANCELLED"
                        intent.updated_at = utcnow()
                        continue
                    payload.update(remaining[0])
                    intent.payload_json = payload
                    intent.updated_at = utcnow()
                elif payload.get("source_ingestion_id") == ingestion_id:
                    intent.state = "CANCELLED"
                    intent.updated_at = utcnow()
        self.cleanup_cancelled(ingestion_id)
        return self.get(ingestion_id)

    def cleanup_cancelled(self, ingestion_id):
        with self._sessions() as session:
            row = session.get(IngestionSessionRecord, ingestion_id)
            if row is None:
                raise KeyError("ingestion not found")
            if row.state != "CANCELLED":
                raise IngestionConflict("only cancelled ingestion objects may be cleaned")
            if row.final_artifact_id is not None or row.final_artifact_uri is not None:
                raise IngestionConflict(
                    "cancelled ingestion unexpectedly references a published final Artifact"
                )
            source_name = row.source_name
            uris = [c.object_uri for c in session.query(IngestionChunkRecord).filter_by(
                ingestion_id=ingestion_id
            ).all()]
        failed = False
        try:
            self._store.delete_file_for_ingestion(
                "source/{}".format(source_name),
                ingestion_id,
            )
        except Exception:
            failed = True
        for uri in uris:
            bucket, key = parse_artifact_uri(uri)
            try:
                self._store.client.delete_object(Bucket=bucket, Key=key)
            except Exception:
                failed = True
        with self._sessions.begin() as session:
            row = session.query(IngestionSessionRecord).filter_by(
                id=ingestion_id
            ).with_for_update().one()
            row.cleanup_pending = failed
            row.updated_at = utcnow()
        return not failed

    def close(self):
        if self._admission_engine is not None:
            self._admission_engine.dispose()
        self._engine.dispose()
