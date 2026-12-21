"""Durable, fair admission for incremental object uploads.

This coordinator is PostgreSQL-only. It persists capacity reservations before
object-store I/O; session advisory locks are an additional fast guard, not the
source of truth for active capacity after a connection is lost.
"""

import hashlib
import os
import secrets
import time
import threading
from datetime import timedelta, timezone

from sqlalchemy import and_, case, func, or_, text
from sqlalchemy.exc import SQLAlchemyError

from video_streaming.scratch_paths import read_process_identity
from .incremental_ingestion import (
    UploadAdmissionHostFenceCounterRecord,
    UploadAdmissionHostFenceRecord,
    UploadAdmissionRequestRecord,
    UploadAdmissionTenantCursorRecord,
)
from .repository import utcnow
from .scheduling import fair_upload_admission_order


_SCHEDULER_LOCK_KEY = "video-service:workflow-upload-admission:scheduler"
_ACTIVE_STATES = ("RESERVED", "RECONCILE_REQUIRED")
_TERMINAL_STATES = ("RELEASED", "CANCELLED", "EXPIRED")


def _lock_upload_admission_scheduler(session):
    """Serialize queue, lease, and operator-fence mutations on PostgreSQL."""
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return
    acquired = session.execute(
        text(
            "SELECT pg_try_advisory_xact_lock("
            "hashtextextended(:lock_key, 0))"
        ),
        {"lock_key": _SCHEDULER_LOCK_KEY},
    ).scalar()
    if not acquired:
        raise UploadAdmissionBackpressure(
            "upload admission scheduler is busy"
        )


def _fenced_owner_exists(session):
    """Correlated predicate for a fence newer than the reservation's epoch."""
    return (
        session.query(UploadAdmissionHostFenceRecord.id)
        .filter(
            UploadAdmissionHostFenceRecord.worker_id
            == UploadAdmissionRequestRecord.worker_id,
            UploadAdmissionHostFenceRecord.boot_id
            == UploadAdmissionRequestRecord.boot_id,
            UploadAdmissionHostFenceRecord.fence_epoch
            > UploadAdmissionRequestRecord.owner_fence_epoch,
        )
        .correlate(UploadAdmissionRequestRecord)
        .exists()
    )


def _reservation_owner_is_fenced(session, row):
    return session.query(UploadAdmissionHostFenceRecord.id).filter(
        UploadAdmissionHostFenceRecord.worker_id == row.worker_id,
        UploadAdmissionHostFenceRecord.boot_id == row.boot_id,
        UploadAdmissionHostFenceRecord.fence_epoch > row.owner_fence_epoch,
    ).first() is not None


def _current_boot_is_fenced(session, worker_id, boot_id):
    return session.query(UploadAdmissionHostFenceRecord.id).filter_by(
        worker_id=worker_id,
        boot_id=boot_id,
    ).first() is not None


def _current_fence_epoch(session, worker_id):
    counter = session.get(UploadAdmissionHostFenceCounterRecord, worker_id)
    recorded_epoch = (
        session.query(func.max(UploadAdmissionHostFenceRecord.fence_epoch))
        .filter_by(worker_id=worker_id)
        .scalar()
        or 0
    )
    counter_epoch = 0 if counter is None else counter.fence_epoch
    return max(counter_epoch, recorded_epoch)


def _bounded_audit_text(name, value, maximum):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("{} must be a non-empty string".format(name))
    value = value.strip()
    if len(value) > maximum:
        raise ValueError("{} must contain at most {} characters".format(name, maximum))
    return value


def _fence_record_snapshot(record, created):
    return {
        "id": record.id,
        "worker_id": record.worker_id,
        "boot_id": record.boot_id,
        "fence_epoch": record.fence_epoch,
        "operator_id": record.operator_id,
        "reason": record.reason,
        "evidence_ref": record.evidence_ref,
        "fenced_at": record.fenced_at.isoformat(),
        "created": bool(created),
    }


def fence_worker(
    sessions,
    worker_id,
    boot_id,
    operator_id,
    reason,
    evidence_ref,
    expected_fence_epoch,
):
    """Append an audited fence for one exact host boot epoch."""
    worker_id = _bounded_audit_text("worker_id", worker_id, 255)
    boot_id = _bounded_audit_text("boot_id", boot_id, 64)
    operator_id = _bounded_audit_text("operator_id", operator_id, 255)
    reason = _bounded_audit_text("reason", reason, 1000)
    evidence_ref = _bounded_audit_text("evidence_ref", evidence_ref, 2048)
    if worker_id.casefold() == "unknown":
        raise ValueError("worker_id must identify a known host")
    if boot_id.casefold() == "unknown":
        raise ValueError("boot_id must identify a known host boot epoch")
    if operator_id.casefold() == "unknown":
        raise ValueError("operator_id must identify the responsible operator")
    if (
        isinstance(expected_fence_epoch, bool)
        or not isinstance(expected_fence_epoch, int)
        or expected_fence_epoch < 0
        or expected_fence_epoch >= 2147483647
    ):
        raise ValueError(
            "expected_fence_epoch must be a non-negative 32-bit integer below exhaustion"
        )

    now = utcnow()
    with sessions.begin() as session:
        _lock_upload_admission_scheduler(session)
        existing = (
            session.query(UploadAdmissionHostFenceRecord)
            .filter_by(worker_id=worker_id, boot_id=boot_id)
            .one_or_none()
        )
        if existing is not None:
            same_audit = (
                existing.operator_id == operator_id
                and existing.reason == reason
                and existing.evidence_ref == evidence_ref
            )
            if not same_audit:
                raise UploadAdmissionConflict(
                    "this worker boot epoch is already fenced with different audit evidence"
                )
            return _fence_record_snapshot(existing, created=False)

        counter = (
            session.query(UploadAdmissionHostFenceCounterRecord)
            .filter_by(worker_id=worker_id)
            .with_for_update()
            .one_or_none()
        )
        recorded_epoch = (
            session.query(func.max(UploadAdmissionHostFenceRecord.fence_epoch))
            .filter_by(worker_id=worker_id)
            .scalar()
            or 0
        )
        if counter is None:
            counter = UploadAdmissionHostFenceCounterRecord(
                worker_id=worker_id,
                fence_epoch=recorded_epoch,
                updated_at=now,
            )
            session.add(counter)
            session.flush()
        elif counter.fence_epoch < recorded_epoch:
            counter.fence_epoch = recorded_epoch
            counter.updated_at = now
        if counter.fence_epoch != expected_fence_epoch:
            raise UploadAdmissionConflict(
                "worker fence epoch changed: expected {}, current {}".format(
                    expected_fence_epoch, counter.fence_epoch
                )
            )
        if counter.fence_epoch >= 2147483647:
            raise UploadAdmissionConflict("worker fence epoch is exhausted")
        next_epoch = counter.fence_epoch + 1
        counter.fence_epoch = next_epoch
        counter.updated_at = now
        record = UploadAdmissionHostFenceRecord(
            id=os.urandom(16).hex(),
            worker_id=worker_id,
            boot_id=boot_id,
            fence_epoch=next_epoch,
            operator_id=operator_id,
            reason=reason,
            evidence_ref=evidence_ref,
            fenced_at=now,
        )
        session.add(record)
        session.flush()
        return _fence_record_snapshot(record, created=True)


