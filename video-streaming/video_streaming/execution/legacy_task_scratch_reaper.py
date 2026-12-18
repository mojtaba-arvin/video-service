"""Host-local, process-identity-fenced cleanup for legacy Celery task scratch.

This reaper shares the filesystem identity checks with the Ingestion reaper but
only claims LEGACY_TASK-owned scratch whose durable execution is terminal.
"""
import argparse
import json
import logging
import os
import time

from video_streaming import settings
from video_streaming.execution.ingestion_scratch_reaper import (
    IngestionScratchReaper,
)
from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    read_boot_id,
    read_process_identity,
)
from video_streaming.workflows.domain import InvalidStateTransition
from video_streaming.workflows.service import get_workflow_repository


_LOG = logging.getLogger(__name__)


class LegacyTaskScratchReaper(IngestionScratchReaper):
    """Claim and safely remove only terminal LegacyTask scratch on this host."""

    def run_once(self):
        expired_result_records = 0
        cleanup_results = getattr(
            self.repository, "delete_expired_legacy_task_consumer_results", None
        )
        if cleanup_results is not None:
            try:
                expired_result_records = cleanup_results(limit=self.batch_size)
            except Exception:
                _LOG.exception("prepared legacy consumer result cleanup failed")
        claim_result = self.repository.claim_legacy_task_scratch_cleanup(
            root_path=self.root_path,
            root_device=self.root_device,
            root_inode=self.root_inode,
            worker_id=self.worker_id,
            boot_id=self.boot_id,
            pid_namespace_inode=self.pid_namespace_inode,
            limit=self.batch_size,
            claim_ttl_seconds=self.claim_ttl_seconds,
        )
        claims = claim_result["claims"]
        result = {
            "claimed": len(claims),
            "cleaned": 0,
            "missing": 0,
            "quarantined": claim_result["quarantined"],
            "retry": 0,
            "deferred": 0,
            "claim_lost": 0,
            "result_records_expired": expired_result_records,
        }
        for claim in claims:
            process_status, process_reason = self._owner_process_status(claim)
            if process_status == "LIVE":
                try:
                    released = self.repository.release_legacy_task_scratch_cleanup_claim(
                        record_id=claim["record_id"],
                        execution_id=claim["execution_id"],
                        claim_token=claim["claim_token"],
                        retry_delay_seconds=self.retry_delay_seconds,
                    )
                except InvalidStateTransition:
                    result["claim_lost"] += 1
                    continue
                except Exception:
                    _LOG.exception(
                        "could not defer live-owner LegacyTask scratch claim %s",
                        claim["record_id"],
                    )
                    result["claim_lost"] += 1
                    continue
                if released:
                    result["deferred"] += 1
                else:
                    result["claim_lost"] += 1
                continue

            if process_status == "QUARANTINED":
                outcome, reason = "QUARANTINED", process_reason
            else:
                outcome, reason = self._remove_claim(claim)
            try:
                final_state = self.repository.complete_legacy_task_scratch_cleanup(
                    record_id=claim["record_id"],
                    execution_id=claim["execution_id"],
                    claim_token=claim["claim_token"],
                    outcome=outcome,
                    reason=reason,
                    retry_delay_seconds=self.retry_delay_seconds,
                    max_attempts=self.max_attempts,
                )
            except InvalidStateTransition:
                result["claim_lost"] += 1
                continue
            except Exception:
                _LOG.exception(
                    "LegacyTask scratch cleanup completion failed for record %s",
                    claim["record_id"],
                )
                result["claim_lost"] += 1
                continue

            if final_state == "CLEANED":
                result["cleaned"] += 1
            elif final_state == "MISSING":
                result["missing"] += 1
            elif final_state == "QUARANTINED":
                result["quarantined"] += 1
            elif final_state in ("CLEANUP_PENDING", "ALLOCATING"):
                result["retry"] += 1
            else:
                result["claim_lost"] += 1
        return result


def _build_reaper():
    if not settings.WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED:
        raise RuntimeError("WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED is false")
    if not settings.WORKFLOW_LEGACY_TASK_SCRATCH_ROOT:
        raise RuntimeError("WORKFLOW_LEGACY_TASK_SCRATCH_ROOT is required")
    worker_id = (
        settings.WORKFLOW_HOST_WORKER_ID
        or settings.ATTEMPT_CGROUP_V2_WORKER_ID
    )
    if not worker_id:
        raise RuntimeError("WORKFLOW_HOST_WORKER_ID is required")
    boot_id = read_boot_id()
    if boot_id == "unknown":
        raise RuntimeError("the host boot identity is unavailable")
    try:
        process_identity = read_process_identity(os.getpid())
    except (OSError, ScratchPathIdentityError) as exc:
        raise RuntimeError("the reaper PID namespace identity is unavailable") from exc
    if (
        process_identity is None
        or process_identity["pid"] != os.getpid()
        or process_identity["pid_namespace_inode"]
        != process_identity["current_pid_namespace_inode"]
    ):
        raise RuntimeError("the reaper PID namespace identity is unverified")
    return LegacyTaskScratchReaper(
        repository=get_workflow_repository(required=True),
        root_path=settings.WORKFLOW_LEGACY_TASK_SCRATCH_ROOT,
        worker_id=worker_id,
        boot_id=boot_id,
        pid_namespace_inode=process_identity["pid_namespace_inode"],
        batch_size=settings.WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_BATCH_SIZE,
        claim_ttl_seconds=settings.WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_CLAIM_TTL_SECONDS,
        max_attempts=settings.WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_MAX_ATTEMPTS,
        retry_delay_seconds=settings.WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_RETRY_DELAY_SECONDS,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Safely reap terminal LegacyTask scratch on the current worker host"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="perform one bounded pass and exit",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=settings.WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_INTERVAL_SECONDS,
    )
    args = parser.parse_args(argv)
    if not 5 <= args.interval_seconds <= 3600:
        parser.error("--interval-seconds must be between 5 and 3600")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    reaper = _build_reaper()
    if args.once:
        print(json.dumps(reaper.run_once(), sort_keys=True))
        return 0

    while True:
        result = reaper.run_once()
        _LOG.info(
            "host-local LegacyTask scratch pass: %s",
            json.dumps(result, sort_keys=True),
        )
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
