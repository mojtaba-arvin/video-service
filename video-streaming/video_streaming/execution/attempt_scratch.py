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
    directory = tempfile.mkdtemp(prefix=prefix, dir=root)
    defer_cleanup = False
    try:
        # Revalidate both the root and newly created child after creation.
        ensure_private_scratch_directory(directory, root)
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
