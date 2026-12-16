"""Private, lease-fenced scratch directories for ingestion finalization.

The ownership row is committed before the child directory is created. The
child device/inode is committed before any source bytes are written. Cleanup
uses only the verified root and child identities; ambiguous paths are retained
for quarantine rather than recursively deleted by pathname.
"""
from contextlib import contextmanager
import logging
import os
import re
import secrets

from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    create_private_scratch_directory,
    ensure_safe_scratch_root,
    open_safe_scratch_root,
    remove_private_scratch_directory,
)


_LOG = logging.getLogger(__name__)
_INGESTION_ID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
_PURPOSE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _root_is_current(root, root_info):
    try:
        _, root_fd, current = open_safe_scratch_root(
            root,
            expected_device=root_info.st_dev,
            expected_inode=root_info.st_ino,
        )
    except (OSError, ScratchPathIdentityError):
        return False
    try:
        return (
            current.st_dev == root_info.st_dev
            and current.st_ino == root_info.st_ino
        )
    finally:
        os.close(root_fd)


def _inspect_allocating(root, root_info, child_name):
    """Never infer ownership from a child name without a committed inode."""
    try:
        _, root_fd, _ = open_safe_scratch_root(
            root,
            expected_device=root_info.st_dev,
            expected_inode=root_info.st_ino,
        )
    except (OSError, ScratchPathIdentityError):
        return "QUARANTINED", "root_identity_unavailable"
    try:
        try:
            os.stat(child_name, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            return "MISSING", "scratch_child_not_created"
        except OSError:
            return "QUARANTINED", "scratch_child_inspection_failed"
        return "QUARANTINED", "allocating_child_identity_unrecorded"
    finally:
        os.close(root_fd)


@contextmanager
def ingestion_temporary_directory(
    service,
    ingestion_id,
    token_hash,
    worker_id,
    boot_id,
    process_pid,
    process_start_ticks,
    pid_namespace_inode,
    root_path,
    persistent_enabled,
    purpose="finalize",
):
    """Yield one private ingestion scratch child bound to a finalization lease.

    Durable registration is used only when an explicit ingestion scratch root
    and known host worker/boot/process identities are configured. Without those
    deployment prerequisites, normal descriptor-safe cleanup still applies,
    but no host-local recovery claim is made.
    """
    if not isinstance(ingestion_id, str) or not _INGESTION_ID.fullmatch(ingestion_id):
        raise ValueError("ingestion_id must be a bounded opaque identifier")
    if not isinstance(purpose, str) or not _PURPOSE.fullmatch(purpose):
        raise ValueError("scratch purpose must be a lowercase bounded identifier")
    if not isinstance(token_hash, str) or not _SHA256.fullmatch(token_hash):
        raise ValueError("finalization token hash must be lowercase SHA-256")

    root = ensure_safe_scratch_root(
        root_path,
        create=False,
        reject_percent=False,
    )
    root, root_fd, root_info = open_safe_scratch_root(root)
    os.close(root_fd)

    persistent = bool(
        persistent_enabled
        and isinstance(worker_id, str)
        and worker_id.strip()
        and isinstance(boot_id, str)
        and boot_id
        and boot_id != "unknown"
        and isinstance(process_pid, int)
        and not isinstance(process_pid, bool)
        and process_pid > 0
        and isinstance(process_start_ticks, int)
        and not isinstance(process_start_ticks, bool)
        and process_start_ticks > 0
        and isinstance(pid_namespace_inode, int)
        and not isinstance(pid_namespace_inode, bool)
        and pid_namespace_inode > 0
    )
    child_name = "ingestion-{}-{}-{}".format(
        ingestion_id,
        purpose,
        secrets.token_hex(16),
    )
    record_id = None
    if persistent:
        registration = service.register_scratch(
            ingestion_id=ingestion_id,
            token_hash=token_hash,
            purpose=purpose,
            root_path=root,
            root_info=root_info,
            child_name=child_name,
            worker_id=worker_id.strip(),
            boot_id=boot_id,
            process_pid=process_pid,
            process_start_ticks=process_start_ticks,
            pid_namespace_inode=pid_namespace_inode,
        )
        record_id = registration["record_id"]
        child_name = registration["child_name"]
        if registration["state"] != "ALLOCATING":
            raise RuntimeError("ingestion scratch registration is not allocatable")

    directory = None
    child_info = None
    try:
        directory, child_info = create_private_scratch_directory(
            root,
            child_name,
            root_info.st_dev,
            root_info.st_ino,
        )
        if persistent:
            service.activate_scratch(
                record_id=record_id,
                ingestion_id=ingestion_id,
                token_hash=token_hash,
                process_pid=process_pid,
                process_start_ticks=process_start_ticks,
                pid_namespace_inode=pid_namespace_inode,
                root_info=root_info,
                child_info=child_info,
            )
    except Exception:
        if persistent and record_id is not None:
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
                    outcome, reason = "QUARANTINED", "activation_cleanup_unverified"
                else:
                    outcome, reason = "MISSING", "activation_failed_child_removed"
            else:
                outcome, reason = _inspect_allocating(root, root_info, child_name)
            try:
                service.finish_scratch(
                    record_id=record_id,
                    ingestion_id=ingestion_id,
                    token_hash=token_hash,
                    outcome=outcome,
                    reason=reason,
                    child_info=child_info,
                )
            except Exception:
                _LOG.exception("could not record failed ingestion scratch allocation")
        raise

    body_error = None
    try:
        try:
            yield directory
        except BaseException as exc:
            body_error = exc
            raise
    finally:
        cleanup_error = None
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
            if _root_is_current(root, root_info):
                outcome, reason = "MISSING", "scratch_child_missing"
            else:
                outcome, reason = "QUARANTINED", "scratch_root_identity_unavailable"
        except ScratchPathIdentityError as exc:
            outcome, reason = "QUARANTINED", exc.code
            cleanup_error = exc
        except OSError as exc:
            outcome, reason = "CLEANUP_PENDING", "directory_cleanup_failed"
            cleanup_error = exc
        else:
            outcome, reason = "CLEANED", None

        if persistent:
            try:
                service.finish_scratch(
                    record_id=record_id,
                    ingestion_id=ingestion_id,
                    token_hash=token_hash,
                    outcome=outcome,
                    reason=reason,
                    child_info=child_info,
                )
            except Exception:
                if body_error is None and cleanup_error is None:
                    raise
                _LOG.exception("could not persist ingestion scratch cleanup state")

        if cleanup_error is not None:
            if body_error is None:
                raise cleanup_error
            _LOG.error(
                "ingestion scratch cleanup failed while preserving the original error",
                exc_info=(type(cleanup_error), cleanup_error, cleanup_error.__traceback__),
            )