def get_worker_fence_state(sessions, worker_id, limit=100):
    """Read fence epochs and heartbeat observations without inferring host death."""
    worker_id = _bounded_audit_text("worker_id", worker_id, 255)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit must be an integer between 1 and 500")
    with sessions() as session:
        counter = session.get(UploadAdmissionHostFenceCounterRecord, worker_id)
        fences = (
            session.query(UploadAdmissionHostFenceRecord)
            .filter_by(worker_id=worker_id)
            .order_by(UploadAdmissionHostFenceRecord.fence_epoch.desc())
            .limit(limit)
            .all()
        )
        reservations = (
            session.query(UploadAdmissionRequestRecord)
            .filter(
                UploadAdmissionRequestRecord.worker_id == worker_id,
                UploadAdmissionRequestRecord.state.in_(_ACTIVE_STATES),
            )
            .order_by(
                UploadAdmissionRequestRecord.last_heartbeat_at.desc().nullslast(),
                UploadAdmissionRequestRecord.id.asc(),
            )
            .limit(limit)
            .all()
        )
        return {
            "worker_id": worker_id,
            "current_fence_epoch": max(
                0 if counter is None else counter.fence_epoch,
                max((record.fence_epoch for record in fences), default=0),
            ),
            "fenced_boot_epochs": [
                _fence_record_snapshot(record, created=False) for record in fences
            ],
            "active_reservations": [{
                "request_id": row.id,
                "boot_id": row.boot_id,
                "owner_fence_epoch": row.owner_fence_epoch,
                "last_heartbeat_at": (
                    row.last_heartbeat_at.isoformat()
                    if row.last_heartbeat_at is not None else None
                ),
                "lease_expires_at": (
                    row.lease_expires_at.isoformat()
                    if row.lease_expires_at is not None else None
                ),
                "state": row.state,
            } for row in reservations],
            "heartbeat_absence_is_not_death_evidence": True,
            "remote_reclaim_requires_exact_boot_fence": True,
        }


class UploadAdmissionError(RuntimeError):
    """Base error for durable upload admission."""


class UploadAdmissionBackpressure(UploadAdmissionError):
    """The bounded queue or admission deadline has been reached."""


class UploadAdmissionConflict(UploadAdmissionError):
    """A duplicate or stale upload request conflicts with an active lease."""


class UploadAdmissionIdentityError(UploadAdmissionError):
    """The worker cannot prove its process identity for a durable lease."""


