"""Shared validation for private scratch roots and their temporary children."""
import os
import stat


def ensure_safe_scratch_root(configured_root, *, create=False, reject_percent=False):
    """Return a canonical scratch root after validating every path component.

    Existing roots must be owned by the worker or root. Group/other-writable
    ancestors are rejected unless the sticky bit protects the directory.
    When create is false, every component must already exist; this is used by
    session-owned ingestion scratch, whose mount is provisioned by operators.
    """
    if not isinstance(configured_root, str) or not configured_root:
        raise ValueError("scratch root must be a non-empty path")
    if not os.path.isabs(configured_root):
        raise ValueError("scratch root must be an absolute path")

    root = os.path.realpath(os.path.abspath(configured_root))
    if root == os.path.abspath(os.sep):
        raise ValueError("scratch root must not be the filesystem root")
    if reject_percent and "%" in root:
        raise ValueError(
            "scratch root must not contain '%' because FFmpeg HLS expands "
            "percent placeholders in segment output paths"
        )

    current = os.path.abspath(os.sep)
    for component in root.split(os.path.sep):
        if not component:
            continue
        current = os.path.join(current, component)
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            if not create:
                raise ValueError("configured scratch root must be provisioned in advance")
            try:
                os.mkdir(current, 0o700)
            except FileExistsError:
                # Another creator won the race; validate what now exists.
                pass
            info = os.lstat(current)

        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("scratch root path components must be real directories")
        if info.st_uid not in {os.geteuid(), 0}:
            raise ValueError("scratch root and ancestors must be owned by the worker or root")

        mode = info.st_mode
        if mode & (stat.S_IWGRP | stat.S_IWOTH) and not mode & stat.S_ISVTX:
            raise ValueError(
                "scratch root and ancestors must not be writable by other users "
                "unless protected by the sticky bit"
            )

    if not os.access(root, os.W_OK | os.X_OK):
        raise ValueError("scratch root must be writable by the worker")
    return root


def ensure_private_scratch_directory(directory, root):
    """Verify a newly created temporary directory is private and under root."""
    canonical_root = ensure_safe_scratch_root(
        root, create=False, reject_percent=False
    )
    try:
        info = os.lstat(directory)
        resolved = os.path.realpath(directory)
        contained = os.path.commonpath((canonical_root, resolved)) == canonical_root
    except (OSError, ValueError):
        contained = False
        info = None

    if (
        not contained
        or resolved == canonical_root
        or info is None
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise RuntimeError("temporary scratch directory escaped its private root")
    return resolved
