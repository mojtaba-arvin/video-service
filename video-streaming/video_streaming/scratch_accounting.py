"""Race-aware, no-follow observation of filesystem-allocated scratch bytes.

This is telemetry only. A point-in-time walk is not a quota and must never be
used as a substitute for filesystem-boundary enforcement.
"""
import os
import re
import stat
import threading
from datetime import datetime, timezone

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


def allocated_bytes(
        root, max_entries=10000, max_depth=32,
        expected_device=None, expected_inode=None):
    """Return a point-in-time allocated-byte count beneath one trusted root.

    The walk never follows symlinks, pins regular-file identity with a
    no-follow descriptor before counting it, deduplicates hard-linked inodes,
    and refuses to cross filesystem devices. Concurrent mutation or an
    unreadable/replaced entry fails the observation rather than silently
    reporting an under-count. Directory metadata allocation is included.
    """
    if not isinstance(root, str) or not os.path.isabs(root):
        raise ValueError("scratch accounting root must be an absolute path")
    if (
        isinstance(max_entries, bool)
        or not isinstance(max_entries, int)
        or max_entries < 1
    ):
        raise ValueError("scratch accounting max_entries must be a positive integer")
    if (
        isinstance(max_depth, bool)
        or not isinstance(max_depth, int)
        or max_depth < 0
    ):
        raise ValueError("scratch accounting max_depth must be a nonnegative integer")
    if (expected_device is None) != (expected_inode is None):
        raise ValueError("scratch accounting expected root identity must include device and inode")
    if expected_device is not None and (
        isinstance(expected_device, bool)
        or not isinstance(expected_device, int)
        or expected_device < 0
        or isinstance(expected_inode, bool)
        or not isinstance(expected_inode, int)
        or expected_inode < 1
    ):
        raise ValueError("scratch accounting expected root identity is invalid")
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

    try:
        root_info = os.fstat(root_fd)
        if (
            not stat.S_ISDIR(root_info.st_mode)
            or (
                expected_device is not None
                and (
                    root_info.st_dev != expected_device
                    or root_info.st_ino != expected_inode
                )
            )
        ):
            raise ScratchAccountingError("scratch accounting root identity changed")
        root_device = root_info.st_dev
        total = _allocated_bytes(root_info)
    except BaseException:
        os.close(root_fd)
        raise
    seen_files = set()
    entry_count = 0

    def walk(directory_fd, depth=0):
        nonlocal total, entry_count
        if depth > max_depth:
            raise ScratchAccountingError(
                "scratch accounting exceeded the configured directory depth"
            )
        try:
            with os.scandir(directory_fd) as entries:
                for entry in entries:
                    entry_count += 1
                    if entry_count > max_entries:
                        raise ScratchAccountingError(
                            "scratch accounting exceeded the configured entry count"
                        )
                    name = entry.name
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
                            walk(child_fd, depth + 1)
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

                    # Symlinks and other non-regular entries are never opened.
                    # Re-read no-follow metadata to reject replaced entries.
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
        except ScratchAccountingError:
            raise
        except OSError as exc:
            raise ScratchAccountingError(
                "could not enumerate a scratch directory completely"
            ) from exc

    try:
        walk(root_fd)
    finally:
        os.close(root_fd)
    return total


