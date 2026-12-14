"""Race-aware, no-follow observation of filesystem-allocated scratch bytes.

This is telemetry only. A point-in-time walk is not a quota and must never be
used as a substitute for filesystem-boundary enforcement.
"""
import os
import stat

from video_streaming.scratch_paths import ensure_safe_scratch_root


class ScratchAccountingError(RuntimeError):
    """The allocated-byte observation could not be completed safely."""


def _allocated_bytes(info):
    blocks = getattr(info, "st_blocks", None)
    if isinstance(blocks, bool) or not isinstance(blocks, int) or blocks < 0:
        raise ScratchAccountingError(
            "filesystem does not expose a valid allocated-block count"
        )
    return blocks * 512


def _same_entry(left, right):
    """Compare metadata that identifies the same observed directory entry."""
    return (
        left.st_dev,
        left.st_ino,
        stat.S_IFMT(left.st_mode),
        left.st_size,
        getattr(left, "st_blocks", None),
    ) == (
        right.st_dev,
        right.st_ino,
        stat.S_IFMT(right.st_mode),
        right.st_size,
        getattr(right, "st_blocks", None),
    )


def allocated_bytes(root):
    """Return a point-in-time allocated-byte count beneath one trusted root.

    The walk never follows symlinks, pins regular-file identity with a
    no-follow descriptor before counting it, deduplicates hard-linked inodes,
    and refuses to cross filesystem devices. Concurrent mutation or an
    unreadable/replaced entry fails the observation rather than silently
    reporting an under-count. Directory metadata allocation is included.
    """
    if not isinstance(root, str) or not os.path.isabs(root):
        raise ValueError("scratch accounting root must be an absolute path")
    original = os.path.abspath(root)
    current = os.path.abspath(os.sep)
    for component in original.split(os.path.sep):
        if not component:
            continue
        current = os.path.join(current, component)
        try:
            info = os.lstat(current)
        except FileNotFoundError as exc:
            raise ValueError("scratch accounting root must already exist") from exc
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("scratch accounting root path must not contain symlinks")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("scratch accounting root path components must be directories")

    canonical_root = ensure_safe_scratch_root(
        root, create=False, reject_percent=False
    )
    directory_flag = getattr(os, "O_DIRECTORY", None)
    nofollow_flag = getattr(os, "O_NOFOLLOW", None)
    if directory_flag is None or nofollow_flag is None:
        raise ScratchAccountingError(
            "platform lacks no-follow directory-open support"
        )
    flags = os.O_RDONLY | directory_flag | nofollow_flag
    try:
        root_fd = os.open(canonical_root, flags)
    except OSError as exc:
        raise ScratchAccountingError(
            "could not open the validated scratch root safely"
        ) from exc

    seen_files = set()
    root_info = os.fstat(root_fd)
    root_device = root_info.st_dev
    total = _allocated_bytes(root_info)

    def walk(directory_fd):
        nonlocal total
        try:
            names = os.listdir(directory_fd)
        except OSError as exc:
            raise ScratchAccountingError(
                "could not enumerate a scratch directory completely"
            ) from exc

        for name in names:
            try:
                info = os.stat(
                    name, dir_fd=directory_fd, follow_symlinks=False
                )
            except OSError as exc:
                raise ScratchAccountingError(
                    "scratch entry changed or became unreadable during accounting"
                ) from exc

            if info.st_dev != root_device:
                raise ScratchAccountingError(
                    "scratch accounting refuses to cross filesystem devices"
                )

            if stat.S_ISDIR(info.st_mode):
                child_fd = None
                try:
                    child_fd = os.open(name, flags, dir_fd=directory_fd)
                    opened = os.fstat(child_fd)
                    if (
                        not stat.S_ISDIR(opened.st_mode)
                        or opened.st_dev != info.st_dev
                        or opened.st_ino != info.st_ino
                    ):
                        raise ScratchAccountingError(
                            "scratch directory changed during accounting"
                        )
                    total += _allocated_bytes(opened)
                    walk(child_fd)
                except ScratchAccountingError:
                    raise
                except OSError as exc:
                    raise ScratchAccountingError(
                        "could not open a scratch subdirectory without following links"
                    ) from exc
                finally:
                    if child_fd is not None:
                        os.close(child_fd)
                continue

            identity = (info.st_dev, info.st_ino)
            if stat.S_ISREG(info.st_mode):
                if identity in seen_files:
                    continue
                # O_PATH pins an inode without requiring read permission on
                # Linux. Other platforms fall back to a no-follow read-only
                # open; failure is safer than silently under-counting.
                file_flags = getattr(os, "O_PATH", os.O_RDONLY)
                file_flags |= nofollow_flag
                file_flags |= getattr(os, "O_CLOEXEC", 0)
                file_flags |= getattr(os, "O_NONBLOCK", 0)
                file_fd = None
                try:
                    file_fd = os.open(name, file_flags, dir_fd=directory_fd)
                    opened = os.fstat(file_fd)
                    if (
                        not stat.S_ISREG(opened.st_mode)
                        or opened.st_dev != info.st_dev
                        or opened.st_ino != info.st_ino
                    ):
                        raise ScratchAccountingError(
                            "scratch file changed during accounting"
                        )
                    total += _allocated_bytes(opened)
                    seen_files.add(identity)
                except ScratchAccountingError:
                    raise
                except OSError as exc:
                    raise ScratchAccountingError(
                        "could not pin a scratch file without following links"
                    ) from exc
                finally:
                    if file_fd is not None:
                        os.close(file_fd)
                continue

            # Symlinks and other non-regular entries are never opened. Re-read
            # their no-follow metadata so a replaced entry cannot be counted
            # using a stale identity or allocation value.
            try:
                current_info = os.stat(
                    name, dir_fd=directory_fd, follow_symlinks=False
                )
            except OSError as exc:
                raise ScratchAccountingError(
                    "scratch entry changed or became unreadable during accounting"
                ) from exc
            if not _same_entry(info, current_info):
                raise ScratchAccountingError(
                    "scratch entry changed during accounting"
                )
            total += _allocated_bytes(current_info)

    try:
        walk(root_fd)
    finally:
        os.close(root_fd)
    return total
