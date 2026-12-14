"""Private temporary scratch directories owned by one durable workflow Attempt.

This helper provides per-Attempt path isolation for the lifetime of a handler.
When invoked with a durable WorkflowNodeExecutor context, it registers the intended
child before creation and persists the verified device/inode before yielding it.
It still does not reap directories after abrupt worker loss or enforce filesystem
quotas; those remain separate Issue #72 acceptance work requiring deployed-host evidence.
"""
from contextlib import contextmanager
import os
import re
import secrets
import shutil
import stat
import tempfile

from video_streaming import settings
from video_streaming.scratch_paths import (
    ensure_private_scratch_directory,
    ensure_safe_scratch_root,
)
from video_streaming.execution.errors import ProcessTreeTerminationError


_ATTEMPT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_PURPOSE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


def _ensure_safe_root(configured_root):
    """Preserve the Attempt helper contract while sharing root validation."""
    return ensure_safe_scratch_root(
        configured_root, create=True, reject_percent=True
    )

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

    prefix = "attempt-{}-{}-".format(attempt_id, purpose)
    register = getattr(context, "register_scratch", None)
    activate = getattr(context, "activate_scratch", None)
    finish = getattr(context, "finish_scratch", None)
    persistent = any(callable(callback) for callback in (register, activate, finish))
    if persistent and not all(callable(callback) for callback in (register, activate, finish)):
        raise ValueError("Attempt scratch persistence callbacks are incomplete")

    record_id = None
    if persistent:
        try:
            with open("/proc/sys/kernel/random/boot_id", "r", encoding="ascii") as source:
                boot_id = source.read(128).strip()
        except OSError as exc:
            raise RuntimeError("host boot identity is required for durable Attempt scratch") from exc
        if not re.fullmatch(r"[0-9a-fA-F-]{16,64}", boot_id):
            raise RuntimeError("host boot identity is invalid")
        root_info = os.stat(root, follow_symlinks=False)
        child_name = prefix + secrets.token_hex(16)
        # Commit ownership before creating the directory. A crash after this
        # point leaves an ALLOCATING record that recovery can inspect safely.
        record_id = register(purpose, root, child_name, root_info, boot_id)
        directory = os.path.join(root, child_name)
        os.mkdir(directory, 0o700)
        directory_fd = None
        try:
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
            if not getattr(os, "O_DIRECTORY", 0) or not getattr(os, "O_NOFOLLOW", 0):
                raise RuntimeError("platform lacks no-follow scratch directory opens")
            directory_fd = os.open(directory, flags)
            child_info = os.fstat(directory_fd)
            if (
                not stat.S_ISDIR(child_info.st_mode)
                or child_info.st_dev != root_info.st_dev
                or child_info.st_uid != os.geteuid()
                or stat.S_IMODE(child_info.st_mode) != 0o700
            ):
                raise ValueError("Attempt scratch directory identity is unsafe")
            ensure_private_scratch_directory(directory, root)
            activate(record_id, child_info)
        finally:
            if directory_fd is not None:
                os.close(directory_fd)
    else:
        directory = tempfile.mkdtemp(prefix=prefix, dir=root)

    defer_cleanup = False
    try:
        # Revalidate both the root and newly created child after creation.
        ensure_private_scratch_directory(directory, root)
        try:
            yield directory
        except ProcessTreeTerminationError:
            # Do not unlink scratch files while an FFmpeg descendant may still
            # hold them open or continue writing. Preserve the durable record
            # for a host-local reaper after process-scope termination is proven.
            defer_cleanup = True
            if persistent:
                finish(record_id, "CLEANUP_PENDING", "process_termination_unverified")
            raise
    finally:
        if not defer_cleanup:
            try:
                shutil.rmtree(directory)
            except FileNotFoundError:
                pass
            except Exception:
                if persistent:
                    finish(record_id, "CLEANUP_PENDING", "directory_cleanup_failed")
                raise
            else:
                if persistent:
                    finish(record_id, "CLEANED")
