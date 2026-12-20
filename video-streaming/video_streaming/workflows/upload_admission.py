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
from datetime import timedelta

from sqlalchemy import and_, case, func, or_, text

from video_streaming.scratch_paths import read_process_identity
from .incremental_ingestion import (
    UploadAdmissionRequestRecord,
    UploadAdmissionTenantCursorRecord,
)
from .repository import utcnow
from .scheduling import fair_upload_admission_order


_SCHEDULER_LOCK_KEY = "video-service:workflow-upload-admission:scheduler"
_ACTIVE_STATES = ("RESERVED", "RECONCILE_REQUIRED")
_TERMINAL_STATES = ("RELEASED", "CANCELLED", "EXPIRED")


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
        if max_concurrent_uploads_per_tenant > max_concurrent_uploads:
            raise ValueError(
                "per-tenant concurrency bound cannot exceed global concurrency bound"
            )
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
        self._pending_completion_obligations = {}
        self._pending_completion_lock = threading.Lock()

    @staticmethod
    def _tenant_key(tenant_id):
        return "system" if tenant_id is None else "tenant:" + tenant_id

    @staticmethod
    def _idempotency_hash(ingestion_id, chunk_id, attempt_number):
        value = "upload:{}:{}:{}".format(ingestion_id, chunk_id, attempt_number)
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _scheduler_lock(session):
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

    def enqueue(
        self,
        ingestion_id,
        job_id,
        tenant_id,
        chunk_id,
        object_uri,
        wait_seconds,
    ):
        """Create or replay one bounded queue request for a chunk attempt."""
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
            attempt_number = (
                0 if prior is None else prior.attempt_number + 1
            )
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
                raise UploadAdmissionBackpressure("global upload queue is full")
            if tenant_queued >= self._max_queued_uploads_per_tenant:
                raise UploadAdmissionBackpressure("tenant upload queue is full")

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
            return request.id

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
                if request.deadline_at is None or request.deadline_at <= now:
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
            row.lease_expires_at = now + timedelta(
                seconds=self._lease_ttl_seconds
            )
            row.updated_at = now
            return row.lease_expires_at

    def complete(self, reservation, outcome="RELEASED", error_code=None):
        """Finish a reservation after the caller has reconciled object/ledger state."""
        if outcome not in ("RELEASED", "EXPIRED", "RECONCILE_REQUIRED"):
            raise ValueError("unsupported upload admission outcome")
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
                or row.state not in _ACTIVE_STATES
                or row.generation != reservation["generation"]
                or row.lease_token_sha256
                != reservation["lease_token_sha256"]
            ):
                raise UploadAdmissionConflict("upload admission lease was fenced")
            row.state = outcome
            row.upload_finished_at = now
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
            time.sleep(min(0.01, remaining))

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
                row is not None
                and row.state == "RECONCILE_REQUIRED"
                and row.generation == snapshot["generation"]
            ):
                row.last_error = error_code
                row.lease_expires_at = now + timedelta(
                    seconds=self._lease_ttl_seconds
                )
                row.updated_at = now

    def reap_terminal(self):
        """Retry known-finished completions and reconcile under a fenced claim.

        PID/boot identity is host-local. Rows owned by another host remain active;
        an expired lease alone is never permission to reuse a capacity slot.
        """
        self.retry_pending_completions()
        if self._reconcile_object is None:
            return 0
        now = utcnow()
        snapshots = []
        with self._sessions.begin() as session:
            self._scheduler_lock(session)
            query = session.query(UploadAdmissionRequestRecord).filter(
                UploadAdmissionRequestRecord.state.in_(_ACTIVE_STATES),
                UploadAdmissionRequestRecord.worker_id == self._worker_id,
                UploadAdmissionRequestRecord.lease_expires_at <= now,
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
            rows = (
                query.order_by(
                    UploadAdmissionRequestRecord.lease_expires_at.asc(),
                    UploadAdmissionRequestRecord.id.asc(),
                )
                .limit(self._reaper_batch_size)
                .with_for_update(skip_locked=True)
                .all()
            )
            if not rows and self._reaper_after is not None:
                self._reaper_after = None
                return 0
            if rows:
                self._reaper_after = (
                    rows[-1].lease_expires_at,
                    rows[-1].id,
                )
            reaper_identity = None
            for row in rows:
                if not self._owner_process_is_terminal(row):
                    continue
                if reaper_identity is None:
                    reaper_identity = self._process_identity()
                row.state = "RECONCILE_REQUIRED"
                row.generation += 1
                row.worker_id = self._worker_id
                row.boot_id = self._boot_id
                row.process_pid = reaper_identity["pid"]
                row.process_start_ticks = reaper_identity["start_ticks"]
                row.pid_namespace_inode = reaper_identity["pid_namespace_inode"]
                row.lease_expires_at = now + timedelta(
                    seconds=self._lease_ttl_seconds
                )
                row.last_error = "reconciliation_claimed"
                row.updated_at = now
                snapshots.append({
                    "request_id": row.id,
                    "generation": row.generation,
                    "ingestion_id": row.ingestion_id,
                    "chunk_id": row.chunk_id,
                    "object_uri": row.object_uri,
                    "tenant_key": row.tenant_key,
                })

        recovered = 0
        for snapshot in snapshots:
            try:
                outcome = self._reconcile_object(snapshot)
            except Exception:
                self._set_reconcile_error(snapshot, "reconciliation_failed")
                continue
            if outcome not in ("COMMITTED", "CLEANED"):
                self._set_reconcile_error(snapshot, "reconciliation_incomplete")
                continue
            now = utcnow()
            terminal_state = "RELEASED" if outcome == "COMMITTED" else "EXPIRED"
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
                    continue
                row.state = terminal_state
                row.upload_finished_at = now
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
                recovered += 1
        return recovered

    def release_connection(self, reservation):
        slot = reservation.get("slot")
        if slot is not None:
            self._release_slot(slot)
            reservation["slot"] = None
