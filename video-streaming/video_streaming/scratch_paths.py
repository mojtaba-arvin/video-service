"""Descriptor-safe helpers for private, host-local scratch directories.

Scratch cleanup is intentionally fail-closed: every path component is checked
without following symlinks, and deletion is performed relative to verified
directory file descriptors.
"""
import hashlib
import ntpath
import os
import re
import stat


class ScratchPathIdentityError(RuntimeError):
    """A scratch path no longer matches its recorded filesystem identity."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


_CHILD_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
_BOOT_ID = re.compile(r"^[0-9a-fA-F-]{36}$")


def _directory_flags():
    required = ("O_DIRECTORY", "O_NOFOLLOW")
    if any(not hasattr(os, name) for name in required):
        raise ScratchPathIdentityError(
            "descriptor_operations_unavailable",
            "the host does not support no-follow directory descriptors",
        )
    return (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
    )


def _validate_child_name(child_name):
    if not isinstance(child_name, str) or not _CHILD_NAME.fullmatch(child_name):
        raise ScratchPathIdentityError(
            "invalid_child_name",
            "scratch child names must be a single safe path component",
        )


def ensure_safe_scratch_root(configured_root, create=True, reject_percent=False):
    """Validate an absolute scratch root without resolving symlink components."""
    if not configured_root or not os.path.isabs(configured_root):
        raise ValueError("scratch root must be an absolute path")
    if reject_percent and "%" in configured_root:
        raise ValueError("scratch root must not contain '%'")
    root = os.path.normpath(configured_root)
    if root == os.path.sep:
        raise ValueError("filesystem root cannot be used as a scratch root")

    components = [part for part in root.split(os.path.sep) if part]
    current = os.path.sep
    effective_uid = os.geteuid()
    for index, component in enumerate(components):
        current = os.path.join(current, component)
        try:
            info = os.lstat(current)
        except FileNotFoundError as exc:
            if not create:
                raise ValueError("scratch root must exist") from exc
            try:
                os.mkdir(current, 0o700)
            except FileExistsError:
                pass
            info = os.lstat(current)

        if stat.S_ISLNK(info.st_mode):
            raise ValueError("scratch root contains a symlink component")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("scratch root contains a non-directory component")

        sticky_directory = bool(info.st_mode & stat.S_ISVTX)
        if info.st_uid not in (effective_uid, 0):
            raise ValueError("scratch root component is not owned by the worker or root")
        if info.st_mode & 0o022 and not sticky_directory:
            raise ValueError("scratch root is writable by other users")
        if index == len(components) - 1:
            if info.st_uid == 0 and info.st_uid != effective_uid and not sticky_directory:
                raise ValueError(
                    "scratch root must be worker-owned or a root-owned sticky directory"
                )
            if not os.access(current, os.W_OK | os.X_OK):
                raise ValueError("scratch root is not writable by the worker")
    return root


def open_safe_scratch_root(
    configured_root,
    expected_device=None,
    expected_inode=None,
):
    """Open and verify a scratch root, returning its path, fd, and stat result."""
    try:
        root = ensure_safe_scratch_root(configured_root, create=False)
    except ValueError as exc:
        raise ScratchPathIdentityError(
            "root_path_invalid",
            str(exc),
        ) from exc
    root_fd = os.open(root, _directory_flags())
    try:
        info = os.fstat(root_fd)
    except BaseException:
        os.close(root_fd)
        raise
    if not stat.S_ISDIR(info.st_mode):
        os.close(root_fd)
        raise ScratchPathIdentityError(
            "root_not_directory",
            "scratch root descriptor is not a directory",
        )
    if expected_device is not None and info.st_dev != expected_device:
        os.close(root_fd)
        raise ScratchPathIdentityError(
            "root_device_mismatch",
            "scratch root device differs from its recorded identity",
        )
    if expected_inode is not None and info.st_ino != expected_inode:
        os.close(root_fd)
        raise ScratchPathIdentityError(
            "root_inode_mismatch",
            "scratch root inode differs from its recorded identity",
        )
    return root, root_fd, info


def ensure_private_scratch_directory(directory, root_path):
    """Verify one private child directory using a descriptor-relative lookup."""
    root, root_fd, root_info = open_safe_scratch_root(root_path)
    try:
        absolute = os.path.abspath(directory)
        if os.path.dirname(absolute) != root:
            raise ScratchPathIdentityError(
                "child_outside_root",
                "scratch directory is not a direct child of its configured root",
            )
        child_name = os.path.basename(absolute)
        _validate_child_name(child_name)
        child_info = os.stat(child_name, dir_fd=root_fd, follow_symlinks=False)
        if not stat.S_ISDIR(child_info.st_mode):
            raise ScratchPathIdentityError(
                "child_not_directory",
                "scratch child is not a real directory",
            )
        child_fd = os.open(child_name, _directory_flags(), dir_fd=root_fd)
        try:
            opened = os.fstat(child_fd)
            if (opened.st_dev, opened.st_ino) != (
                child_info.st_dev,
                child_info.st_ino,
            ):
                raise ScratchPathIdentityError(
                    "child_identity_changed",
                    "scratch child changed while it was being opened",
                )
            if opened.st_dev != root_info.st_dev:
                raise ScratchPathIdentityError(
                    "child_device_mismatch",
                    "scratch child is not on the configured root filesystem",
                )
            if opened.st_uid != os.geteuid() or stat.S_IMODE(opened.st_mode) != 0o700:
                raise ScratchPathIdentityError(
                    "child_permissions_unsafe",
                    "scratch child must be worker-owned with mode 0700",
                )
        finally:
            os.close(child_fd)
        return absolute
    finally:
        os.close(root_fd)


def create_private_scratch_directory(
    root_path,
    child_name,
    expected_root_device=None,
    expected_root_inode=None,
):
    """Create one private child relative to a verified root directory fd."""
    _validate_child_name(child_name)
    root, root_fd, root_info = open_safe_scratch_root(
        root_path,
        expected_device=expected_root_device,
        expected_inode=expected_root_inode,
    )
    created_identity = None
    try:
        os.mkdir(child_name, 0o700, dir_fd=root_fd)
        created_identity = os.stat(
            child_name,
            dir_fd=root_fd,
            follow_symlinks=False,
        )
        if not stat.S_ISDIR(created_identity.st_mode):
            raise ScratchPathIdentityError(
                "created_child_not_directory",
                "created scratch child is not a directory",
            )
        child_fd = os.open(child_name, _directory_flags(), dir_fd=root_fd)
        try:
            child_info = os.fstat(child_fd)
            if (child_info.st_dev, child_info.st_ino) != (
                created_identity.st_dev,
                created_identity.st_ino,
            ):
                raise ScratchPathIdentityError(
                    "created_child_identity_changed",
                    "created scratch child changed while it was opened",
                )
            if child_info.st_dev != root_info.st_dev:
                raise ScratchPathIdentityError(
                    "created_child_device_mismatch",
                    "created scratch child is not on the root filesystem",
                )
            if (
                child_info.st_uid != os.geteuid()
                or stat.S_IMODE(child_info.st_mode) != 0o700
            ):
                raise ScratchPathIdentityError(
                    "created_child_permissions_unsafe",
                    "created scratch child does not have private ownership and mode",
                )
            return os.path.join(root, child_name), child_info
        finally:
            os.close(child_fd)
    except BaseException:
        if created_identity is not None:
            try:
                current = os.stat(
                    child_name,
                    dir_fd=root_fd,
                    follow_symlinks=False,
                )
                if (
                    stat.S_ISDIR(current.st_mode)
                    and (current.st_dev, current.st_ino)
                    == (created_identity.st_dev, created_identity.st_ino)
                ):
                    os.rmdir(child_name, dir_fd=root_fd)
            except OSError:
                pass
        raise
    finally:
        os.close(root_fd)


def _remove_directory_contents(directory_fd, expected_device, depth=0, budget=None):
    if budget is None:
        budget = [0]
    if depth > 32:
        raise ScratchPathIdentityError(
            "scratch_tree_depth_exceeded",
            "scratch tree exceeds the safe recursion depth",
        )

    # scandir streams directory entries; avoid materializing an unbounded list.
    with os.scandir(directory_fd) as entries:
        for entry in entries:
            child_name = entry.name
            budget[0] += 1
            if budget[0] > 10000:
                raise ScratchPathIdentityError(
                    "scratch_tree_entry_limit_exceeded",
                    "scratch tree exceeds the bounded cleanup entry limit",
                )
            try:
                child_info = os.stat(
                    child_name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )
            except FileNotFoundError as exc:
                raise ScratchPathIdentityError(
                    "nested_entry_disappeared",
                    "a nested scratch entry disappeared during cleanup",
                ) from exc
            if child_info.st_dev != expected_device:
                raise ScratchPathIdentityError(
                    "nested_device_mismatch",
                    "scratch tree contains a mount or device boundary",
                )
            if child_info.st_uid != os.geteuid():
                raise ScratchPathIdentityError(
                    "nested_owner_mismatch",
                    "scratch tree contains an entry owned by another user",
                )

            if stat.S_ISDIR(child_info.st_mode):
                try:
                    child_fd = os.open(
                        child_name,
                        _directory_flags(),
                        dir_fd=directory_fd,
                    )
                except FileNotFoundError as exc:
                    raise ScratchPathIdentityError(
                        "nested_directory_disappeared",
                        "a nested scratch directory disappeared during cleanup",
                    ) from exc
                try:
                    opened = os.fstat(child_fd)
                    if (opened.st_dev, opened.st_ino) != (
                        child_info.st_dev,
                        child_info.st_ino,
                    ):
                        raise ScratchPathIdentityError(
                            "nested_directory_identity_changed",
                            "nested scratch directory changed while it was opened",
                        )
                    _remove_directory_contents(
                        child_fd,
                        expected_device,
                        depth + 1,
                        budget,
                    )
                finally:
                    os.close(child_fd)

                try:
                    current = os.stat(
                        child_name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                except FileNotFoundError as exc:
                    raise ScratchPathIdentityError(
                        "nested_directory_disappeared",
                        "a nested scratch directory disappeared before removal",
                    ) from exc
                if (current.st_dev, current.st_ino) != (
                    child_info.st_dev,
                    child_info.st_ino,
                ):
                    raise ScratchPathIdentityError(
                        "nested_directory_identity_changed",
                        "nested scratch directory changed before removal",
                    )
                try:
                    os.rmdir(child_name, dir_fd=directory_fd)
                except FileNotFoundError as exc:
                    raise ScratchPathIdentityError(
                        "nested_directory_disappeared",
                        "a nested scratch directory disappeared during removal",
                    ) from exc
                continue

            if not stat.S_ISREG(child_info.st_mode) or child_info.st_nlink > 1:
                raise ScratchPathIdentityError(
                    "unsupported_scratch_entry",
                    "scratch tree contains a symlink, special file, or multiply-linked file",
                )

            try:
                file_fd = os.open(
                    child_name,
                    os.O_RDONLY
                    | getattr(os, "O_NOFOLLOW", 0)
                    | getattr(os, "O_CLOEXEC", 0),
                    dir_fd=directory_fd,
                )
            except FileNotFoundError as exc:
                raise ScratchPathIdentityError(
                    "nested_file_disappeared",
                    "a nested scratch file disappeared while it was opened",
                ) from exc
            try:
                opened = os.fstat(file_fd)
                if (opened.st_dev, opened.st_ino) != (
                    child_info.st_dev,
                    child_info.st_ino,
                ) or not stat.S_ISREG(opened.st_mode):
                    raise ScratchPathIdentityError(
                        "file_identity_changed",
                        "scratch file changed while it was opened",
                    )
            finally:
                os.close(file_fd)

            try:
                current = os.stat(
                    child_name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )
            except FileNotFoundError as exc:
                raise ScratchPathIdentityError(
                    "nested_file_disappeared",
                    "a nested scratch file disappeared before unlink",
                ) from exc
            if (current.st_dev, current.st_ino) != (
                child_info.st_dev,
                child_info.st_ino,
            ) or not stat.S_ISREG(current.st_mode):
                raise ScratchPathIdentityError(
                    "file_identity_changed",
                    "scratch file changed before unlink",
                )
            try:
                os.unlink(child_name, dir_fd=directory_fd)
            except FileNotFoundError as exc:
                raise ScratchPathIdentityError(
                    "nested_file_disappeared",
                    "a nested scratch file disappeared during unlink",
                ) from exc


def remove_private_scratch_directory(
    root_path,
    child_name,
    expected_root_device,
    expected_root_inode,
    expected_child_device,
    expected_child_inode,
):
    """Remove a recorded scratch child without following any path symlinks."""
    _validate_child_name(child_name)
    if expected_child_device is None or expected_child_inode is None:
        raise ScratchPathIdentityError(
            "child_identity_missing",
            "refusing to remove scratch without a persisted child identity",
        )
    root, root_fd, root_info = open_safe_scratch_root(
        root_path,
        expected_device=expected_root_device,
        expected_inode=expected_root_inode,
    )
    try:
        child_info = os.stat(
            child_name,
            dir_fd=root_fd,
            follow_symlinks=False,
        )
        if not stat.S_ISDIR(child_info.st_mode):
            raise ScratchPathIdentityError(
                "child_not_directory",
                "recorded scratch child is not a directory",
            )
        if (child_info.st_dev, child_info.st_ino) != (
            expected_child_device,
            expected_child_inode,
        ):
            raise ScratchPathIdentityError(
                "child_identity_mismatch",
                "scratch child differs from its persisted device/inode identity",
            )
        child_fd = os.open(child_name, _directory_flags(), dir_fd=root_fd)
        try:
            opened = os.fstat(child_fd)
            if (opened.st_dev, opened.st_ino) != (
                expected_child_device,
                expected_child_inode,
            ):
                raise ScratchPathIdentityError(
                    "child_identity_changed",
                    "scratch child changed while it was opened",
                )
            if opened.st_dev != root_info.st_dev:
                raise ScratchPathIdentityError(
                    "child_device_mismatch",
                    "scratch child is not on the configured root filesystem",
                )
            if opened.st_uid != os.geteuid() or stat.S_IMODE(opened.st_mode) != 0o700:
                raise ScratchPathIdentityError(
                    "child_permissions_unsafe",
                    "scratch child ownership or mode changed",
                )
            _remove_directory_contents(child_fd, root_info.st_dev)
        finally:
            os.close(child_fd)

        current = os.stat(
            child_name,
            dir_fd=root_fd,
            follow_symlinks=False,
        )
        if (current.st_dev, current.st_ino) != (
            expected_child_device,
            expected_child_inode,
        ) or not stat.S_ISDIR(current.st_mode):
            raise ScratchPathIdentityError(
                "child_identity_changed",
                "scratch child changed before final removal",
            )
        os.rmdir(child_name, dir_fd=root_fd)
    finally:
        os.close(root_fd)


def read_boot_id():
    """Return the Linux boot UUID, or 'unknown' when the host does not expose it."""
    try:
        with open(
            "/proc/sys/kernel/random/boot_id",
            "r",
            encoding="ascii",
        ) as handle:
            value = handle.read().strip().lower()
    except OSError:
        return "unknown"
    if not _BOOT_ID.fullmatch(value):
        return "unknown"
    return value



def _read_process_stat(pid):
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open("/proc/{}/stat".format(pid), flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ScratchPathIdentityError(
            "process_identity_unavailable",
            "the host cannot inspect the recorded process",
        ) from exc
    try:
        raw = os.read(descriptor, 4096)
    finally:
        os.close(descriptor)
    try:
        text = raw.decode("ascii")
        closing = text.rfind(")")
        if closing < 0:
            raise ValueError("missing process command terminator")
        fields = text[closing + 1:].split()
        if len(fields) <= 19 or len(fields[0]) != 1:
            raise ValueError("incomplete process stat record")
        start_ticks = int(fields[19])
    except (UnicodeDecodeError, ValueError, IndexError) as exc:
        raise ScratchPathIdentityError(
            "process_identity_malformed",
            "the recorded process identity could not be parsed",
        ) from exc
    if start_ticks <= 0:
        raise ScratchPathIdentityError(
            "process_identity_malformed",
            "the recorded process start time is invalid",
        )
    return {"state": fields[0], "start_ticks": start_ticks}


def read_process_identity(pid):
    """Read PID, start ticks, and PID-namespace inode without trusting PID alone.

    Returns None when the process has exited. Raises a safe identity error when
    /proc is unavailable or the process identity cannot be verified.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        raise ScratchPathIdentityError(
            "invalid_process_id",
            "process IDs must be positive integers",
        )
    try:
        current_namespace_inode = os.stat("/proc/self/ns/pid").st_ino
    except OSError as exc:
        raise ScratchPathIdentityError(
            "process_identity_unavailable",
            "the current PID namespace cannot be verified",
        ) from exc
    if current_namespace_inode <= 0:
        raise ScratchPathIdentityError(
            "process_identity_malformed",
            "the current PID namespace identity is invalid",
        )
    for _ in range(2):
        before = _read_process_stat(pid)
        if before is None:
            return None
        try:
            target_namespace_inode = os.stat(
                "/proc/{}/ns/pid".format(pid)
            ).st_ino
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ScratchPathIdentityError(
                "process_identity_unavailable",
                "the recorded process namespace cannot be verified",
            ) from exc
        after = _read_process_stat(pid)
        if after is None:
            return None
        if before["start_ticks"] == after["start_ticks"]:
            if target_namespace_inode <= 0:
                break
            return {
                "pid": pid,
                "state": after["state"],
                "start_ticks": after["start_ticks"],
                "pid_namespace_inode": target_namespace_inode,
                "current_pid_namespace_inode": current_namespace_inode,
            }
    raise ScratchPathIdentityError(
        "process_identity_raced",
        "the process identity changed while it was being inspected",
    )

