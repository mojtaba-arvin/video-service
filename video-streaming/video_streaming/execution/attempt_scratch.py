"""Private temporary scratch directories owned by one durable workflow Attempt.

This helper provides per-Attempt path isolation for the lifetime of a handler.
It does not enforce filesystem quotas, persist scratch paths, or reap directories
left behind by abrupt worker loss; those remain separate Issue #72 acceptance
work and require the deployed host's filesystem/cgroup evidence.
"""
from contextlib import contextmanager
import os
import re
import tempfile

from video_streaming import settings


_ATTEMPT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_PURPOSE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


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

    os.makedirs(root, mode=0o700, exist_ok=True)
    root = os.path.realpath(root)
    if not os.path.isdir(root):
        raise ValueError("Attempt scratch root must be a directory")

    prefix = "attempt-{}-{}-".format(attempt_id, purpose)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=root) as directory:
        resolved_directory = os.path.realpath(directory)
        try:
            contained = os.path.commonpath((root, resolved_directory)) == root
        except ValueError:
            contained = False
        if not contained or os.path.islink(directory):
            raise RuntimeError("Attempt scratch directory escaped its configured root")
        yield directory
