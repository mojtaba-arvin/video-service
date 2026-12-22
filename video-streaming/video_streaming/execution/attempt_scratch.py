"""Private temporary scratch directories owned by one durable workflow Attempt.

The directory is registered before creation and is created/removed relative to
verified directory descriptors. Unverified process termination defers cleanup
for the host-local reaper; no path-based recursive deletion is used.
"""
from contextlib import contextmanager
import logging
import os
import re
import secrets
import tempfile

from video_streaming import settings
from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    create_private_scratch_directory,
    ensure_safe_scratch_root,
    open_safe_scratch_root,
    read_boot_id,
    remove_private_scratch_directory,
)
from video_streaming.execution.errors import ProcessTreeTerminationError
from video_streaming.scratch_accounting import ScratchUsageSampler
from video_streaming.workflows.domain import AttemptLeaseLost


_LOG = logging.getLogger(__name__)


_ATTEMPT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_PURPOSE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


def _ensure_safe_root(configured_root):
    """Preserve the Attempt helper contract while sharing root validation."""
    return ensure_safe_scratch_root(
        configured_root,
        create=True,
        reject_percent=True,
    )


def _root_identity_is_current(root, root_info):
    """Return whether the configured path still names the recorded root."""
    try:
        current_root, current_fd, current_info = open_safe_scratch_root(
            root,
            expected_device=root_info.st_dev,
            expected_inode=root_info.st_ino,
        )
    except (OSError, ScratchPathIdentityError):
        return False
    try:
        return (
            current_root == root
            and current_info.st_dev == root_info.st_dev
            and current_info.st_ino == root_info.st_ino
        )
    finally:
        os.close(current_fd)


@contextmanager
def attempt_temporary_directory(context, purpose):
    """Yield a private temporary directory whose name identifies its Attempt."""
    attempt_id = getattr(context, "attempt_id", None)
    if not isinstance(attempt_id, str) or not _ATTEMPT_ID.fullmatch(attempt_id):
        raise ValueError("context.attempt_id must be a bounded opaque identifier")
    if not isinstance(purpose, str) or not _PURPOSE.fullmatch(purpose):
        raise ValueError("scratch purpose must be a lowercase bounded identifier")

    configured_root = settings.WORKFLOW_ATTEMPT_SCRATCH_ROOT
    if configured_root:
        if not os.path.isabs(configured_root):
            raise ValueError("WORKFLOW_ATTEMPT_SCRATCH_ROOT must be an absolute path")
        root = configured_root
    else:
        root = tempfile.gettempdir()
    root = _ensure_safe_root(root)

    register = getattr(context, "register_scratch", None)
    activate = getattr(context, "activate_scratch", None)
    finish = getattr(context, "finish_scratch", None)
    persistent = any(
        callable(callback) for callback in (register, activate, finish)
    )
    if persistent and not all(
        callable(callback) for callback in (register, activate, finish)
    ):
        raise ValueError("Attempt scratch persistence callbacks are incomplete")
    record_usage = getattr(context, "record_scratch_usage", None)
    accounting_enabled = (
        persistent and settings.WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_ENABLED
    )
    if accounting_enabled and not callable(record_usage):
        raise ValueError(
            "Attempt scratch accounting is enabled but its persistence callback is missing"
        )

    prefix = "attempt-{}-{}-".format(attempt_id, purpose)
    child_name = prefix + secrets.token_hex(16)
    root, root_fd, root_info = open_safe_scratch_root(root)
    try:
        boot_id = read_boot_id()
        if persistent and boot_id == "unknown":
            raise RuntimeError(
                "host boot identity is required for durable Attempt scratch"
            )
        record_id = None
        if persistent:
            # Commit ownership before creating the directory. A crash after
            # this point leaves an ALLOCATING record for safe recovery.
            record_id = register(
                purpose,
                root,
                child_name,
                root_info,
                boot_id,
            )
    finally:
        os.close(root_fd)

    directory = None
    child_info = None
    if persistent:
        try:
            directory, child_info = create_private_scratch_directory(
                root,
                child_name,
                root_info.st_dev,
                root_info.st_ino,
            )
            activate(record_id, child_info)
        except ScratchPathIdentityError as exc:
            if record_id is not None:
                finish(record_id, "QUARANTINED", exc.code)
            raise
        except Exception:
            # If activation loses its lease, the directory has not been
            # yielded to a handler. Remove only with the identity just opened;
            # otherwise leave the ALLOCATING row for conservative recovery.
            if child_info is not None:
                try:
                    remove_private_scratch_directory(
                        root,
                        child_name,
                        root_info.st_dev,
                        root_info.st_ino,
                        child_info.st_dev,
                        child_info.st_ino,
                    )
                except Exception:
                    pass
            raise
    else:
        directory, child_info = create_private_scratch_directory(
            root,
            child_name,
            root_info.st_dev,
            root_info.st_ino,
        )

    sampler = None
    if accounting_enabled:
        sampler = ScratchUsageSampler(
            directory,
            lambda current, sampled_at, interval_ms, error_code: record_usage(
                record_id, current, sampled_at, interval_ms, error_code
            ),
            interval_seconds=settings.WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_INTERVAL_SECONDS,
            expected_device=child_info.st_dev,
            expected_inode=child_info.st_ino,
        )
        sampler.start()

    defer_cleanup = False
    sampler_stopped = False

    def stop_sampler():
        nonlocal sampler_stopped
        if sampler is not None and not sampler_stopped:
            sampler.stop()
            sampler_stopped = True

    try:
        try:
            yield directory
        except ProcessTreeTerminationError:
            # Stop observation before marking usage unknown while a child may
            # still be writing. Do not unlink until process termination is verified.
            defer_cleanup = True
            stop_sampler()
            if persistent:
                finish(
                    record_id,
                    "CLEANUP_PENDING",
                    "process_termination_unverified",
                )
            raise
    finally:
        stop_sampler()
        if not defer_cleanup and child_info is not None:
            try:
                remove_private_scratch_directory(
                    root,
                    child_name,
                    root_info.st_dev,
                    root_info.st_ino,
                    child_info.st_dev,
                    child_info.st_ino,
                )
            except FileNotFoundError:
                root_matches = _root_identity_is_current(root, root_info)
                if persistent and record_id is not None:
                    final_state = "MISSING" if root_matches else "QUARANTINED"
                    reason = (
                        "scratch_child_missing"
                        if root_matches else "scratch_root_identity_unavailable"
                    )
                    try:
                        finish(record_id, final_state, reason)
                    except AttemptLeaseLost:
                        _LOG.debug(
                            "scratch ownership changed before missing/root state could be recorded"
                        )
                    else:
                        if final_state == "QUARANTINED":
                            _LOG.warning(
                                "scratch ownership quarantined because its root identity is unavailable"
                            )
                elif not root_matches:
                    raise
            except ScratchPathIdentityError as exc:
                if persistent and exc.code == "scratch_tree_entry_limit_exceeded":
                    try:
                        finish(record_id, "QUARANTINED", exc.code)
                    except AttemptLeaseLost:
                        _LOG.warning(
                            "scratch cleanup exceeded its entry budget after the Attempt lease expired"
                        )
                    else:
                        _LOG.warning(
                            "scratch directory quarantined after exceeding cleanup entry budget"
                        )
                else:
                    if persistent:
                        finish(record_id, "QUARANTINED", exc.code)
                    raise
            except OSError:
                if persistent:
                    finish(record_id, "CLEANUP_PENDING", "directory_cleanup_failed")
                raise
            else:
                if persistent:
                    finish(record_id, "CLEANED")
