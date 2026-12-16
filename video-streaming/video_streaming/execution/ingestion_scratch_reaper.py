"""Host-local, process-identity-fenced cleanup for Ingestion scratch.

This reaper is independent of cgroup-v2 Attempt supervision. It only removes
Ingestion-owned scratch after the Ingestion is terminal, its finalization lease
is released or expired, and the exact recorded owner process is proven gone.
"""
import argparse
import errno
import json
import logging
import os
import re
import time

from video_streaming import settings
from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    ensure_safe_scratch_root,
    open_safe_scratch_root,
    read_boot_id,
    read_process_identity,
    remove_private_scratch_directory,
)
from video_streaming.workflows.domain import InvalidStateTransition
from video_streaming.workflows.service import get_workflow_repository


_LOG = logging.getLogger(__name__)
_TRANSIENT_ERRNOS = {
    errno.EBUSY,
    errno.EAGAIN,
    errno.EINTR,
    getattr(errno, "ETXTBSY", errno.EBUSY),
}
_TERMINAL_PROCESS_STATES = {"Z", "X", "x"}


class IngestionScratchReaper:
    """Claim and safely remove only terminal Ingestion scratch on this host."""

    def __init__(
        self,
        repository,
        root_path,
        worker_id,
        boot_id,
        pid_namespace_inode,
        batch_size=25,
        claim_ttl_seconds=600,
        max_attempts=3,
        retry_delay_seconds=30,
    ):
        if repository is None:
            raise ValueError("workflow repository is required")
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("stable host worker identity is required")
        if not isinstance(boot_id, str) or not boot_id or boot_id == "unknown":
            raise ValueError("known Linux boot identity is required")
        if (
            isinstance(pid_namespace_inode, bool)
            or not isinstance(pid_namespace_inode, int)
            or pid_namespace_inode <= 0
        ):
            raise ValueError("verified current PID namespace identity is required")
        if not 1 <= int(batch_size) <= 100:
            raise ValueError("batch_size must be between 1 and 100")
        if not 10 <= int(claim_ttl_seconds) <= 600:
            raise ValueError("claim_ttl_seconds must be between 10 and 600")
        if not 1 <= int(max_attempts) <= 10:
            raise ValueError("max_attempts must be between 1 and 10")
        if not 1 <= int(retry_delay_seconds) <= 3600:
            raise ValueError("retry_delay_seconds must be between 1 and 3600")

        root_path = ensure_safe_scratch_root(
            root_path,
            create=False,
            reject_percent=False,
        )
        root, root_fd, root_info = open_safe_scratch_root(root_path)
        os.close(root_fd)
        self.repository = repository
        self.root_path = root
        self.root_device = root_info.st_dev
        self.root_inode = root_info.st_ino
        self.worker_id = worker_id.strip()
        self.boot_id = boot_id
        self.pid_namespace_inode = pid_namespace_inode
        self.batch_size = int(batch_size)
        self.claim_ttl_seconds = int(claim_ttl_seconds)
        self.max_attempts = int(max_attempts)
        self.retry_delay_seconds = int(retry_delay_seconds)

    def _root_is_still_the_same(self):
        try:
            _, root_fd, info = open_safe_scratch_root(
                self.root_path,
                expected_device=self.root_device,
                expected_inode=self.root_inode,
            )
        except (OSError, ScratchPathIdentityError):
            return False
        else:
            os.close(root_fd)
            return (
                info.st_dev == self.root_device
                and info.st_ino == self.root_inode
            )

    def _inspect_allocating(self, claim):
        """An ALLOCATING row has no committed child inode and is never deleted."""
        try:
            _, root_fd, _ = open_safe_scratch_root(
                self.root_path,
                expected_device=self.root_device,
                expected_inode=self.root_inode,
            )
        except (OSError, ScratchPathIdentityError):
            return "QUARANTINED", "root_identity_unavailable"
        try:
            try:
                os.stat(
                    claim["child_name"],
                    dir_fd=root_fd,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                return "MISSING", "allocating_child_not_created"
            except OSError as exc:
                code = "io_{}".format(exc.errno or type(exc).__name__)
                if exc.errno in _TRANSIENT_ERRNOS:
                    return "RETRY", code
                return "QUARANTINED", code
            return "QUARANTINED", "allocating_child_identity_unrecorded"
        finally:
            os.close(root_fd)

    def _owner_process_status(self, claim):
        """Return TERMINAL, LIVE, or QUARANTINED for the exact recorded PID."""
        if (
            claim["root_path"] != self.root_path
            or claim["root_device"] != self.root_device
            or claim["root_inode"] != self.root_inode
        ):
            return "QUARANTINED", "root_identity_mismatch"
        child_name = claim.get("child_name")
        if (
            not isinstance(child_name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,255}", child_name)
        ):
            return "QUARANTINED", "child_name_invalid"
        if claim.get("state") not in ("ALLOCATING", "ACTIVE", "CLEANUP_PENDING"):
            return "QUARANTINED", "scratch_state_invalid"
        if claim["state"] == "ALLOCATING":
            if claim["child_device"] is not None or claim["child_inode"] is not None:
                return "QUARANTINED", "allocating_child_identity_invalid"
        elif (
            claim["child_device"] is None
            or claim["child_inode"] is None
            or claim["child_device"] <= 0
            or claim["child_inode"] <= 0
        ):
            return "QUARANTINED", "child_identity_missing"
        if (
            claim["worker_id"] != self.worker_id
            or claim["boot_id"] != self.boot_id
        ):
            return "QUARANTINED", "worker_or_boot_identity_mismatch"
        if claim["pid_namespace_inode"] != self.pid_namespace_inode:
            return "QUARANTINED", "pid_namespace_identity_mismatch"
        pid = claim["process_pid"]
        start_ticks = claim["process_start_ticks"]
        if (
            isinstance(pid, bool)
            or not isinstance(pid, int)
            or pid <= 0
            or isinstance(start_ticks, bool)
            or not isinstance(start_ticks, int)
            or start_ticks <= 0
        ):
            return "QUARANTINED", "process_identity_missing"

        try:
            identity = read_process_identity(pid)
        except (OSError, ScratchPathIdentityError) as exc:
            code = getattr(exc, "code", "process_identity_unavailable")
            return "QUARANTINED", code
        except Exception:
            return "QUARANTINED", "process_identity_unavailable"

        if identity is None:
            return "TERMINAL", None
        if (
            identity.get("pid") != pid
            or identity.get("pid_namespace_inode") != self.pid_namespace_inode
            or identity.get("current_pid_namespace_inode") != self.pid_namespace_inode
        ):
            return "QUARANTINED", "process_namespace_identity_mismatch"
        if identity.get("start_ticks") != start_ticks:
            # The original PID has exited and the numeric PID was reused.
            return "TERMINAL", None
        if identity.get("state") in _TERMINAL_PROCESS_STATES:
            return "TERMINAL", None
        return "LIVE", None

    def _remove_claim(self, claim):
        if claim["state"] == "ALLOCATING":
            return self._inspect_allocating(claim)

        if (
            claim["child_device"] is None
            or claim["child_inode"] is None
        ):
            return "QUARANTINED", "child_identity_missing"
        try:
            remove_private_scratch_directory(
                self.root_path,
                claim["child_name"],
                self.root_device,
                self.root_inode,
                claim["child_device"],
                claim["child_inode"],
            )
        except FileNotFoundError:
            if self._root_is_still_the_same():
                return "MISSING", "scratch_child_missing"
            return "QUARANTINED", "root_identity_unavailable"
        except ScratchPathIdentityError as exc:
            return "QUARANTINED", exc.code
        except OSError as exc:
            code = "io_{}".format(exc.errno or type(exc).__name__)
            if exc.errno in _TRANSIENT_ERRNOS:
                return "RETRY", code
            return "QUARANTINED", code
        except Exception as exc:
            return "QUARANTINED", "cleanup_{}".format(type(exc).__name__)
        return "CLEANED", None

    def run_once(self):
        claim_result = self.repository.claim_ingestion_scratch_cleanup(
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
        }
        for claim in claims:
            process_status, process_reason = self._owner_process_status(claim)
            if process_status == "LIVE":
                try:
                    released = self.repository.release_ingestion_scratch_cleanup_claim(
                        record_id=claim["record_id"],
                        ingestion_id=claim["ingestion_id"],
                        claim_token=claim["claim_token"],
                        retry_delay_seconds=self.retry_delay_seconds,
                    )
                except InvalidStateTransition:
                    result["claim_lost"] += 1
                    continue
                except Exception:
                    _LOG.exception(
                        "could not defer live-owner scratch claim %s",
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
                final_state = self.repository.complete_ingestion_scratch_cleanup(
                    record_id=claim["record_id"],
                    ingestion_id=claim["ingestion_id"],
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
                    "scratch cleanup completion failed for record %s",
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
    if not settings.WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED:
        raise RuntimeError("WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED is false")
    if not settings.WORKFLOW_INGESTION_SCRATCH_ROOT:
        raise RuntimeError("WORKFLOW_INGESTION_SCRATCH_ROOT is required")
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
    return IngestionScratchReaper(
        repository=get_workflow_repository(required=True),
        root_path=settings.WORKFLOW_INGESTION_SCRATCH_ROOT,
        worker_id=worker_id,
        boot_id=boot_id,
        pid_namespace_inode=process_identity["pid_namespace_inode"],
        batch_size=settings.WORKFLOW_INGESTION_SCRATCH_REAPER_BATCH_SIZE,
        claim_ttl_seconds=settings.WORKFLOW_INGESTION_SCRATCH_REAPER_CLAIM_TTL_SECONDS,
        max_attempts=settings.WORKFLOW_INGESTION_SCRATCH_REAPER_MAX_ATTEMPTS,
        retry_delay_seconds=settings.WORKFLOW_INGESTION_SCRATCH_REAPER_RETRY_DELAY_SECONDS,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Safely reap terminal Ingestion scratch on the current worker host"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="perform one bounded pass and exit",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=settings.WORKFLOW_INGESTION_SCRATCH_REAPER_INTERVAL_SECONDS,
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
            "host-local Ingestion scratch pass: %s",
            json.dumps(result, sort_keys=True),
        )
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
