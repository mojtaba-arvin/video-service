"""Recovery supervisor for orphaned Attempt cgroups.

This routine runs from the independent periodic recovery task, not inside the
Attempt worker. It only acts on expired RUNNING leases, kills any remaining
descendants in the Attempt cgroup, and signs a SUPERVISOR_RESTART receipt after
the kernel reports the cgroup empty. Missing keys or evidence leave capacity
quarantined.
"""
import base64
import json
import os
import time
from datetime import timezone

from sqlalchemy import select

from video_streaming.execution.termination_receipts import (
    sign_termination_receipt,
)
from video_streaming.workflows.repository import (
    AttemptRecord,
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
        public_keys_json, limit=100, cleanup_timeout_seconds=10.0):
    """Sign receipts for expired Attempts whose cgroups can be proven empty.

    The repository re-locks and revalidates the exact Attempt lease when the
    receipt is persisted. The recovery scan never infers success from a missing
    directory, an unreadable cgroup, or a timed-out kill.
    """
    if (
            not isinstance(limit, int) or isinstance(limit, bool)
            or not 1 <= limit <= 1000):
        raise ValueError("limit must be between 1 and 1000")
    if (
            not isinstance(cleanup_timeout_seconds, (int, float))
            or isinstance(cleanup_timeout_seconds, bool)
            or cleanup_timeout_seconds <= 0
            or cleanup_timeout_seconds > 120):
        raise ValueError("cleanup_timeout_seconds must be between 0 and 120")
    if not (
            isinstance(key_id, str) and key_id.strip()
            and isinstance(private_key_b64, str) and private_key_b64
            and isinstance(public_keys_json, str) and public_keys_json):
        return {"status": "disabled", "scanned": 0, "receipts": 0, "failed": 0}

    root = os.path.realpath(delegated_root)
    if not os.path.isdir(root):
        return {"status": "unavailable", "scanned": 0, "receipts": 0, "failed": 0}
    try:
        private_key = base64.b64decode(private_key_b64, validate=True)
        key_values = json.loads(public_keys_json)
        if not isinstance(key_values, dict) or not key_values:
            raise ValueError("trusted public-key ring must be a non-empty object")
        trusted_keys = {
            key: base64.b64decode(value, validate=True)
            for key, value in key_values.items()
        }
    except (TypeError, ValueError, json.JSONDecodeError):
        return {"status": "invalid_key_configuration", "scanned": 0, "receipts": 0, "failed": 1}
    if len(private_key) != 32 or key_id not in trusted_keys:
        return {"status": "invalid_key_configuration", "scanned": 0, "receipts": 0, "failed": 1}

    now = utcnow()
    with repository._session() as session:
        candidates = session.execute(
            select(
                AttemptRecord, StageRecord, WorkflowRecord,
                CapacityReservationRecord,
            )
            .join(StageRecord, StageRecord.id == AttemptRecord.stage_id)
            .join(WorkflowRecord, WorkflowRecord.id == StageRecord.workflow_id)
            .join(
                CapacityReservationRecord,
                CapacityReservationRecord.attempt_id == AttemptRecord.id,
            )
            .where(
                AttemptRecord.state.in_((
                    "RUNNING", "RETRYABLE", "SUCCEEDED", "FAILED", "CANCELLED",
                )),
                CapacityReservationRecord.state.in_(("RESERVED", "RECONCILE_REQUIRED")),
                CapacityReservationRecord.lease_expires_at <= now,
            )
            .order_by(
                CapacityReservationRecord.lease_expires_at,
                AttemptRecord.id,
            )
            .limit(limit)
        ).all()

    receipts = 0
    failed = 0
    for attempt, stage, workflow, reservation in candidates:
        scope_path = os.path.realpath(
            os.path.join(root, "attempt-" + attempt.id)
        )
        if not scope_path.startswith(root + os.sep):
            continue
        try:
            kill_sent = False
            # A worker may already have removed its cgroup after persisting a
            # receipt. Re-apply that durable receipt before requiring the
            # filesystem evidence to remain present.
            existing = repository.reconcile_recorded_supervisor_termination_receipt(
                attempt.id
            )
            if existing is not None:
                if existing.get("reservation_state") in (
                        "EXPIRED", "RELEASED", None):
                    if os.path.isdir(scope_path):
                        events_path = os.path.join(scope_path, "cgroup.events")
                        if _read_cgroup_events(events_path).get("populated") == 0:
                            os.rmdir(scope_path)
                    receipts += 1
                continue
            if not os.path.isdir(scope_path):
                continue
            events_path = os.path.join(scope_path, "cgroup.events")
            kill_path = os.path.join(scope_path, "cgroup.kill")
            # Empty the exact Attempt scope before creating a new receipt.
            if _read_cgroup_events(events_path).get("populated") != 0:
                if not os.path.isfile(kill_path):
                    failed += 1
                    continue
                with open(kill_path, "w", encoding="ascii") as stream:
                    stream.write("1")
                kill_sent = True
                if not _wait_for_empty(scope_path, cleanup_timeout_seconds):
                    failed += 1
                    continue
            if _read_cgroup_events(events_path).get("populated") != 0:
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
                "lease_identity_sha256": reservation.lease_token_hash,
                "worker_id": reservation.lease_owner,
                "scope_id": os.path.basename(scope_path),
                "scope_device": int(stat.st_dev),
                "scope_inode": int(stat.st_ino),
                "boot_id": boot_id,
                "monotonic_ns": time.monotonic_ns(),
                "observed_at": utcnow().astimezone(timezone.utc).isoformat(),
                "outcome": "CGROUP_KILL" if kill_sent else "SUPERVISOR_RESTART",
                # Exit codes are unavailable after the worker process is lost;
                # the signed outcome and empty kernel scope are the evidence.
                "process_exit_codes": [],
            }
            envelope = sign_termination_receipt(payload, key_id, private_key)
            result = repository.record_supervisor_termination_receipt(
                envelope, trusted_keys
            )
            if result.get("reservation_state") == "EXPIRED" or result.get("reservation_state") is None:
                if _read_cgroup_events(events_path).get("populated") == 0:
                    os.rmdir(scope_path)
            receipts += 1
        except Exception:
            # Never release capacity based on a partial or unpersisted receipt.
            failed += 1
    return {
        "status": "reconciled",
        "scanned": len(candidates),
        "receipts": receipts,
        "failed": failed,
    }
