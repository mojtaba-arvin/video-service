"""Host-local, lease-fenced cleanup for Attempt-owned scratch directories.

This process is deliberately separate from Celery recovery. It deletes only
same-host scratch whose Attempt lease is released and whose authenticated
termination receipt proves the exact cgroup scope is empty.
"""
import argparse
import errno
import json
import logging
import os
import time

from video_streaming import settings
from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    ensure_safe_scratch_root,
    open_safe_scratch_root,
    read_boot_id,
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


class AttemptScratchReaper:
    """Claim and safely remove only eligible Attempt scratch on this host."""

    def __init__(
        self,
        repository,
        root_path,
        worker_id,
        boot_id,
        batch_size=25,
        claim_ttl_seconds=600,
        max_attempts=3,
        retry_delay_seconds=30,
    ):
        if repository is None:
            raise ValueError("workflow repository is required")
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("stable host worker identity is required")
        if not isinstance(boot_id, str) or boot_id == "unknown":
            raise ValueError("known Linux boot identity is required")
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
            reject_percent=True,
        )
        root, root_fd, root_info = open_safe_scratch_root(root_path)
        os.close(root_fd)
        self.repository = repository
        self.root_path = root
        self.root_device = root_info.st_dev
        self.root_inode = root_info.st_ino
        self.worker_id = worker_id.strip()
        self.boot_id = boot_id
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
        """An ALLOCATING row has no persisted child inode and is never deleted."""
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

    def _remove_claim(self, claim):
        if claim["state"] == "ALLOCATING":
            return self._inspect_allocating(claim)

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
        claim_result = self.repository.claim_attempt_scratch_cleanup(
            root_path=self.root_path,
            root_device=self.root_device,
            root_inode=self.root_inode,
            worker_id=self.worker_id,
            boot_id=self.boot_id,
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
            "claim_lost": 0,
        }
        for claim in claims:
            outcome, reason = self._remove_claim(claim)
            try:
                final_state = self.repository.complete_attempt_scratch_cleanup(
                    record_id=claim["record_id"],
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
    if not settings.WORKFLOW_SCRATCH_REAPER_ENABLED:
        raise RuntimeError("WORKFLOW_SCRATCH_REAPER_ENABLED is false")
    if not settings.ATTEMPT_CGROUP_V2_ENABLED:
        raise RuntimeError("authenticated cgroup v2 supervision is required")
    if not settings.WORKFLOW_ATTEMPT_SCRATCH_ROOT:
        raise RuntimeError("WORKFLOW_ATTEMPT_SCRATCH_ROOT is required")
    boot_id = read_boot_id()
    if boot_id == "unknown":
        raise RuntimeError("the host boot identity is unavailable")
    return AttemptScratchReaper(
        repository=get_workflow_repository(required=True),
        root_path=settings.WORKFLOW_ATTEMPT_SCRATCH_ROOT,
        worker_id=settings.ATTEMPT_CGROUP_V2_WORKER_ID,
        boot_id=boot_id,
        batch_size=settings.WORKFLOW_SCRATCH_REAPER_BATCH_SIZE,
        claim_ttl_seconds=settings.WORKFLOW_SCRATCH_REAPER_CLAIM_TTL_SECONDS,
        max_attempts=settings.WORKFLOW_SCRATCH_REAPER_MAX_ATTEMPTS,
        retry_delay_seconds=settings.WORKFLOW_SCRATCH_REAPER_RETRY_DELAY_SECONDS,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Safely reap terminal Attempt scratch on the current worker host"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="perform one bounded pass and exit",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=settings.WORKFLOW_SCRATCH_REAPER_INTERVAL_SECONDS,
    )
    args = parser.parse_args(argv)
    if not 5 <= args.interval_seconds <= 3600:
        parser.error("--interval-seconds must be between 5 and 3600")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    reaper = _build_reaper()
    if args.once:
        print(json.dumps(reaper.run_once(), sort_keys=True))
        return 0

    while True:
        result = reaper.run_once()
        _LOG.info("host-local Attempt scratch pass: %s", json.dumps(result, sort_keys=True))
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
