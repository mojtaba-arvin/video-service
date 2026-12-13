"""Private temporary scratch directories owned by one durable workflow Attempt.

This helper provides per-Attempt path isolation for the lifetime of a handler.
It does not enforce filesystem quotas, persist scratch paths, or reap directories
left behind by abrupt worker loss or an unverified process-tree termination.
Those remain separate Issue #72 acceptance work and require the deployed host's
filesystem/cgroup evidence.
"""
from contextlib import contextmanager
import os
import re
import shutil
import stat
import tempfile

from video_streaming import settings
from video_streaming.execution.process_control import ProcessTreeTerminationError


_ATTEMPT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_PURPOSE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


def _ensure_safe_root(configured_root):
    """Create and validate a scratch root with non-replaceable ancestors."""
    root = os.path.realpath(os.path.abspath(configured_root))
    if root == os.path.abspath(os.sep):
        raise ValueError("Attempt scratch root must not be the filesystem root")
    if "%" in root:
        raise ValueError(
            "Attempt scratch root must not contain '%' because FFmpeg HLS "
            "expands percent placeholders in segment output paths"
        )

    current = os.path.abspath(os.sep)
    for component in root.split(os.path.sep):
        if not component:
            continue
        current = os.path.join(current, component)
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            try:
                os.mkdir(current, 0o700)
            except FileExistsError:
                # Another creator won the race; validate what now exists.
                pass
            info = os.lstat(current)

        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Attempt scratch path components must be real directories")
        if info.st_uid not in {os.geteuid(), 0}:
            raise ValueError(
                "Attempt scratch root and ancestors must be owned by the worker or root"
            )

        mode = info.st_mode
        if mode & (stat.S_IWGRP | stat.S_IWOTH) and not mode & stat.S_ISVTX:
            raise ValueError(
                "Attempt scratch root and ancestors must not be writable by "
                "other users unless protected by the sticky bit"
            )

    if not os.access(root, os.W_OK | os.X_OK):
        raise ValueError("Attempt scratch root must be writable by the worker")
    return root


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
    directory = tempfile.mkdtemp(prefix=prefix, dir=root)
    defer_cleanup = False
    try:
        directory_info = os.lstat(directory)
        resolved_directory = os.path.realpath(directory)
        try:
            contained = os.path.commonpath((root, resolved_directory)) == root
        except ValueError:
            contained = False
        if (
            not contained
            or not stat.S_ISDIR(directory_info.st_mode)
            or directory_info.st_uid != os.geteuid()
            or stat.S_IMODE(directory_info.st_mode) != 0o700
        ):
            raise RuntimeError("Attempt scratch directory escaped its private root")
        # Revalidate after creation. Every ancestor is owned by the worker or
        # trusted root, and non-sticky ancestors are not group/other-writable.
        # A sticky directory's owner can still rename children, which is why
        # untrusted owners are rejected even when the sticky bit is set.
        if _ensure_safe_root(root) != root:
            raise RuntimeError("Attempt scratch root changed during creation")
        try:
            yield directory
        except ProcessTreeTerminationError:
            # Do not unlink scratch files while an FFmpeg descendant may still
            # hold them open or continue writing. A later worker-side recovery
            # path must reap this orphan only after the Attempt scope is empty.
            defer_cleanup = True
            raise
    finally:
        if not defer_cleanup:
            try:
                shutil.rmtree(directory)
            except FileNotFoundError:
                pass
