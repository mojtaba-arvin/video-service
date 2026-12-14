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


def allocated_bytes(root):
    """Return a point-in-time allocated-byte count beneath one trusted root.

    The walk never follows symlinks, deduplicates hard-linked inodes, and
    refuses to cross filesystem devices. Concurrent mutation or an unreadable
    entry fails the observation rather than silently reporting an
    under-count. Directory metadata allocation is included.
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
                seen_files.add(identity)
            # Symlinks are accounted as directory entries but never followed.
            total += _allocated_bytes(info)

    try:
        walk(root_fd)
    finally:
        os.close(root_fd)
    return total
