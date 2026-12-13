"""Per-host recovery supervisor for orphaned Attempt cgroups.

Run this process on the same host and with the same delegated cgroup root as
the worker that created the Attempt scope. The required worker_id filter
prevents one host from treating another host's local cgroup as missing.
Missing keys or evidence leave capacity quarantined.
"""
import base64
import json
import math
import os
import stat as stat_module
import time
from datetime import timedelta, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from sqlalchemy import and_, func, or_, select

from video_streaming.execution.termination_receipts import (
    sign_termination_receipt,
)
from video_streaming.workflows.operation_contracts import OPERATION_CONTRACTS
from video_streaming.workflows.repository import (
    AttemptRecord,
    AttemptTerminationReceiptRecord,
    AttemptScopeOwnershipRecord,
    CapacityReservationRecord,
    StageRecord,
    WorkflowRecord,
    utcnow,
)


def _read_cgroup_events(path):
    values = {}
    with open(path, "r", encoding="ascii") as stream:
        for line in stream:
            key, value = line.split(None, 1)
            values[key] = int(value.strip())
    return values


def _read_boot_id():
    with open("/proc/sys/kernel/random/boot_id", "r", encoding="ascii") as stream:
        return stream.read().strip()


def _scope_boot_matches(scope):
    try:
        return _read_boot_id() == scope.boot_id
    except OSError:
        return False


def _timestamp(value):
    if value is None:
        return 0
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _wait_for_empty(scope_path, timeout_seconds):
    events_path = os.path.join(scope_path, "cgroup.events")
    deadline = time.monotonic() + timeout_seconds
    while True:
        if _read_cgroup_events(events_path).get("populated") == 0:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))


