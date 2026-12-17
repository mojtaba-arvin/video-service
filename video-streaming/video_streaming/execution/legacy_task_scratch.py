"""Safe scratch lifecycle helpers for legacy Celery input tasks."""
import hashlib
import os
import secrets

from video_streaming import settings
from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    create_private_scratch_directory,
    hash_private_scratch_file,
    open_private_scratch_file,
    open_safe_scratch_root,
    read_boot_id,
    read_process_identity,
)


class LegacyTaskScratchDownloadError(RuntimeError):
    """Raised when an input object cannot be safely materialized in scratch."""


class LegacyTaskScratchSession:
    """Owns one worker-local scratch allocation for a legacy task execution."""

    def __init__(
            self,
            repository,
            root_path,
            worker_id,
            boot_id,
            process_identity):
        self.repository = repository
        self.root_path = os.path.abspath(os.fspath(root_path))
        self.worker_id = str(worker_id or "").strip()
        self.boot_id = str(boot_id or "").strip()
        self.process_identity = dict(process_identity or {})
        if not self.worker_id or not self.boot_id:
            raise ValueError("stable worker and boot identities are required")
        required = ("pid", "start_ticks", "pid_namespace_inode")
        if any(self.process_identity.get(key) is None for key in required):
            raise ValueError("complete process identity is required")

        root, root_fd, root_info = open_safe_scratch_root(self.root_path)
        os.close(root_fd)
        self.root_path = root
        self.root_device = root_info.st_dev
        self.root_inode = root_info.st_ino

    def allocate_file(self, execution_id, lease_token, purpose, file_name):
        """Register ownership before creating the private child and file."""
        if purpose not in (
                "input-download", "input-analysis", "output-processing"):
            raise ValueError("unsupported legacy task scratch purpose")
        child_name = "{}-{}-{}".format(
            execution_id, purpose, secrets.token_hex(8)
        )
        record_id = self.repository.register_legacy_task_scratch(
            execution_id,
            lease_token,
            purpose,
            self.root_path,
            self.root_device,
            self.root_inode,
            child_name,
            self.worker_id,
            self.boot_id,
            self.process_identity,
        )
        child_path, child_info = create_private_scratch_directory(
            self.root_path,
            child_name,
            self.root_device,
            self.root_inode,
        )
        self.repository.activate_legacy_task_scratch(
            record_id,
            execution_id,
            lease_token,
            self.root_device,
            self.root_inode,
            child_info.st_dev,
            child_info.st_ino,
        )
        descriptor, _ = open_private_scratch_file(
            self.root_path,
            child_name,
            file_name,
            self.root_device,
            self.root_inode,
            child_info.st_dev,
            child_info.st_ino,
            flags=os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        )
        return {
            "record_id": record_id,
            "purpose": purpose,
            "root_path": self.root_path,
            "root_device": self.root_device,
            "root_inode": self.root_inode,
            "child_name": child_name,
            "child_path": child_path,
            "child_device": child_info.st_dev,
            "child_inode": child_info.st_ino,
            "file_name": file_name,
            "file_path": os.path.join(child_path, file_name),
            "file_descriptor": descriptor,
        }

    def download(
            self,
            execution_id,
            lease_token,
            s3_service,
            bucket_name,
            object_key,
            file_name,
            expected_size,
            callback=None,
            purpose="input-download",
            complete_handoff=True,
            heartbeat=None):
        """Stream, fsync, hash and durably hand off one downloaded object."""
        scratch = None
        try:
            scratch = self.allocate_file(
                execution_id, lease_token, purpose, file_name
            )
            if heartbeat is not None:
                heartbeat.assert_owned()

            def transfer_progress(*args, **kwargs):
                if heartbeat is not None:
                    heartbeat.on_progress(*args, **kwargs)
                if callback is not None:
                    callback(*args, **kwargs)

            with os.fdopen(scratch.pop("file_descriptor"), "wb") as target:
                downloaded = s3_service.download_to_fileobj(
                    object_key,
                    target,
                    bucket_name=bucket_name,
                    callback=transfer_progress,
                )
                if not downloaded:
                    raise LegacyTaskScratchDownloadError(
                        "source object could not be downloaded"
                    )
                target.flush()
                os.fsync(target.fileno())

            if heartbeat is not None:
                heartbeat.assert_owned()
            verified = hash_private_scratch_file(
                scratch["root_path"],
                scratch["child_name"],
                scratch["file_name"],
                scratch["root_device"],
                scratch["root_inode"],
                scratch["child_device"],
                scratch["child_inode"],
            )
            if (
                    expected_size is not None
                    and verified["size_bytes"] != int(expected_size)):
                raise LegacyTaskScratchDownloadError(
                    "downloaded source size differs from object metadata"
                )
            if heartbeat is not None:
                heartbeat.assert_owned()
            execution = None
            if complete_handoff:
                execution = self.repository.complete_legacy_task_handoff(
                    execution_id,
                    lease_token,
                    verified["sha256"],
                    verified["size_bytes"],
                )
            return {
                "execution": execution,
                "scratch": {
                    key: value
                    for key, value in scratch.items()
                    if key != "file_path"
                },
                "file_path": scratch["file_path"],
                "sha256": verified["sha256"],
                "size_bytes": verified["size_bytes"],
                "file_device": verified["device"],
                "file_inode": verified["inode"],
            }
        except Exception:
            try:
                self.finish(
                    execution_id,
                    lease_token,
                    outcome="FAILED",
                    error_code="input_download_failed",
                )
            except Exception:
                # The reaper remains the recovery path if the lease was lost.
                pass
            raise

    def verify_handoff(self, execution_id, file_name):
        """Return a verified path only when this worker owns a matching host record."""
        handoff = self.repository.get_legacy_task_handoff(execution_id)
        if handoff is None:
            return None
        records = handoff.get("scratch_records") or [handoff["scratch"]]
        for record in records:
            if (
                    record["worker_id"] != self.worker_id
                    or record["boot_id"] != self.boot_id):
                continue
            verified = hash_private_scratch_file(
                record["root_path"],
                record["child_name"],
                file_name,
                record["root_device"],
                record["root_inode"],
                record["child_device"],
                record["child_inode"],
            )
            if (
                    verified["sha256"] != handoff["execution"]["handoff_sha256"]
                    or verified["size_bytes"]
                    != handoff["execution"]["handoff_size_bytes"]):
                raise ScratchPathIdentityError(
                    "handoff_content_mismatch",
                    "local scratch content differs from the durable handoff",
                )
            return os.path.join(
                record["root_path"], record["child_name"], file_name
            )
        return None

    def finish(
            self,
            execution_id,
            lease_token,
            outcome,
            error_code=None):
        """Finish a failed/cancelled execution and make its scratch reclaimable."""
        result = self.repository.finish_legacy_task_execution(
            execution_id,
            lease_token,
            outcome=outcome,
            error_code=error_code,
        )
        self.repository.mark_legacy_task_scratch_cleanup_pending(execution_id)
        return result

def current_legacy_task_scratch_session(repository):
    """Build a session from the stable per-host identity shared with the reaper."""
    worker_id = (
        settings.WORKFLOW_HOST_WORKER_ID
        or settings.ATTEMPT_CGROUP_V2_WORKER_ID
    )
    boot_id = read_boot_id()
    process_identity = read_process_identity(os.getpid())
    if boot_id == "unknown" or process_identity is None:
        raise RuntimeError(
            "legacy task scratch requires verifiable host and process identity"
        )
    return LegacyTaskScratchSession(
        repository,
        settings.WORKFLOW_LEGACY_TASK_SCRATCH_ROOT,
        worker_id,
        boot_id,
        process_identity,
    )

def source_reference_sha256(bucket_name, object_key, input_type):
    """Hash a canonical source locator for immutable execution binding.

    The caller may persist the locator only in the internal execution record;
    it must never be copied into Celery arguments, results or cache metadata.
    """
    if not all(isinstance(value, str) and value for value in (
            bucket_name, object_key, input_type)):
        raise ValueError("bucket, object key and input type are required")
    canonical = "\0".join((input_type, bucket_name, object_key)).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()