class UploadAdmissionCoordinator:
    """Persist bounded fair queue requests and fenced upload reservations."""

    def __init__(
        self,
        sessions,
        acquire_slot,
        release_slot,
        worker_id,
        boot_id,
        max_concurrent_uploads,
        max_concurrent_uploads_per_tenant,
        max_queued_uploads,
        max_queued_uploads_per_tenant,
        lease_ttl_seconds=300,
        discovery_tenants=128,
        process_identity_reader=read_process_identity,
        reconcile_object=None,
        reaper_batch_size=25,
    ):
        if not worker_id or not isinstance(worker_id, str):
            raise ValueError("worker_id must be a non-empty stable host-unique identity")
        if not boot_id or not isinstance(boot_id, str) or boot_id == "unknown":
            raise ValueError("boot_id must be a known host boot identity")
        positive = {
            "max_concurrent_uploads": max_concurrent_uploads,
            "max_concurrent_uploads_per_tenant": max_concurrent_uploads_per_tenant,
            "max_queued_uploads": max_queued_uploads,
            "max_queued_uploads_per_tenant": max_queued_uploads_per_tenant,
            "lease_ttl_seconds": lease_ttl_seconds,
            "discovery_tenants": discovery_tenants,
            "reaper_batch_size": reaper_batch_size,
        }
        for name, value in positive.items():
            if not isinstance(value, int) or value <= 0:
                raise ValueError("{} must be a positive integer".format(name))
        if max_concurrent_uploads_per_tenant > max_concurrent_uploads:
            raise ValueError("per-tenant concurrency bound cannot exceed global concurrency bound")
        if max_queued_uploads_per_tenant > max_queued_uploads:
            raise ValueError("per-tenant queue bound cannot exceed global queue bound")
        if discovery_tenants > 512:
            raise ValueError("discovery_tenants cannot exceed 512")
        self._sessions = sessions
        self._acquire_slot = acquire_slot
        self._release_slot = release_slot
        self._worker_id = worker_id
        self._boot_id = boot_id
        self._max_concurrent_uploads = max_concurrent_uploads
        self._max_concurrent_uploads_per_tenant = max_concurrent_uploads_per_tenant
        self._max_queued_uploads = max_queued_uploads
        self._max_queued_uploads_per_tenant = max_queued_uploads_per_tenant
        self._lease_ttl_seconds = lease_ttl_seconds
        self._discovery_tenants = discovery_tenants
        self._process_identity_reader = process_identity_reader
        self._reconcile_object = reconcile_object
        self._reaper_batch_size = reaper_batch_size
        self._reaper_after = None
        self._reaper_scan_boundary = None
        self._reaper_lock = threading.Lock()
        self._pending_completion_obligations = {}
        self._pending_completion_lock = threading.Lock()
        self._pending_reconciliation_results = {}
        self._pending_reconciliation_failures = {}

    @staticmethod
    def _tenant_key(tenant_id):
        return "system" if tenant_id is None else "tenant:" + tenant_id

    @staticmethod
    def _idempotency_hash(ingestion_id, chunk_id, attempt_number):
        value = "upload:{}:{}:{}".format(ingestion_id, chunk_id, attempt_number)
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _scheduler_lock(session):
        _lock_upload_admission_scheduler(session)

    @staticmethod
    def _scheduler_lock_blocking(session):
        """Serialize terminal completion behind the scheduler without dropping it."""
        if session.get_bind().dialect.name != "postgresql":
            return
        session.execute(text("SET LOCAL lock_timeout = '2000ms'"))
        session.execute(
            text(
                "SELECT pg_advisory_xact_lock("
                "hashtextextended(:lock_key, 0))"
            ),
            {"lock_key": _SCHEDULER_LOCK_KEY},
        )

    def enqueue(
        self,
        ingestion_id,
        job_id,
        tenant_id,
        chunk_id,
        object_uri,
        wait_seconds,
    ):
        """Create/replay one bounded request and persist capacity rejections."""
        if wait_seconds <= 0:
            raise ValueError("wait_seconds must be positive")
        for name, value in (
            ("ingestion_id", ingestion_id),
            ("job_id", job_id),
            ("chunk_id", chunk_id),
            ("object_uri", object_uri),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("{} must be a non-empty string".format(name))
        if tenant_id is not None and (
            not isinstance(tenant_id, str) or not tenant_id.strip()
        ):
            raise ValueError("tenant_id must be null or a non-empty string")
        tenant_key = self._tenant_key(tenant_id)
        if len(tenant_key) > 264 or len(object_uri) > 2048:
            raise ValueError("upload admission identity exceeds its storage bound")
        now = utcnow()
        deadline = now + timedelta(seconds=wait_seconds)
        rejection_message = None
        request_id = None
        with self._sessions.begin() as session:
            self._scheduler_lock(session)
            session.query(UploadAdmissionRequestRecord).filter(
                UploadAdmissionRequestRecord.state == "QUEUED",
                or_(
                    UploadAdmissionRequestRecord.deadline_at.is_(None),
                    UploadAdmissionRequestRecord.deadline_at <= now,
                ),
            ).update(
                {
                    UploadAdmissionRequestRecord.state: "CANCELLED",
                    UploadAdmissionRequestRecord.last_error: "queue_deadline_expired",
                    UploadAdmissionRequestRecord.updated_at: now,
                },
                synchronize_session=False,
            )
            prior = (
                session.query(UploadAdmissionRequestRecord)
                .filter_by(ingestion_id=ingestion_id, chunk_id=chunk_id)
                .order_by(UploadAdmissionRequestRecord.attempt_number.desc())
                .with_for_update()
                .first()
            )
            if prior is not None:
                if prior.state == "QUEUED":
                    return prior.id
                if prior.state in _ACTIVE_STATES:
                    raise UploadAdmissionBackpressure(
                        "this chunk already has an active upload admission request"
                    )
            attempt_number = 0 if prior is None else prior.attempt_number + 1
            global_queued = (
                session.query(func.count(UploadAdmissionRequestRecord.id))
                .filter(UploadAdmissionRequestRecord.state == "QUEUED")
                .scalar()
                or 0
            )
            tenant_queued = (
                session.query(func.count(UploadAdmissionRequestRecord.id))
                .filter(
                    UploadAdmissionRequestRecord.state == "QUEUED",
                    UploadAdmissionRequestRecord.tenant_key == tenant_key,
                )
                .scalar()
                or 0
            )
            if global_queued >= self._max_queued_uploads:
                rejection_message = "global upload queue is full"
                rejection_reason = "global_queue_full"
            elif tenant_queued >= self._max_queued_uploads_per_tenant:
                rejection_message = "tenant upload queue is full"
                rejection_reason = "tenant_queue_full"

            if rejection_message is not None:
                rejected = UploadAdmissionRequestRecord(
                    id=os.urandom(16).hex(),
                    ingestion_id=ingestion_id,
                    job_id=job_id,
                    tenant_id=tenant_id,
                    tenant_key=tenant_key,
                    chunk_id=chunk_id,
                    attempt_number=attempt_number,
                    idempotency_key_sha256=self._idempotency_hash(
                        ingestion_id, chunk_id, attempt_number
                    ),
                    state="CANCELLED",
                    attempts=0,
                    available_at=now,
                    deadline_at=deadline,
                    generation=0,
                    last_error=rejection_reason,
                    object_uri=object_uri,
                    created_at=now,
                    updated_at=now,
                )
                session.add(rejected)
                session.flush()
            else:
                cursor = session.get(UploadAdmissionTenantCursorRecord, tenant_key)
                if cursor is None:
                    session.add(UploadAdmissionTenantCursorRecord(
                        tenant_key=tenant_key,
                        tenant_id=tenant_id,
                        last_admitted_at=None,
                        updated_at=now,
                    ))
                request = UploadAdmissionRequestRecord(
                    id=os.urandom(16).hex(),
                    ingestion_id=ingestion_id,
                    job_id=job_id,
                    tenant_id=tenant_id,
                    tenant_key=tenant_key,
                    chunk_id=chunk_id,
                    attempt_number=attempt_number,
                    idempotency_key_sha256=self._idempotency_hash(
                        ingestion_id, chunk_id, attempt_number
                    ),
                    state="QUEUED",
                    attempts=0,
                    available_at=now,
                    deadline_at=deadline,
                    generation=0,
                    object_uri=object_uri,
                    created_at=now,
                    updated_at=now,
                )
                session.add(request)
                session.flush()
                request_id = request.id

        # Commit the durable rejection before returning backpressure to caller.
        if rejection_message is not None:
            raise UploadAdmissionBackpressure(rejection_message)
        return request_id

    def _process_identity(self):
        try:
            identity = self._process_identity_reader(os.getpid())
        except Exception as exc:
            raise UploadAdmissionIdentityError(
                "worker process identity is unavailable"
            ) from exc
        if (
            identity is None
            or identity.get("pid") != os.getpid()
            or not identity.get("start_ticks")
            or not identity.get("pid_namespace_inode")
            or identity.get("pid_namespace_inode")
            != identity.get("current_pid_namespace_inode")
        ):
            raise UploadAdmissionIdentityError(
                "worker process identity cannot be safely fenced"
            )
        return identity

    def try_reserve(self, request_id):
        """Reserve only the current fair tenant head, persisting before I/O."""
        slot = None
        try:
            with self._sessions.begin() as session:
                self._scheduler_lock(session)
                now = utcnow()
                session.query(UploadAdmissionRequestRecord).filter(
                    UploadAdmissionRequestRecord.state == "QUEUED",
                    or_(
                        UploadAdmissionRequestRecord.deadline_at.is_(None),
                        UploadAdmissionRequestRecord.deadline_at <= now,
                    ),
                ).update(
                    {
                        UploadAdmissionRequestRecord.state: "CANCELLED",
                        UploadAdmissionRequestRecord.last_error: "queue_deadline_expired",
                        UploadAdmissionRequestRecord.updated_at: now,
                    },
                    synchronize_session=False,
                )
                request = (
                    session.query(UploadAdmissionRequestRecord)
                    .filter_by(id=request_id)
                    .one_or_none()
                )
                if request is None or request.state != "QUEUED":
                    return None
                if request.deadline_at is None or (request.deadline_at.replace(tzinfo=timezone.utc) if request.deadline_at.tzinfo is None else request.deadline_at.astimezone(timezone.utc)) <= now:
                    request.state = "CANCELLED"
                    request.last_error = "queue_deadline_expired"
                    request.updated_at = now
                    return None

                queued_for_cursor = (
                    session.query(UploadAdmissionRequestRecord.id)
                    .filter(
                        UploadAdmissionRequestRecord.tenant_key
                        == UploadAdmissionTenantCursorRecord.tenant_key,
                        UploadAdmissionRequestRecord.state == "QUEUED",
                        UploadAdmissionRequestRecord.available_at <= now,
                    )
                    .correlate(UploadAdmissionTenantCursorRecord)
                    .exists()
                )
                active_counts = (
                    session.query(
                        UploadAdmissionRequestRecord.tenant_key.label("tenant_key"),
                        func.count(UploadAdmissionRequestRecord.id).label("active_count"),
                    )
                    .filter(UploadAdmissionRequestRecord.state.in_(_ACTIVE_STATES))
                    .group_by(UploadAdmissionRequestRecord.tenant_key)
                    .subquery()
                )
                discovered = (
                    session.query(UploadAdmissionTenantCursorRecord)
                    .outerjoin(
                        active_counts,
                        active_counts.c.tenant_key
                        == UploadAdmissionTenantCursorRecord.tenant_key,
                    )
                    .filter(
                        queued_for_cursor,
                        func.coalesce(active_counts.c.active_count, 0)
                        < self._max_concurrent_uploads_per_tenant,
                    )
                    .order_by(
                        UploadAdmissionTenantCursorRecord.last_admitted_at.asc().nullsfirst(),
                        UploadAdmissionTenantCursorRecord.tenant_key.asc(),
                    )
                    .limit(self._discovery_tenants)
                    .all()
                )
                discovered_keys = [row.tenant_key for row in discovered]
                if request.tenant_key not in discovered_keys:
                    return None

                # Lock cursor rows in a deterministic key order, then derive
                # their current LRU rotation order while the scheduler lock is held.
                locked_cursors = (
                    session.query(UploadAdmissionTenantCursorRecord)
                    .filter(
                        UploadAdmissionTenantCursorRecord.tenant_key.in_(
                            discovered_keys
                        )
                    )
                    .order_by(UploadAdmissionTenantCursorRecord.tenant_key.asc())
                    .with_for_update()
                    .all()
                )
                cursor_order = [
                    row.tenant_key
                    for row in sorted(
                        locked_cursors,
                        key=lambda row: (
                            row.last_admitted_at is not None,
                            row.last_admitted_at or now,
                            row.tenant_key,
                        ),
                    )
                ]
                ranked_heads = (
                    session.query(
                        UploadAdmissionRequestRecord.id.label("request_id"),
                        func.row_number().over(
                            partition_by=UploadAdmissionRequestRecord.tenant_key,
                            order_by=(
                                case(
                                    (
                                        UploadAdmissionRequestRecord.deadline_at.is_(None),
                                        1,
                                    ),
                                    else_=0,
                                ),
                                UploadAdmissionRequestRecord.deadline_at.asc(),
                                UploadAdmissionRequestRecord.created_at.asc(),
                                UploadAdmissionRequestRecord.id.asc(),
                            ),
                        ).label("queue_rank"),
                    )
                    .filter(
                        UploadAdmissionRequestRecord.state == "QUEUED",
                        UploadAdmissionRequestRecord.available_at <= now,
                        UploadAdmissionRequestRecord.tenant_key.in_(cursor_order),
                    )
                    .subquery()
                )
                heads = (
                    session.query(UploadAdmissionRequestRecord)
                    .join(
                        ranked_heads,
                        ranked_heads.c.request_id
                        == UploadAdmissionRequestRecord.id,
                    )
                    .filter(ranked_heads.c.queue_rank == 1)
                    .order_by(
                        UploadAdmissionRequestRecord.tenant_key.asc(),
                        UploadAdmissionRequestRecord.created_at.asc(),
                        UploadAdmissionRequestRecord.id.asc(),
                    )
                    .with_for_update(of=UploadAdmissionRequestRecord)
                    .all()
                )
                ordered = fair_upload_admission_order(heads, cursor_order)

                active_global = (
                    session.query(func.count(UploadAdmissionRequestRecord.id))
                    .filter(
                        UploadAdmissionRequestRecord.state.in_(_ACTIVE_STATES)
                    )
                    .scalar()
                    or 0
                )
                if active_global >= self._max_concurrent_uploads:
                    return None
                active_by_tenant = dict(
                    session.query(
                        UploadAdmissionRequestRecord.tenant_key,
                        func.count(UploadAdmissionRequestRecord.id),
                    )
                    .filter(
                        UploadAdmissionRequestRecord.state.in_(_ACTIVE_STATES)
                    )
                    .group_by(UploadAdmissionRequestRecord.tenant_key)
                    .all()
                )
                first_eligible = next(
                    (
                        candidate for candidate in ordered
                        if active_by_tenant.get(candidate.tenant_key, 0)
                        < self._max_concurrent_uploads_per_tenant
                    ),
                    None,
                )
                if first_eligible is None or first_eligible.id != request.id:
                    return None

                if _current_boot_is_fenced(
                    session, self._worker_id, self._boot_id
                ):
                    raise UploadAdmissionConflict(
                        "this worker boot epoch has been fenced"
                    )
                owner_fence_epoch = _current_fence_epoch(
                    session, self._worker_id
                )
                slot = self._acquire_slot(request.tenant_id, wait=False)
                if slot is None:
                    return None
                identity = self._process_identity()
                lease_token = secrets.token_urlsafe(32)
                lease_hash = hashlib.sha256(
                    lease_token.encode("utf-8")
                ).hexdigest()
                request.state = "RESERVED"
                request.worker_id = self._worker_id
                request.boot_id = self._boot_id
                request.owner_fence_epoch = owner_fence_epoch
                request.last_heartbeat_at = now
                request.process_pid = identity["pid"]
                request.process_start_ticks = identity["start_ticks"]
                request.pid_namespace_inode = identity["pid_namespace_inode"]
                request.lease_token_sha256 = lease_hash
                request.lease_expires_at = now + timedelta(
                    seconds=self._lease_ttl_seconds
                )
                request.generation += 1
                request.attempts += 1
                request.reserved_at = now
                request.upload_started_at = now
                request.updated_at = now
                cursor = next(
                    row for row in locked_cursors
                    if row.tenant_key == request.tenant_key
                )
                cursor.last_admitted_at = now
                cursor.updated_at = now
                session.flush()
                return {
                    "request_id": request.id,
                    "tenant_key": request.tenant_key,
                    "tenant_id": request.tenant_id,
                    "generation": request.generation,
                    "owner_fence_epoch": request.owner_fence_epoch,
                    "lease_token": lease_token,
                    "lease_token_sha256": lease_hash,
                    "object_uri": request.object_uri,
                    "ingestion_id": request.ingestion_id,
                    "chunk_id": request.chunk_id,
                    "slot": slot,
                }
        except Exception:
            if slot is not None:
                try:
                    self._release_slot(slot)
                except Exception:
                    pass
            raise

    def renew(self, reservation):
        """Renew a lease only while its exact token and generation remain current."""
        now = utcnow()
        with self._sessions.begin() as session:
            self._scheduler_lock(session)
            row = (
                session.query(UploadAdmissionRequestRecord)
                .filter_by(id=reservation["request_id"])
                .with_for_update()
                .one_or_none()
            )
            if (
                row is None
                or row.state != "RESERVED"
                or row.generation != reservation["generation"]
                or row.lease_token_sha256
                != reservation["lease_token_sha256"]
            ):
                raise UploadAdmissionConflict("upload admission lease was fenced")
            if (
                row.worker_id != self._worker_id
                or row.boot_id != self._boot_id
                or _current_boot_is_fenced(
                    session, self._worker_id, self._boot_id
                )
                or _reservation_owner_is_fenced(session, row)
            ):
                raise UploadAdmissionConflict(
                    "upload admission owner boot epoch has been fenced or transferred"
                )
            row.lease_expires_at = now + timedelta(
                seconds=self._lease_ttl_seconds
            )
            row.last_heartbeat_at = now
            row.updated_at = now
            return row.lease_expires_at

    def complete(self, reservation, outcome="RELEASED", error_code=None):
        """Finish a reservation after the caller has reconciled object/ledger state."""
        if outcome not in ("RELEASED", "EXPIRED", "RECONCILE_REQUIRED"):
            raise ValueError("unsupported upload admission outcome")
        now = utcnow()
        with self._sessions.begin() as session:
            self._scheduler_lock_blocking(session)
            row = (
                session.query(UploadAdmissionRequestRecord)
                .filter_by(id=reservation["request_id"])
                .with_for_update()
                .one_or_none()
            )
            if (
                row is None
                or row.state not in _ACTIVE_STATES
                or row.generation != reservation["generation"]
                or row.lease_token_sha256
                != reservation["lease_token_sha256"]
            ):
                raise UploadAdmissionConflict("upload admission lease was fenced")
            if (
                row.worker_id != self._worker_id
                or row.boot_id != self._boot_id
                or _current_boot_is_fenced(
                    session, self._worker_id, self._boot_id
                )
                or _reservation_owner_is_fenced(session, row)
            ):
                raise UploadAdmissionConflict(
                    "upload admission owner boot epoch has been fenced or transferred"
                )
            row.state = outcome
            row.upload_finished_at = now
            row.last_heartbeat_at = now
            row.last_error = error_code
            row.updated_at = now
            if outcome == "RECONCILE_REQUIRED":
                row.lease_expires_at = now
            if outcome in ("RELEASED", "EXPIRED"):
                row.released_at = now
                row.worker_id = None
                row.boot_id = None
                row.process_pid = None
                row.process_start_ticks = None
                row.pid_namespace_inode = None
                row.lease_token_sha256 = None
                row.lease_expires_at = None
            return row.state

    def complete_with_retry(
        self,
        reservation,
        outcome="RELEASED",
        error_code=None,
        max_attempts=3,
        initial_backoff_seconds=0.05,
    ):
        """Persist completion with bounded retries and retain a local obligation."""
        if not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        for attempt in range(max_attempts):
            try:
                self.complete(
                    reservation,
                    outcome=outcome,
                    error_code=error_code,
                )
                with self._pending_completion_lock:
                    self._pending_completion_obligations.pop(
                        reservation["request_id"], None
                    )
                return True
            except Exception:
                if attempt + 1 < max_attempts:
                    time.sleep(initial_backoff_seconds * (2 ** attempt))

        try:
            state = self.get_state(reservation["request_id"])
        except Exception:
            state = "UNKNOWN"
        if state not in ("RESERVED", "UNKNOWN"):
            return True

        with self._pending_completion_lock:
            self._pending_completion_obligations[reservation["request_id"]] = {
                "reservation": dict(reservation),
                "outcome": outcome,
                "error_code": error_code,
                "attempts": max_attempts,
                "next_attempt_at": 0.0,
            }
        return False

    def retry_pending_completions(self):
        """Retry known-finished reservations without reclaiming live uploads."""
        now = time.monotonic()
        completed = 0
        with self._pending_completion_lock:
            pending = [
                (request_id, dict(obligation))
                for request_id, obligation
                in self._pending_completion_obligations.items()
            ]
        for request_id, obligation in pending:
            if now < obligation["next_attempt_at"]:
                continue
            try:
                state = self.get_state(request_id)
                if state != "RESERVED":
                    with self._pending_completion_lock:
                        self._pending_completion_obligations.pop(request_id, None)
                    completed += 1
                    continue
                self.complete(
                    obligation["reservation"],
                    outcome=obligation["outcome"],
                    error_code=obligation["error_code"],
                )
                with self._pending_completion_lock:
                    self._pending_completion_obligations.pop(request_id, None)
                completed += 1
            except Exception:
                with self._pending_completion_lock:
                    current = self._pending_completion_obligations.get(request_id)
                    if current is not None:
                        current["attempts"] += 1
                        delay = min(
                            0.05 * (2 ** min(current["attempts"] - 1, 7)),
                            5.0,
                        )
                        current["next_attempt_at"] = now + delay
        return completed

    def cancel(self, request_id, error_code="queue_cancelled"):
        now = utcnow()
        with self._sessions.begin() as session:
            self._scheduler_lock(session)
            row = (
                session.query(UploadAdmissionRequestRecord)
                .filter_by(id=request_id)
                .with_for_update()
                .one_or_none()
            )
            if row is None:
                return False
            if row.state != "QUEUED":
                return False
            row.state = "CANCELLED"
            row.last_error = error_code
            row.updated_at = now
            return True


    def get_state(self, request_id):
        with self._sessions() as session:
            row = session.get(UploadAdmissionRequestRecord, request_id)
            return None if row is None else row.state

    def wait_for_reservation(self, request_id, timeout_seconds):
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        while True:
            try:
                reservation = self.try_reserve(request_id)
            except UploadAdmissionBackpressure:
                reservation = None
            if reservation is not None:
                return reservation
            state = self.get_state(request_id)
            if state != "QUEUED":
                return None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.cancel(request_id, "admission_wait_deadline_expired")
                return None
            time.sleep(min(0.05, remaining))

    def _owner_process_is_terminal(self, row):
        if row.upload_finished_at is not None and not (
            row.state == "RECONCILE_REQUIRED"
            and row.last_error == "reconciliation_claimed"
        ):
            return True
        if row.boot_id != self._boot_id:
            return True
        try:
            current_namespace_inode = os.stat("/proc/self/ns/pid").st_ino
        except OSError:
            return False
        if current_namespace_inode != row.pid_namespace_inode:
            return False
        try:
            identity = self._process_identity_reader(row.process_pid)
        except Exception:
            return False
        if identity is None:
            return True
        if (
            identity.get("pid_namespace_inode") != row.pid_namespace_inode
            or identity.get("current_pid_namespace_inode") != row.pid_namespace_inode
        ):
            return False
        if identity.get("start_ticks") != row.process_start_ticks:
            return True
        return identity.get("state") in ("Z", "X", "x")

    def _set_reconcile_error(self, snapshot, error_code):
        now = utcnow()
        with self._sessions.begin() as session:
            self._scheduler_lock(session)
            row = (
                session.query(UploadAdmissionRequestRecord)
                .filter_by(id=snapshot["request_id"])
                .with_for_update()
                .one_or_none()
            )
            if (
                row is None
                or row.state != "RECONCILE_REQUIRED"
                or row.generation != snapshot["generation"]
            ):
                return False
            if (
                row.worker_id != self._worker_id
                or row.boot_id != self._boot_id
                or _current_boot_is_fenced(
                    session, self._worker_id, self._boot_id
                )
                or _reservation_owner_is_fenced(session, row)
            ):
                return False
            row.last_error = error_code
            row.lease_expires_at = now + timedelta(
                seconds=self._lease_ttl_seconds
            )
            row.updated_at = now
            return True

    def _persist_reconciliation_result(self, snapshot, outcome):
        now = utcnow()
        with self._sessions.begin() as session:
            self._scheduler_lock(session)
            row = (
                session.query(UploadAdmissionRequestRecord)
                .filter_by(id=snapshot["request_id"])
                .with_for_update()
                .one_or_none()
            )
            if (
                row is None
                or row.state != "RECONCILE_REQUIRED"
                or row.generation != snapshot["generation"]
            ):
                return False
            if (
                row.worker_id != self._worker_id
                or row.boot_id != self._boot_id
                or _current_boot_is_fenced(
                    session, self._worker_id, self._boot_id
                )
                or _reservation_owner_is_fenced(session, row)
            ):
                return False
            if row.reconciliation_result not in (None, outcome):
                raise RuntimeError("reconciliation result changed for a claimed generation")
            if row.reconciliation_result is None:
                row.reconciliation_result = outcome
                row.reconciliation_result_at = now
                row.updated_at = now
            return True

    def _finalize_reconciliation(self, snapshot, outcome):
        now = utcnow()
        with self._sessions.begin() as session:
            self._scheduler_lock(session)
            row = (
                session.query(UploadAdmissionRequestRecord)
                .filter_by(id=snapshot["request_id"])
                .with_for_update()
                .one_or_none()
            )
            if (
                row is None
                or row.state != "RECONCILE_REQUIRED"
                or row.generation != snapshot["generation"]
            ):
                return False
            if (
                row.worker_id != self._worker_id
                or row.boot_id != self._boot_id
                or _current_boot_is_fenced(
                    session, self._worker_id, self._boot_id
                )
                or _reservation_owner_is_fenced(session, row)
            ):
                return False
            if row.reconciliation_result != outcome:
                raise RuntimeError("cannot finalize an unpersisted reconciliation result")
            row.state = "RELEASED" if outcome == "COMMITTED" else "EXPIRED"
            row.upload_finished_at = row.upload_finished_at or now
            row.released_at = now
            row.last_error = None
            row.worker_id = None
            row.boot_id = None
            row.process_pid = None
            row.process_start_ticks = None
            row.pid_namespace_inode = None
            row.lease_token_sha256 = None
            row.lease_expires_at = None
            row.updated_at = now
            return True

    def _retry_pending_reconciliation_work(self):
        recovered = 0
        with self._sessions.begin() as session:
            self._scheduler_lock(session)
            durable_results = (
                session.query(UploadAdmissionRequestRecord)
                .filter(
                    UploadAdmissionRequestRecord.state == "RECONCILE_REQUIRED",
                    UploadAdmissionRequestRecord.reconciliation_result.isnot(None),
                )
                .order_by(
                    UploadAdmissionRequestRecord.reconciliation_result_at.asc(),
                    UploadAdmissionRequestRecord.id.asc(),
                )
                .limit(self._reaper_batch_size)
                .all()
            )
            durable_snapshots = [
                {
                    "request_id": row.id,
                    "generation": row.generation,
                    "outcome": row.reconciliation_result,
                }
                for row in durable_results
            ]

        for snapshot in durable_snapshots:
            if self._finalize_reconciliation(snapshot, snapshot["outcome"]):
                recovered += 1
                self._pending_reconciliation_results.pop(
                    snapshot["request_id"], None
                )
            else:
                self._pending_reconciliation_results.pop(
                    snapshot["request_id"], None
                )

        for request_id, pending in list(
            self._pending_reconciliation_results.items()
        ):
            snapshot, outcome = pending
            try:
                persisted = self._persist_reconciliation_result(snapshot, outcome)
                if not persisted:
                    self._pending_reconciliation_results.pop(request_id, None)
                    continue
                if self._finalize_reconciliation(snapshot, outcome):
                    recovered += 1
                    self._pending_reconciliation_results.pop(request_id, None)
                else:
                    self._pending_reconciliation_results.pop(request_id, None)
            except Exception:
                return recovered, False

        for request_id, pending in list(
            self._pending_reconciliation_failures.items()
        ):
            snapshot, error_code = pending
            try:
                self._set_reconcile_error(snapshot, error_code)
                self._pending_reconciliation_failures.pop(request_id, None)
            except Exception:
                return recovered, False

        return recovered, True

    def reap_terminal(self):
        """Retry durable completion work and reconcile with a fenced, single-row scan.

        PID/boot identity is host-local. A remote reservation is eligible only
        after an operator has fenced its exact worker/boot epoch. Missing heartbeats
        and expired leases alone are never proof that a remote owner is dead.
        """
        if not self._reaper_lock.acquire(blocking=False):
            return 0
        try:
            self.retry_pending_completions()
            try:
                recovered, pending_complete = self._retry_pending_reconciliation_work()
            except (UploadAdmissionBackpressure, SQLAlchemyError):
                return 0
            if not pending_complete:
                return recovered
            if self._reconcile_object is None:
                return recovered

            examined = 0
            while examined < self._reaper_batch_size:
                now = utcnow()
                snapshot = None
                candidate_key = None
                cycle_finished = False
                try:
                    with self._sessions.begin() as session:
                        self._scheduler_lock(session)
                        if _current_boot_is_fenced(
                            session, self._worker_id, self._boot_id
                        ):
                            return recovered
                        if self._reaper_scan_boundary is None:
                            boundary_row = (
                                session.query(
                                    UploadAdmissionRequestRecord.lease_expires_at,
                                    UploadAdmissionRequestRecord.id,
                                )
                                .filter(
                                    UploadAdmissionRequestRecord.state.in_(_ACTIVE_STATES),
                                    or_(
                                        and_(
                                            UploadAdmissionRequestRecord.worker_id == self._worker_id,
                                            UploadAdmissionRequestRecord.boot_id == self._boot_id,
                                            UploadAdmissionRequestRecord.lease_expires_at <= now,
                                        ),
                                        and_(
                                            _fenced_owner_exists(session),
                                            or_(
                                                UploadAdmissionRequestRecord.worker_id != self._worker_id,
                                                UploadAdmissionRequestRecord.boot_id != self._boot_id,
                                            ),
                                        ),
                                    ),
                                )
                                .order_by(
                                    UploadAdmissionRequestRecord.lease_expires_at.desc(),
                                    UploadAdmissionRequestRecord.id.desc(),
                                )
                                .first()
                            )
                            if boundary_row is None:
                                self._reaper_after = None
                                return recovered
                            self._reaper_scan_boundary = (
                                boundary_row.lease_expires_at,
                                boundary_row.id,
                            )
                            self._reaper_after = None

                        boundary_expires, boundary_id = self._reaper_scan_boundary
                        query = session.query(UploadAdmissionRequestRecord).filter(
                            UploadAdmissionRequestRecord.state.in_(_ACTIVE_STATES),
                            or_(
                                and_(
                                    UploadAdmissionRequestRecord.worker_id == self._worker_id,
                                    UploadAdmissionRequestRecord.boot_id == self._boot_id,
                                    UploadAdmissionRequestRecord.lease_expires_at <= now,
                                ),
                                and_(
                                    _fenced_owner_exists(session),
                                    or_(
                                        UploadAdmissionRequestRecord.worker_id != self._worker_id,
                                        UploadAdmissionRequestRecord.boot_id != self._boot_id,
                                    ),
                                ),
                            ),
                            or_(
                                UploadAdmissionRequestRecord.lease_expires_at < boundary_expires,
                                and_(
                                    UploadAdmissionRequestRecord.lease_expires_at == boundary_expires,
                                    UploadAdmissionRequestRecord.id <= boundary_id,
                                ),
                            ),
                        )
                        if self._reaper_after is not None:
                            after_expires, after_id = self._reaper_after
                            query = query.filter(
                                or_(
                                    UploadAdmissionRequestRecord.lease_expires_at > after_expires,
                                    and_(
                                        UploadAdmissionRequestRecord.lease_expires_at == after_expires,
                                        UploadAdmissionRequestRecord.id > after_id,
                                    ),
                                )
                            )
                        row = (
                            query.order_by(
                                UploadAdmissionRequestRecord.lease_expires_at.asc(),
                                UploadAdmissionRequestRecord.id.asc(),
                            )
                            .limit(1)
                            .with_for_update(skip_locked=True)
                            .one_or_none()
                        )
                        if row is None:
                            self._reaper_after = None
                            self._reaper_scan_boundary = None
                            return recovered

                        candidate_key = (row.lease_expires_at, row.id)
                        self._reaper_after = candidate_key
                        examined += 1
                        owner_fenced = _reservation_owner_is_fenced(session, row)
                        owner_terminal = owner_fenced or (
                            row.worker_id == self._worker_id
                            and row.boot_id == self._boot_id
                            and self._owner_process_is_terminal(row)
                        )
                        if owner_terminal:
                            try:
                                reaper_identity = self._process_identity()
                            except Exception:
                                reaper_identity = None
                            if reaper_identity is not None:
                                row.state = "RECONCILE_REQUIRED"
                                row.generation += 1
                                row.worker_id = self._worker_id
                                row.boot_id = self._boot_id
                                row.owner_fence_epoch = _current_fence_epoch(
                                    session, self._worker_id
                                )
                                row.last_heartbeat_at = now
                                row.process_pid = reaper_identity["pid"]
                                row.process_start_ticks = reaper_identity["start_ticks"]
                                row.pid_namespace_inode = reaper_identity["pid_namespace_inode"]
                                row.upload_finished_at = row.upload_finished_at or now
                                row.lease_expires_at = now + timedelta(
                                    seconds=self._lease_ttl_seconds
                                )
                                row.last_error = "reconciliation_claimed"
                                row.reconciliation_result = None
                                row.reconciliation_result_at = None
                                row.updated_at = now
                                snapshot = {
                                    "request_id": row.id,
                                    "generation": row.generation,
                                    "ingestion_id": row.ingestion_id,
                                    "chunk_id": row.chunk_id,
                                    "object_uri": row.object_uri,
                                    "tenant_key": row.tenant_key,
                                }

                        if candidate_key >= self._reaper_scan_boundary:
                            self._reaper_after = None
                            self._reaper_scan_boundary = None
                            cycle_finished = True
                except (UploadAdmissionBackpressure, SQLAlchemyError):
                    return recovered

                if snapshot is not None:
                    try:
                        outcome = self._reconcile_object(snapshot)
                    except Exception:
                        error_code = "reconciliation_failed"
                        try:
                            self._set_reconcile_error(snapshot, error_code)
                        except Exception:
                            self._pending_reconciliation_failures[
                                snapshot["request_id"]
                            ] = (snapshot, error_code)
                            return recovered
                    else:
                        if outcome not in ("COMMITTED", "CLEANED"):
                            error_code = "reconciliation_incomplete"
                            try:
                                self._set_reconcile_error(snapshot, error_code)
                            except Exception:
                                self._pending_reconciliation_failures[
                                    snapshot["request_id"]
                                ] = (snapshot, error_code)
                                return recovered
                        else:
                            try:
                                persisted = self._persist_reconciliation_result(
                                    snapshot, outcome
                                )
                                if persisted and self._finalize_reconciliation(
                                    snapshot, outcome
                                ):
                                    recovered += 1
                            except Exception:
                                self._pending_reconciliation_results[
                                    snapshot["request_id"]
                                ] = (snapshot, outcome)
                                return recovered

                if cycle_finished:
                    break
            return recovered
        finally:
            self._reaper_lock.release()

    def release_connection(self, reservation):
        slot = reservation.get("slot")
        if slot is not None:
            self._release_slot(slot)
            reservation["slot"] = None