def reconcile_orphaned_attempt_cgroups(
        repository, delegated_root, key_id, private_key_b64,
        public_keys_json, worker_id, limit=100, cleanup_timeout_seconds=10.0):
    """Reconcile stored receipts first, then sign evidence for orphaned cgroups.

    Stored receipts are already authenticated and can be re-applied without
    the current signing-key configuration or a surviving cgroup directory.
    New receipts require a valid matching private/public key pair and an
    inspectable delegated cgroup. Missing evidence never frees capacity.
    """
    if (
            not isinstance(limit, int) or isinstance(limit, bool)
            or not 1 <= limit <= 1000):
        raise ValueError("limit must be between 1 and 1000")
    if (
            not isinstance(cleanup_timeout_seconds, (int, float))
            or isinstance(cleanup_timeout_seconds, bool)
            or cleanup_timeout_seconds <= 0
            or cleanup_timeout_seconds > 300
            or (
                isinstance(cleanup_timeout_seconds, float)
                and not math.isfinite(cleanup_timeout_seconds)
            )):
        raise ValueError("cleanup_timeout_seconds must be between 0 and 300")

    if not isinstance(worker_id, str):
        raise ValueError("worker_id must identify this cgroup host")
    worker_id = worker_id.strip()
    if (
            not worker_id
            or len(worker_id) > 255
            or not worker_id[0].isascii()
            or not worker_id[0].isalnum()
            or any(
                not ((char.isascii() and char.isalnum()) or char in "._:-")
                for char in worker_id
            )):
        raise ValueError("worker_id must be a stable, safe cgroup host identity")
    now = utcnow()
    stored_receipt_exists = select(
        AttemptTerminationReceiptRecord.id
    ).where(
        AttemptTerminationReceiptRecord.attempt_id == AttemptRecord.id
    ).exists()
    evidence_operations = tuple(
        operation for operation, contract in OPERATION_CONTRACTS.items()
        if contract.cancellation == "process_group_termination"
    )
    reservation_candidates = and_(
        CapacityReservationRecord.attempt_id.is_not(None),
        CapacityReservationRecord.lease_owner == worker_id,
        CapacityReservationRecord.termination_evidence_required.is_(True),
        CapacityReservationRecord.state.in_(("RESERVED", "RECONCILE_REQUIRED")),
        CapacityReservationRecord.lease_expires_at <= now,
        or_(
            CapacityReservationRecord.supervisor_scan_attempted_at.is_(None),
            CapacityReservationRecord.supervisor_scan_attempted_at
            <= now - timedelta(seconds=60),
        ),
        or_(
            CapacityReservationRecord.decision_json[
                "supervisor_scope_missing"
            ].as_boolean().is_not(True),
            stored_receipt_exists,
        ),
    )
    reservation_cleanup_candidates = and_(
        CapacityReservationRecord.attempt_id.is_not(None),
        CapacityReservationRecord.lease_owner == worker_id,
        CapacityReservationRecord.state == "EXPIRED",
        CapacityReservationRecord.decision_json[
            "supervisor_scope_cleanup_pending"
        ].as_boolean().is_(True),
        or_(
            CapacityReservationRecord.supervisor_scan_attempted_at.is_(None),
            CapacityReservationRecord.supervisor_scan_attempted_at
            <= now - timedelta(seconds=60),
        ),
        stored_receipt_exists,
    )
    unreserved_candidates = and_(
        CapacityReservationRecord.attempt_id.is_(None),
        AttemptRecord.lease_owner == worker_id,
        AttemptRecord.lease_expires_at <= now,
        or_(
            AttemptRecord.supervisor_scan_attempted_at.is_(None),
            AttemptRecord.supervisor_scan_attempted_at
            <= now - timedelta(seconds=60),
        ),
        StageRecord.operation.in_(evidence_operations),
    )
    with repository._session() as session:
        candidates = session.execute(
            select(
                AttemptRecord, StageRecord, WorkflowRecord,
                CapacityReservationRecord,
            )
            .join(StageRecord, StageRecord.id == AttemptRecord.stage_id)
            .join(WorkflowRecord, WorkflowRecord.id == StageRecord.workflow_id)
            .outerjoin(
                CapacityReservationRecord,
                CapacityReservationRecord.attempt_id == AttemptRecord.id,
            )
            .where(
                AttemptRecord.state.in_((
                    "RUNNING", "RETRYABLE", "SUCCEEDED", "FAILED", "CANCELLED",
                )),
                or_(
                    AttemptRecord.state != "RUNNING",
                    AttemptRecord.lease_expires_at <= now,
                ),
                or_(reservation_candidates, reservation_cleanup_candidates, unreserved_candidates),
                ~select(AttemptScopeOwnershipRecord.id).where(
                    AttemptScopeOwnershipRecord.attempt_id == AttemptRecord.id
                ).exists(),
            )
            .order_by(
                func.coalesce(
                    CapacityReservationRecord.supervisor_scan_attempted_at,
                    AttemptRecord.supervisor_scan_attempted_at,
                ).asc().nulls_first(),
                AttemptRecord.started_at.asc().nulls_first(),
                AttemptRecord.id,
            )
            .limit(limit)
        ).all()
        durable_scope_candidates = session.execute(
            select(
                AttemptRecord, StageRecord, WorkflowRecord,
                CapacityReservationRecord, AttemptScopeOwnershipRecord,
            )
            .join(StageRecord, StageRecord.id == AttemptRecord.stage_id)
            .join(WorkflowRecord, WorkflowRecord.id == StageRecord.workflow_id)
            .outerjoin(
                CapacityReservationRecord,
                CapacityReservationRecord.attempt_id == AttemptRecord.id,
            )
            .join(
                AttemptScopeOwnershipRecord,
                AttemptScopeOwnershipRecord.attempt_id == AttemptRecord.id,
            )
            .where(
                AttemptScopeOwnershipRecord.worker_id == worker_id,
                AttemptScopeOwnershipRecord.state.in_((
                    "REGISTERED", "TERMINATION_PENDING",
                    "RECEIPT_PERSISTED", "CLEANUP_PENDING",
                )),
                or_(
                    AttemptScopeOwnershipRecord.scan_retry_after.is_(None),
                    AttemptScopeOwnershipRecord.scan_retry_after <= now,
                ),
                AttemptRecord.state.in_((
                    "RUNNING", "RETRYABLE", "SUCCEEDED", "FAILED", "CANCELLED",
                )),
                or_(
                    AttemptRecord.state != "RUNNING",
                    AttemptRecord.lease_expires_at.is_(None),
                    AttemptRecord.lease_expires_at <= now,
                ),
            )
            .order_by(
                func.coalesce(
                    AttemptScopeOwnershipRecord.scan_retry_after,
                    AttemptScopeOwnershipRecord.registered_at,
                ).asc(),
                AttemptScopeOwnershipRecord.registered_at.asc(),
                AttemptRecord.id,
            )
            .limit(limit)
        ).all()
    scope_by_attempt_id = {
        row[0].id: row[4]
        for row in durable_scope_candidates
        if len(row) > 4
    }
    candidate_map = {row[0].id: row[:4] for row in candidates}
    for row in durable_scope_candidates:
        candidate_map[row[0].id] = row[:4]
    def _candidate_scan_key(row):
        attempt, _stage, _workflow, reservation = row
        scope = scope_by_attempt_id.get(attempt.id)
        reservation_scan = (
            getattr(reservation, "supervisor_scan_attempted_at", None)
            if reservation is not None else None
        )
        if scope is not None:
            scan_time = scope.scan_retry_after or scope.registered_at
        else:
            scan_time = (
                reservation_scan
                or getattr(attempt, "supervisor_scan_attempted_at", None)
            )
        created_at = (
            scope.registered_at
            if scope is not None
            else getattr(attempt, "started_at", None)
        )
        return (
            _timestamp(scan_time),
            _timestamp(created_at),
            attempt.id,
        )

    candidates = sorted(
        candidate_map.values(), key=_candidate_scan_key
    )[:limit]

    receipts = 0
    failed = 0
    new_candidates = []
    root = os.path.realpath(delegated_root) if delegated_root else None

    def mark_scan_failed(attempt_id, reason):
        try:
            repository.mark_supervisor_scan_failed(attempt_id, reason)
        except Exception:
            pass

    def mark_cleanup_complete(attempt_id, reservation):
        nonlocal failed
        if reservation is None and attempt_id not in scope_by_attempt_id:
            return True
        callback = getattr(repository, "mark_supervisor_scope_cleanup_complete", None)
        if callback is None:
            mark_scan_failed(attempt_id, "scope_cleanup_completion_writer_unavailable")
            failed += 1
            return False
        try:
            completed = callback(attempt_id, now=now)
            if completed is False:
                mark_scan_failed(attempt_id, "scope_cleanup_completion_persist_failed")
                failed += 1
                return False
            return True
        except Exception:
            mark_scan_failed(attempt_id, "scope_cleanup_completion_persist_failed")
            failed += 1
            return False

    # Stored receipts do not need a live cgroup path or the current key ring:
    # signature verification happened before their append-only DB commit.
    for attempt, stage, workflow, reservation in candidates:
        scope = scope_by_attempt_id.get(attempt.id)
        try:
            existing = repository.reconcile_recorded_supervisor_termination_receipt(
                attempt.id
            )
            if existing is None:
                new_candidates.append((attempt, stage, workflow, reservation))
                continue
            if existing.get("reservation_state") in (
                    "EXPIRED", "RELEASED", None):
                receipts += 1
                if root and os.path.isdir(root):
                    scope_path = os.path.realpath(os.path.join(
                        root, scope.scope_id if scope is not None
                        else "attempt-" + attempt.id
                    ))
                    if not scope_path.startswith(root + os.sep):
                        mark_scan_failed(attempt.id, "scope_cleanup_path_outside_root")
                        failed += 1
                        continue
                    try:
                        scope_stat = os.stat(scope_path)
                    except FileNotFoundError:
                        mark_cleanup_complete(attempt.id, reservation)
                    except OSError:
                        mark_scan_failed(attempt.id, "scope_cleanup_lookup_failed")
                        failed += 1
                    else:
                        if not stat_module.S_ISDIR(scope_stat.st_mode):
                            mark_scan_failed(attempt.id, "scope_cleanup_path_not_directory")
                            failed += 1
                        elif scope is not None and (
                            int(scope_stat.st_dev) != scope.scope_device
                            or int(scope_stat.st_ino) != scope.scope_inode
                        ):
                            mark_scan_failed(attempt.id, "scope_cleanup_identity_mismatch")
                            failed += 1
                        elif scope is not None and (
                            not _scope_boot_matches(scope)
                        ):
                            mark_scan_failed(attempt.id, "scope_cleanup_boot_identity_mismatch")
                            failed += 1
                        else:
                            try:
                                populated = _read_cgroup_events(
                                    os.path.join(scope_path, "cgroup.events")
                                ).get("populated")
                            except OSError:
                                populated = None
                            if populated == 0:
                                try:
                                    os.rmdir(scope_path)
                                except OSError:
                                    mark_scan_failed(attempt.id, "scope_cleanup_pending")
                                    failed += 1
                                else:
                                    mark_cleanup_complete(attempt.id, reservation)
                            else:
                                mark_scan_failed(attempt.id, "scope_cleanup_not_empty")
                                failed += 1
                else:
                    mark_scan_failed(
                        attempt.id, "delegated_cgroup_root_unavailable"
                    )
                    failed += 1
            else:
                mark_scan_failed(attempt.id, "stored_receipt_not_reconciled")
                failed += 1
            # A stored receipt for a still-live lease is retained, but it does
            # not authorize release. The next expiry sweep re-applies it.
        except Exception:
            mark_scan_failed(attempt.id, "stored_receipt_reconciliation_failed")
            failed += 1

    if not new_candidates:
        return {
            "status": "reconciled",
            "scanned": len(candidates),
            "receipts": receipts,
            "failed": failed,
        }

    if not (
            isinstance(key_id, str) and key_id.strip()
            and isinstance(private_key_b64, str) and private_key_b64
            and isinstance(public_keys_json, str) and public_keys_json):
        for attempt, _stage, _workflow, _reservation in new_candidates:
            mark_scan_failed(attempt.id, "signing_configuration_missing")
        return {
            "status": "disabled",
            "scanned": len(candidates),
            "receipts": receipts,
            "failed": failed,
        }

    try:
        private_key = base64.b64decode(private_key_b64, validate=True)
        key_values = json.loads(public_keys_json)
        if not isinstance(key_values, dict) or not key_values:
            raise ValueError("trusted public-key ring must be a non-empty object")
        trusted_keys = {
            key: base64.b64decode(value, validate=True)
            for key, value in key_values.items()
        }
        if len(private_key) != 32 or key_id not in trusted_keys:
            raise ValueError("receipt signing key is not configured")
        if len(trusted_keys[key_id]) != 32:
            raise ValueError("trusted receipt public key must be 32 bytes")
        derived_public_key = Ed25519PrivateKey.from_private_bytes(
            private_key
        ).public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        if derived_public_key != trusted_keys[key_id]:
            raise ValueError("receipt signing seed does not match trusted public key")
    except (TypeError, ValueError, json.JSONDecodeError):
        for attempt, _stage, _workflow, _reservation in new_candidates:
            mark_scan_failed(attempt.id, "invalid_signing_configuration")
        return {
            "status": "invalid_key_configuration",
            "scanned": len(candidates),
            "receipts": receipts,
            "failed": failed + 1,
        }

    if not root or not os.path.isdir(root):
        for attempt, _stage, _workflow, _reservation in new_candidates:
            mark_scan_failed(attempt.id, "delegated_cgroup_root_unavailable")
        return {
            "status": "unavailable",
            "scanned": len(candidates),
            "receipts": receipts,
            "failed": failed,
        }

    for attempt, stage, workflow, reservation in new_candidates:
        scope = scope_by_attempt_id.get(attempt.id)
        scope_path = os.path.realpath(
            os.path.join(
                root, scope.scope_id if scope is not None
                else "attempt-" + attempt.id
            )
        )
        if not scope_path.startswith(root + os.sep):
            mark_scan_failed(attempt.id, "scope_path_outside_delegated_root")
            failed += 1
            continue
        try:
            scope_stat = os.stat(scope_path)
        except FileNotFoundError:
            # A missing scope is permanent only while the exact delegated root
            # is still mounted and unchanged. Root disappearance/replacement is
            # a transient host condition, not evidence that this Attempt cgroup
            # was removed.
            if not os.path.isdir(root) or os.path.realpath(delegated_root) != root:
                mark_scan_failed(attempt.id, "delegated_cgroup_root_unavailable")
                failed += 1
            elif reservation is None and scope is None:
                # Legacy unreserved Attempts have no durable scope owner.
                mark_scan_failed(attempt.id, "unreserved_scope_missing")
                failed += 1
            else:
                try:
                    repository.mark_supervisor_scope_missing(attempt.id, now=now)
                except Exception:
                    mark_scan_failed(attempt.id, "missing_scope_marker_failed")
                    failed += 1
            continue
        except OSError:
            # Permission and transient filesystem errors are not evidence that
            # the scope is absent. Keep the reservation eligible for a later scan.
            mark_scan_failed(attempt.id, "scope_lookup_failed")
            failed += 1
            continue
        if not stat_module.S_ISDIR(scope_stat.st_mode):
            mark_scan_failed(attempt.id, "scope_path_not_directory")
            failed += 1
            continue
        if scope is not None:
            try:
                with open(
                        "/proc/sys/kernel/random/boot_id",
                        "r", encoding="ascii") as stream:
                    current_boot_id = stream.read().strip()
            except OSError:
                mark_scan_failed(attempt.id, "scope_boot_identity_unavailable")
                failed += 1
                continue
            if (
                int(scope_stat.st_dev) != scope.scope_device
                or int(scope_stat.st_ino) != scope.scope_inode
                or current_boot_id != scope.boot_id
            ):
                mark_scan_failed(attempt.id, "scope_identity_mismatch")
                failed += 1
                continue
        try:
            def seal_scope():
                if scope is not None:
                    current_stat = os.stat(scope_path)
                    if (
                        int(current_stat.st_dev) != scope.scope_device
                        or int(current_stat.st_ino) != scope.scope_inode
                    ):
                        raise RuntimeError("registered Attempt cgroup inode changed")
                    with open(
                            "/proc/sys/kernel/random/boot_id",
                            "r", encoding="ascii") as boot_stream:
                        if boot_stream.read().strip() != scope.boot_id:
                            raise RuntimeError("registered Attempt cgroup boot identity changed")
                pids_max_path = os.path.join(scope_path, "pids.max")
                with open(pids_max_path, "w", encoding="ascii") as stream:
                    stream.write("0")
                with open(pids_max_path, "r", encoding="ascii") as stream:
                    if stream.read().strip() != "0":
                        raise RuntimeError("Attempt cgroup did not accept pids.max=0")

            fenced_lease_hash = repository.fence_supervisor_scope_for_termination(
                attempt.id,
                worker_id,
                (
                    scope.lease_identity_sha256 if scope is not None
                    else attempt.lease_token_hash or (
                        reservation.lease_token_hash if reservation is not None else None
                    )
                ),
                seal_scope,
            )
            if fenced_lease_hash is None:
                # The candidate became stale (for example, its lease renewed)
                # before the row lock was acquired; do not quarantine it.
                continue
            if fenced_lease_hash is False:
                mark_scan_failed(attempt.id, "attempt_lease_identity_mismatch")
                failed += 1
                continue
            kill_sent = False
            events_path = os.path.join(scope_path, "cgroup.events")
            kill_path = os.path.join(scope_path, "cgroup.kill")
            # pids.max=0 is committed under the expired Attempt row lock before
            # cgroup.kill, so no worker can admit a late child after the receipt.
            if _read_cgroup_events(events_path).get("populated") != 0:
                if not os.path.isfile(kill_path):
                    mark_scan_failed(attempt.id, "cgroup_kill_unavailable")
                    failed += 1
                    continue
                with open(kill_path, "w", encoding="ascii") as stream:
                    stream.write("1")
                kill_sent = True
                if not _wait_for_empty(scope_path, cleanup_timeout_seconds):
                    mark_scan_failed(attempt.id, "cgroup_kill_timeout")
                    failed += 1
                    continue
            if _read_cgroup_events(events_path).get("populated") != 0:
                mark_scan_failed(attempt.id, "scope_still_populated")
                failed += 1
                continue
            stat = os.stat(scope_path)
            with open("/proc/sys/kernel/random/boot_id", "r", encoding="ascii") as stream:
                boot_id = stream.read().strip()
            payload = {
                "schema_version": 1,
                "attempt_id": attempt.id,
                "job_id": workflow.job_id,
                "workflow_id": workflow.id,
                "stage_id": stage.id,
                "lease_identity_sha256": fenced_lease_hash,
                "worker_id": worker_id,
                "scope_id": scope.scope_id if scope is not None else os.path.basename(scope_path),
                "scope_device": scope.scope_device if scope is not None else int(stat.st_dev),
                "scope_inode": scope.scope_inode if scope is not None else int(stat.st_ino),
                "boot_id": scope.boot_id if scope is not None else boot_id,
                "monotonic_ns": time.monotonic_ns(),
                "observed_at": utcnow().astimezone(timezone.utc).isoformat(),
                "outcome": "CGROUP_KILL" if kill_sent else "SUPERVISOR_RESTART",
                "process_exit_codes": [],
            }
            envelope = sign_termination_receipt(payload, key_id, private_key)
            result = repository.record_supervisor_termination_receipt(
                envelope, trusted_keys
            )
            receipts += 1
            if (
                    result.get("reservation_state") == "EXPIRED"
                    or result.get("reservation_state") is None):
                if _read_cgroup_events(events_path).get("populated") == 0:
                    try:
                        os.rmdir(scope_path)
                    except OSError:
                        mark_scan_failed(attempt.id, "scope_cleanup_pending")
                        failed += 1
                    else:
                        mark_cleanup_complete(attempt.id, reservation)
                else:
                    mark_scan_failed(attempt.id, "scope_cleanup_not_empty")
                    failed += 1
        except Exception:
            # Never release capacity based on a partial or unpersisted receipt.
            mark_scan_failed(attempt.id, "scope_scan_exception")
            failed += 1
    return {
        "status": "reconciled",
        "scanned": len(candidates),
        "receipts": receipts,
        "failed": failed,
    }