def open_private_scratch_file(
    root_path,
    child_name,
    file_name,
    expected_root_device,
    expected_root_inode,
    expected_child_device,
    expected_child_inode,
    flags=None,
    mode=0o600,
):
    """Open one regular file relative to verified root/child descriptors.

    The returned file descriptor remains open; root and child descriptors are
    closed before returning. O_NOFOLLOW is always applied to the file itself.
    """
    _validate_child_name(child_name)
    if (
            not isinstance(file_name, str)
            or not file_name
            or file_name in (".", "..")
            or len(file_name.encode("utf-8")) > 255
            or os.path.basename(file_name) != file_name
            or "/" in file_name
            or "\\" in file_name
            or ntpath.splitdrive(file_name)[0]
            or "\x00" in file_name):
        raise ScratchPathIdentityError(
            "invalid_file_name",
            "scratch file names must be a single safe path component",
        )
    if flags is None:
        flags = os.O_RDONLY
    flags |= os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)

    root, root_fd, root_info = open_safe_scratch_root(
        root_path,
        expected_device=expected_root_device,
        expected_inode=expected_root_inode,
    )
    child_fd = None
    file_fd = None
    try:
        child_info = os.stat(
            child_name,
            dir_fd=root_fd,
            follow_symlinks=False,
        )
        if (
                not stat.S_ISDIR(child_info.st_mode)
                or (child_info.st_dev, child_info.st_ino)
                != (expected_child_device, expected_child_inode)
                or child_info.st_dev != root_info.st_dev):
            raise ScratchPathIdentityError(
                "child_identity_mismatch",
                "scratch child differs from its persisted device/inode identity",
            )
        child_fd = os.open(child_name, _directory_flags(), dir_fd=root_fd)
        opened_child = os.fstat(child_fd)
        if (
                (opened_child.st_dev, opened_child.st_ino)
                != (expected_child_device, expected_child_inode)
                or opened_child.st_uid != os.geteuid()
                or stat.S_IMODE(opened_child.st_mode) != 0o700):
            raise ScratchPathIdentityError(
                "child_permissions_unsafe",
                "scratch child is not the recorded private directory",
            )

        file_fd = os.open(file_name, flags, mode, dir_fd=child_fd)
        file_info = os.fstat(file_fd)
        if (
                not stat.S_ISREG(file_info.st_mode)
                or file_info.st_dev != root_info.st_dev
                or file_info.st_uid != os.geteuid()
                or file_info.st_nlink != 1
                or stat.S_IMODE(file_info.st_mode) != 0o600):
            raise ScratchPathIdentityError(
                "scratch_file_identity_unsafe",
                "scratch file must be a private, worker-owned regular file",
            )
        # Persist the directory entry before a handoff can be committed.
        os.fsync(child_fd)
        result = file_fd, file_info
        file_fd = None
        return result
    except FileNotFoundError as exc:
        raise ScratchPathIdentityError(
            "scratch_file_missing",
            "recorded scratch file or directory is missing",
        ) from exc
    except OSError as exc:
        if isinstance(exc, ScratchPathIdentityError):
            raise
        raise ScratchPathIdentityError(
            "scratch_file_open_failed",
            "recorded scratch file could not be opened safely",
        ) from exc
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if child_fd is not None:
            os.close(child_fd)
        os.close(root_fd)


def hash_private_scratch_file(
    root_path,
    child_name,
    file_name,
    expected_root_device,
    expected_root_inode,
    expected_child_device,
    expected_child_inode,
):
    """Hash a verified scratch file and reject concurrent mutation."""
    descriptor, initial = open_private_scratch_file(
        root_path,
        child_name,
        file_name,
        expected_root_device,
        expected_root_inode,
        expected_child_device,
        expected_child_inode,
        flags=os.O_RDONLY,
    )
    digest = hashlib.sha256()
    size = 0
    try:
        before = os.fstat(descriptor)
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        after = os.fstat(descriptor)
        if (
                (before.st_dev, before.st_ino, before.st_size,
                 before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_dev, after.st_ino, after.st_size,
                    after.st_mtime_ns, after.st_ctime_ns)
                or size != after.st_size
                or (initial.st_dev, initial.st_ino)
                != (after.st_dev, after.st_ino)):
            raise ScratchPathIdentityError(
                "scratch_file_changed_during_hash",
                "scratch file changed while its content was being verified",
            )
        return {
            "sha256": digest.hexdigest(),
            "size_bytes": size,
            "device": after.st_dev,
            "inode": after.st_ino,
        }
    finally:
        os.close(descriptor)