class ScratchUsageSampler:
    """Persist bounded, sampled allocation observations for one owned root.

    The sampler is telemetry only. It does not reserve bytes or enforce a quota.
    """

    def __init__(
            self, root, record, interval_seconds=10.0,
            max_entries=10000, max_depth=32, expected_device=None,
            expected_inode=None, clock=None, stop_timeout_seconds=5.0):
        if not isinstance(root, str) or not os.path.isabs(root):
            raise ValueError("scratch usage sampler root must be absolute")
        if not callable(record):
            raise TypeError("scratch usage sampler requires a record callback")
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, (int, float))
            or not 0.1 <= interval_seconds <= 300
        ):
            raise ValueError("scratch usage sample interval must be between 0.1 and 300 seconds")
        if (
            isinstance(max_entries, bool)
            or not isinstance(max_entries, int)
            or max_entries < 1
        ):
            raise ValueError("scratch usage max_entries must be a positive integer")
        if (
            isinstance(max_depth, bool)
            or not isinstance(max_depth, int)
            or max_depth < 0
        ):
            raise ValueError("scratch usage max_depth must be a nonnegative integer")
        self.root = root
        self.record = record
        self.interval_seconds = float(interval_seconds)
        self.interval_ms = int(round(self.interval_seconds * 1000))
        if (expected_device is None) != (expected_inode is None):
            raise ValueError("scratch usage expected root identity must include device and inode")
        if expected_device is not None and (
            isinstance(expected_device, bool)
            or not isinstance(expected_device, int)
            or expected_device < 0
            or isinstance(expected_inode, bool)
            or not isinstance(expected_inode, int)
            or expected_inode < 1
        ):
            raise ValueError("scratch usage expected root identity is invalid")
        if (
            isinstance(stop_timeout_seconds, bool)
            or not isinstance(stop_timeout_seconds, (int, float))
            or not 0.1 <= stop_timeout_seconds <= 60
        ):
            raise ValueError("scratch usage sampler stop timeout must be between 0.1 and 60 seconds")
        self.max_entries = max_entries
        self.max_depth = max_depth
        self.expected_device = expected_device
        self.expected_inode = expected_inode
        self.stop_timeout_seconds = float(stop_timeout_seconds)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._stop = threading.Event()
        self._sample_lock = threading.Lock()
        self._thread = None
        self._started = False
        self._closed = False
        self._active = True
        self.last_observation = None

    @staticmethod
    def _error_code(exc):
        return re.sub(r"[^A-Za-z0-9_.-]", "_", type(exc).__name__)[:128] or "unknown"

    def sample_once(self):
        """Take and persist one observation without propagating telemetry failures."""
        with self._sample_lock:
            if self._closed or not self._active:
                return False
            sampled_at = self.clock()
            try:
                current = allocated_bytes(
                    self.root,
                    max_entries=self.max_entries,
                    max_depth=self.max_depth,
                    expected_device=self.expected_device,
                    expected_inode=self.expected_inode,
                )
                error_code = None
            except Exception as exc:
                current = None
                error_code = self._error_code(exc)

            # A stop timeout closes the sampler while a filesystem walk may
            # still be blocked. Never persist that late observation after the
            # owning context has moved into cleanup.
            if self._closed:
                return False

            try:
                accepted = self.record(
                    current, sampled_at, self.interval_ms, error_code
                )
            except Exception:
                self._active = False
                self._stop.set()
                return False
            if accepted is False:
                self._active = False
                self._stop.set()
                return False

            self.last_observation = {
                "current_allocated_bytes": current,
                "sampled_at": sampled_at,
                "accounting_interval_ms": self.interval_ms,
                "accounting_status": (
                    "AVAILABLE" if current is not None else "UNAVAILABLE"
                ),
                "accounting_error_code": error_code,
            }
            return True

    def _run(self):
        while not self._stop.wait(self.interval_seconds):
            if not self.sample_once():
                return

    def start(self):
        if self._started:
            raise RuntimeError("scratch usage sampler has already started")
        self._started = True
        if not self.sample_once():
            return self
        self._thread = threading.Thread(
            target=self._run,
            name="attempt-scratch-accounting",
            daemon=True,
        )
        try:
            self._thread.start()
        except Exception:
            self._thread = None
            self._active = False
            self._stop.set()
            sampled_at = self.clock()
            try:
                self.record(
                    None,
                    sampled_at,
                    self.interval_ms,
                    "sampler_start_failed",
                )
            except Exception:
                pass
            self.last_observation = {
                "current_allocated_bytes": None,
                "sampled_at": sampled_at,
                "accounting_interval_ms": self.interval_ms,
                "accounting_status": "UNAVAILABLE",
                "accounting_error_code": "sampler_start_failed",
            }
        return self

    def stop(self):
        if self._closed:
            return self.last_observation
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.stop_timeout_seconds)
            if self._thread.is_alive():
                self._closed = True
                self._active = False
                return self.last_observation
        if self._active:
            self.sample_once()
        self._closed = True
        return self.last_observation
