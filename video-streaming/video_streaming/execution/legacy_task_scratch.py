"""Safe scratch lifecycle helpers for legacy Celery input tasks."""
import hashlib
import os
import re
import secrets
import time
from datetime import datetime, timezone

from celery.exceptions import Retry

from sqlalchemy.exc import SQLAlchemyError

from video_streaming import settings
from video_streaming.workflows.domain import (
    AttemptLeaseLost,
    IdempotencyConflict,
    StageAlreadyRunning,
)
from video_streaming.workflows.service import get_workflow_repository
from video_streaming.workflows.lease import LegacyTaskExecutionHeartbeat
from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    create_private_scratch_directory,
    hash_private_scratch_file,
    open_private_scratch_file,
    open_safe_scratch_root,
    read_boot_id,
    read_process_identity,
)


def legacy_task_consumer_task_id_digest(task_id):
    """Return a bounded opaque identity for a Celery task result."""
    if not isinstance(task_id, str) or not re.fullmatch(
            r"[A-Za-z0-9._:-]{1,255}", task_id):
        raise ValueError("Celery task ID is invalid")
    return hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:24]


class LegacyTaskScratchDownloadError(RuntimeError):
    """Raised when an input object cannot be safely materialized in scratch."""


class LegacyTaskConsumerAlreadyComplete(RuntimeError):
    """Raised when a duplicate delivery targets an already completed consumer."""


class LegacyTaskConsumerHandoff:
    """Process-local consumer lease; deliberately cannot cross a Celery boundary."""

    __slots__ = (
        "parent_execution_id",
        "consumer_key",
        "execution_id",
        "lease_token",
        "file_path",
        "heartbeat",
        "source_sha256",
        "source_size_bytes",
        "task_id",
        "_finished",
    )

    def __init__(
            self, parent_execution_id, consumer_key, execution_id,
            lease_token, file_path, heartbeat, source_sha256,
            source_size_bytes, task_id=None):
        self.parent_execution_id = parent_execution_id
        self.consumer_key = consumer_key
        self.execution_id = execution_id
        self.lease_token = lease_token
        self.file_path = file_path
        self.heartbeat = heartbeat
        self.source_sha256 = source_sha256
        self.source_size_bytes = source_size_bytes
        self.task_id = task_id
        self._finished = False

    def __reduce__(self):
        raise TypeError(
            "LegacyTaskConsumerHandoff is process-local and cannot be serialized"
        )

    def __repr__(self):
        return (
            "LegacyTaskConsumerHandoff(parent_execution_id={!r}, "
            "consumer_key={!r}, execution_id={!r}, lease_token=<redacted>)"
        ).format(
            self.parent_execution_id,
            self.consumer_key,
            self.execution_id,
        )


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
            if purpose != "output-processing" or complete_handoff:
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
            # Output-consumer acquisition owns the parent consumer transition;
            # it finalizes child and parent atomically after this reader stops.
            raise

    def acquire_consumer_handoff(
            self, parent_execution_id, consumer_key, s3_service,
            attempt_generation=0, lease_ttl_seconds=300, task_id=None):
        """Acquire a worker-owned, verified input copy for one pending consumer.

        Only the opaque parent execution and consumer key cross Celery. The
        source locator, lease capability, local path and heartbeat remain in
        this process. A worker on another host/boot re-fetches the immutable
        source object and verifies it against the parent's durable handoff.
        """
        if isinstance(attempt_generation, bool):
            raise ValueError("attempt_generation must be a non-negative integer")
        try:
            attempt_generation = int(attempt_generation)
        except (TypeError, ValueError):
            raise ValueError("attempt_generation must be a non-negative integer")
        if not 0 <= attempt_generation <= 2147483647:
            raise ValueError(
                "attempt_generation must be a bounded non-negative integer"
            )
        consumer_key = str(consumer_key or "").strip()
        consumer = self.repository.get_legacy_task_consumer(
            parent_execution_id, consumer_key
        )
        if consumer is None:
            raise LegacyTaskScratchDownloadError(
                "legacy input consumer is not registered"
            )
        if consumer["state"] == "COMPLETE":
            raise LegacyTaskConsumerAlreadyComplete(
                "legacy input consumer is already complete"
            )
        if (
                consumer["state"] != "PENDING"
                or consumer["execution_state"] != "HANDED_OFF"):
            raise LegacyTaskScratchDownloadError(
                "legacy input consumer is not eligible for acquisition"
            )

        parent_handoff = self.repository.get_legacy_task_handoff(
            parent_execution_id
        )
        if parent_handoff is None:
            raise LegacyTaskScratchDownloadError(
                "parent legacy input handoff is unavailable"
            )
        parent = parent_handoff["execution"]
        source_reference = self.repository.get_legacy_task_source_reference(
            parent_execution_id
        )
        if source_reference is None:
            raise LegacyTaskScratchDownloadError(
                "parent legacy input source reference is unavailable"
            )
        source_digest = parent["handoff_sha256"]
        source_size = parent["handoff_size_bytes"]
        if (
                not source_digest
                or source_size is None
                or source_reference["source_ref_sha256"]
                != parent["source_ref_sha256"]):
            raise LegacyTaskScratchDownloadError(
                "parent legacy input source identity is inconsistent"
            )

        consumer_digest = hashlib.sha256(
            consumer_key.encode("utf-8")
        ).hexdigest()[:36]
        task_id_digest = (
            legacy_task_consumer_task_id_digest(task_id)
            if task_id is not None else None
        )
        previous = self.repository.get_legacy_task_consumer_attempt(
            parent_execution_id, consumer_key
        )
        if previous is not None and previous["state"] in (
                "PENDING", "ACTIVE", "HANDED_OFF"):
            child = previous
        else:
            if previous is not None:
                attempt_generation = max(
                    attempt_generation,
                    int(previous.get("attempt_generation", 0)) + 1,
                )
            if attempt_generation > 2147483647:
                raise LegacyTaskScratchDownloadError(
                    "consumer retry generation limit was exhausted"
                )
            stage_key = "legacy-consumer:{}:{}:{}{}".format(
                parent_execution_id,
                consumer_digest,
                attempt_generation,
                ":" + task_id_digest if task_id_digest else "",
            )
            child = self.repository.create_legacy_task_execution(
                parent["job_id"],
                stage_key,
                "PROCESS_OUTPUT",
                parent["source_ref_sha256"],
                consumer_parent_id=parent_execution_id,
                consumer_key=consumer_key,
            )
        local_path = None
        if child["state"] == "HANDED_OFF":
            try:
                local_path = self.verify_handoff(
                    child["id"], source_reference["file_name"]
                )
            except ScratchPathIdentityError:
                local_path = None

        claim = self.repository.claim_legacy_task_execution(
            child["id"],
            self.worker_id,
            self.boot_id,
            self.process_identity,
            lease_ttl_seconds=lease_ttl_seconds,
        )
        heartbeat = LegacyTaskExecutionHeartbeat(
            self.repository,
            child["id"],
            claim["lease_token"],
            lease_ttl_seconds=lease_ttl_seconds,
        )
        heartbeat.start_background_renewal()
        if local_path is None:
            try:
                downloaded = self.download(
                    child["id"],
                    claim["lease_token"],
                    s3_service,
                    source_reference["bucket_name"],
                    source_reference["object_key"],
                    source_reference["file_name"],
                    source_size,
                    purpose="output-processing",
                    complete_handoff=False,
                    heartbeat=heartbeat,
                )
                if (
                        downloaded["sha256"] != source_digest
                        or downloaded["size_bytes"] != source_size):
                    raise LegacyTaskScratchDownloadError(
                        "re-fetched consumer input differs from immutable handoff"
                    )
                self.repository.record_legacy_task_handoff_content(
                    child["id"],
                    claim["lease_token"],
                    downloaded["sha256"],
                    downloaded["size_bytes"],
                )
                local_path = downloaded["file_path"]
            except Exception as exc:
                # Finish the child and parent consumer in one transaction. A
                # retryable failure leaves the parent consumer PENDING; a
                # terminal materialization failure closes it as FAILED.
                retryable = isinstance(
                    exc, (Retry, AttemptLeaseLost, StageAlreadyRunning)
                )
                try:
                    self.repository.finish_legacy_task_consumer_attempt(
                        parent_execution_id,
                        consumer_key,
                        child["id"],
                        claim["lease_token"],
                        "RETRYABLE" if retryable else "FAILED",
                        error_code=(
                            "consumer_input_materialization_retryable"
                            if retryable
                            else "consumer_input_materialization_failed"
                        ),
                    )
                finally:
                    heartbeat.stop_background_renewal()
                raise
        heartbeat.assert_owned()
        return LegacyTaskConsumerHandoff(
            parent_execution_id,
            consumer_key,
            child["id"],
            claim["lease_token"],
            local_path,
            heartbeat,
            source_digest,
            source_size,
            task_id,
        )

    def finish_consumer_handoff(
            self, handoff, outcome, error_code=None):
        """Atomically finish one consumer after its worker stopped reading input."""
        if not isinstance(handoff, LegacyTaskConsumerHandoff):
            raise TypeError("a process-local consumer handoff is required")
        outcome = str(outcome or "").strip().upper()
        if outcome not in (
                "COMPLETE", "PROCESSING_COMPLETE", "FAILED", "CANCELLED", "RETRYABLE"
        ):
            raise ValueError("unsupported legacy input consumer outcome")
        if handoff._finished:
            consumer = self.repository.get_legacy_task_consumer(
                handoff.parent_execution_id, handoff.consumer_key
            )
            expected_state = (
                "PENDING"
                if outcome in ("RETRYABLE", "PROCESSING_COMPLETE")
                else outcome
            )
            if consumer is not None and consumer["state"] == expected_state:
                return consumer
            raise LegacyTaskScratchDownloadError(
                "legacy input consumer handoff was finalized with another outcome"
            )
        if outcome in ("COMPLETE", "PROCESSING_COMPLETE") and handoff.task_id:
            consumer = self.repository.get_legacy_task_consumer(
                handoff.parent_execution_id, handoff.consumer_key
            )
            attempt = self.repository.get_legacy_task_consumer_attempt(
                handoff.parent_execution_id, handoff.consumer_key
            )
            task_identity_matches = (
                attempt is not None
                and attempt.get("stage_key", "").endswith(
                    ":" + legacy_task_consumer_task_id_digest(handoff.task_id)
                )
            )
            if (
                    consumer is not None
                    and consumer["state"] == "COMPLETE"
                    and task_identity_matches):
                handoff._finished = True
                handoff.heartbeat.stop_background_renewal()
                return consumer
            if (
                    outcome == "PROCESSING_COMPLETE"
                    and consumer is not None
                    and consumer["state"] == "PENDING"
                    and attempt is not None
                    and attempt.get("state") == "COMPLETE"
                    and task_identity_matches):
                handoff._finished = True
                handoff.heartbeat.stop_background_renewal()
                return consumer
        result_record = None
        if outcome in ("COMPLETE", "PROCESSING_COMPLETE") and handoff.task_id:
            result_record = self.repository.get_legacy_task_consumer_result(
                handoff.task_id
            )
            if result_record is None:
                handoff.heartbeat.stop_background_renewal()
                raise LegacyTaskScratchDownloadError(
                    "consumer completion requires a durable prepared task result"
                )
        handoff.heartbeat.assert_owned()
        if error_code is not None:
            error_code = str(error_code).strip().lower()
            if not re.fullmatch(r"[a-z0-9._-]{1,64}", error_code):
                error_code = "consumer_task_failed"
        consumer = self.repository.finish_legacy_task_consumer_attempt(
            handoff.parent_execution_id,
            handoff.consumer_key,
            handoff.execution_id,
            handoff.lease_token,
            outcome,
            error_code=error_code,
            task_id=handoff.task_id,
            result_sha256=(
                result_record["result_sha256"] if result_record else None
            ),
        )
        handoff._finished = True
        handoff.heartbeat.stop_background_renewal()
        return consumer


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

class LegacyTaskConsumerHandoffMixin:
    """Acquire input ownership inside a worker and finish only after task execution.

    Only execution IDs and stable consumer keys travel through Celery. Local
    paths, leases, and heartbeats are injected after chain results are merged.
    """

    legacy_input_consumer_bindings = ()

    def _has_legacy_consumer_metadata(self, kwargs):
        kwargs = kwargs or {}
        for execution_arg, consumer_arg, _path_arg in (
                self.legacy_input_consumer_bindings or ()):
            if (
                    kwargs.get(execution_arg) is not None
                    or kwargs.get(consumer_arg) is not None):
                return True
        return False

    def __call__(self, *args, **kwargs):
        bindings = tuple(self.legacy_input_consumer_bindings or ())
        if not bindings:
            return super().__call__(*args, **kwargs)
        if (
                not settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                and not self._has_legacy_consumer_metadata(kwargs)):
            return super().__call__(*args, **kwargs)

        kwargs = dict(kwargs)
        repository = get_workflow_repository()
        session = current_legacy_task_scratch_session(repository)
        task_id = getattr(self.request, "id", None)
        retries = int(getattr(self.request, "retries", 0) or 0)
        request_id = kwargs.get("request_id")
        output_id = kwargs.get("output_id")

        result_record = None
        task_result = {}
        if task_id:
            try:
                result_record = repository.get_legacy_task_consumer_result(
                    task_id
                )
            except Exception as exc:
                raise self.retry(
                    exc=exc,
                    countdown=min(300, 5 * (2 ** min(retries, 6))),
                    max_retries=1000,
                )
            if result_record is None:
                try:
                    task_result = self.backend.get_task_meta(task_id) or {}
                except Exception:
                    task_result = {}
                if task_result.get("status") == "SUCCESS":
                    try:
                        recovered_bindings = []
                        task_digest = legacy_task_consumer_task_id_digest(
                            task_id
                        )
                        for execution_arg, consumer_arg, _path_arg in bindings:
                            execution_id = kwargs.get(execution_arg)
                            consumer_key = kwargs.get(consumer_arg)
                            if execution_id is None and consumer_key is None:
                                continue
                            if not execution_id or not consumer_key:
                                raise LegacyTaskScratchDownloadError(
                                    "both legacy execution ID and consumer key are required"
                                )
                            consumer = repository.get_legacy_task_consumer(
                                execution_id, consumer_key
                            )
                            attempt = repository.get_legacy_task_consumer_attempt(
                                execution_id, consumer_key
                            )
                            if (
                                    consumer is None
                                    or attempt is None
                                    or not attempt.get("stage_key", "").endswith(
                                        ":" + task_digest
                                    )
                                    or consumer["state"] not in (
                                        "PENDING", "COMPLETE"
                                    )
                                    or attempt.get("state") not in (
                                        "FAILED", "COMPLETE", "ACTIVE"
                                    )):
                                raise IdempotencyConflict(
                                    "Celery SUCCESS cannot be rebound to another consumer attempt"
                                )
                            recovered_bindings.append({
                                "parent_execution_id": execution_id,
                                "consumer_key": consumer_key,
                                "child_execution_id": attempt["id"],
                            })
                        result_record = (
                            repository.store_legacy_task_consumer_result(
                                task_id,
                                task_result.get("result"),
                                consumer_bindings=recovered_bindings,
                            )
                        )
                    except Exception as exc:
                        raise self.retry(
                            exc=exc,
                            countdown=min(300, 5 * (2 ** min(retries, 6))),
                            max_retries=1000,
                        )

        if result_record is not None:
            try:
                task_digest = legacy_task_consumer_task_id_digest(task_id)
                for execution_arg, consumer_arg, _path_arg in bindings:
                    execution_id = kwargs.pop(execution_arg, None)
                    consumer_key = kwargs.pop(consumer_arg, None)
                    if execution_id is None and consumer_key is None:
                        continue
                    if not execution_id or not consumer_key:
                        raise LegacyTaskScratchDownloadError(
                            "both legacy execution ID and consumer key are required"
                        )
                    consumer = repository.get_legacy_task_consumer(
                        execution_id, consumer_key
                    )
                    attempt = repository.get_legacy_task_consumer_attempt(
                        execution_id, consumer_key
                    )
                    if (
                            consumer is None
                            or attempt is None
                            or not attempt.get("stage_key", "").endswith(
                                ":" + task_digest
                            )
                            or consumer["state"] not in ("PENDING", "COMPLETE")):
                        raise LegacyTaskConsumerAlreadyComplete(
                            "prepared task result is not bound to this consumer attempt"
                        )
                    if (
                            consumer["state"] == "PENDING"
                            and attempt.get("state") == "ACTIVE"):
                        try:
                            replay_handoff = session.acquire_consumer_handoff(
                                execution_id,
                                consumer_key,
                                self.s3_service,
                                attempt_generation=retries,
                                task_id=task_id,
                            )
                            session.finish_consumer_handoff(
                                replay_handoff, "PROCESSING_COMPLETE"
                            )
                        except (AttemptLeaseLost, StageAlreadyRunning) as exc:
                            raise self.retry(
                                exc=exc,
                                countdown=min(300, 5 * (2 ** min(retries, 6))),
                                max_retries=1000,
                            )
                    elif (
                            consumer["state"] == "PENDING"
                            and attempt.get("state") not in ("FAILED", "COMPLETE")):
                        raise LegacyTaskScratchDownloadError(
                            "prepared result is not bound to a terminal child attempt"
                        )
                if task_result.get("status") == "SUCCESS":
                    self._finalize_prepared_legacy_consumer_result(
                        repository, task_id, result_record
                    )
                return result_record["result"]
            except (
                    Retry,
                    LegacyTaskConsumerAlreadyComplete,
                    IdempotencyConflict,
                    AttemptLeaseLost,
                    StageAlreadyRunning,
                    ValueError):
                raise
            except Exception as exc:
                raise self.retry(
                    exc=exc,
                    countdown=min(300, 5 * (2 ** min(retries, 6))),
                    max_retries=1000,
                )

        handoffs = []
        current_execution_id = None
        current_consumer_key = None
        try:
            for execution_arg, consumer_arg, path_arg in bindings:
                execution_id = kwargs.pop(execution_arg, None)
                consumer_key = kwargs.pop(consumer_arg, None)
                if execution_id is None and consumer_key is None:
                    continue
                if not execution_id or not consumer_key:
                    raise LegacyTaskScratchDownloadError(
                        "both legacy execution ID and consumer key are required"
                    )

                consumer = repository.get_legacy_task_consumer(
                    execution_id, consumer_key
                )
                if consumer is None:
                    raise LegacyTaskScratchDownloadError(
                        "legacy input consumer is not registered"
                    )
                if consumer["state"] == "COMPLETE":
                    raise LegacyTaskConsumerAlreadyComplete(
                        "completed consumer has no prepared result to replay"
                    )

                current_execution_id = execution_id
                current_consumer_key = consumer_key
                handoff = session.acquire_consumer_handoff(
                    execution_id,
                    consumer_key,
                    self.s3_service,
                    attempt_generation=retries,
                    task_id=task_id,
                )
                handoffs.append(handoff)
                kwargs[path_arg] = handoff.file_path

            result = super().__call__(*args, **kwargs)
        except Exception as exc:
            outcome = self._legacy_consumer_outcome(
                exc, request_id, output_id
            )
            if (
                    outcome == "RETRYABLE"
                    and isinstance(
                        exc, (Retry, AttemptLeaseLost, StageAlreadyRunning)
                    )
                    and retries >= settings.TASK_RETRY_FFMPEG_COMMAND_MAX):
                outcome = "FAILED"
            finalization_error = None
            try:
                self._finish_legacy_consumer_handoffs(
                    session, handoffs, outcome
                )
            except Exception as finish_error:
                finalization_error = finish_error
                self.logger.exception(
                    "Legacy consumer finalization did not commit; ownership remains recoverable",
                    extra={
                        "request_id": request_id,
                        "output_id": output_id,
                        "outcome": outcome,
                    },
                )
            if (
                    isinstance(exc, (AttemptLeaseLost, StageAlreadyRunning))
                    and retries < settings.TASK_RETRY_FFMPEG_COMMAND_MAX):
                retry_delay = 2
                if current_execution_id and current_consumer_key:
                    try:
                        active_attempt = (
                            repository.get_legacy_task_consumer_attempt(
                                current_execution_id, current_consumer_key
                            )
                        )
                        lease_expires_at = (
                            active_attempt.get("lease_expires_at")
                            if active_attempt else None
                        )
                        if lease_expires_at is not None:
                            retry_delay = max(
                                2,
                                min(
                                    300,
                                    int(
                                        (lease_expires_at - datetime.now(timezone.utc)).total_seconds()
                                    ) + 1,
                                ),
                            )
                    except Exception:
                        retry_delay = 5
                raise self.retry(
                    exc=exc,
                    countdown=retry_delay,
                    max_retries=settings.TASK_RETRY_FFMPEG_COMMAND_MAX,
                )
            if finalization_error is not None and not isinstance(exc, Retry):
                raise self.retry(
                    exc=finalization_error,
                    countdown=min(300, 5 * (2 ** min(retries, 6))),
                    max_retries=1000,
                )
            raise

        if handoffs:
            if task_id:
                try:
                    result_record = self._store_legacy_consumer_result(
                        repository, task_id, result, handoffs
                    )
                except Exception as exc:
                    outcome = (
                        "RETRYABLE" if isinstance(exc, SQLAlchemyError)
                        else "FAILED"
                    )
                    try:
                        self._finish_legacy_consumer_handoffs(
                            session, handoffs, outcome
                        )
                    except Exception as finish_error:
                        self.logger.exception(
                            "Unable to finalize consumer after prepared-result persistence failed",
                            extra={
                                "request_id": request_id,
                                "output_id": output_id,
                                "outcome": outcome,
                            },
                        )
                        raise self.retry(
                            exc=finish_error,
                            countdown=min(300, 5 * (2 ** min(retries, 6))),
                            max_retries=1000,
                        )
                    if outcome == "RETRYABLE":
                        raise self.retry(
                            exc=exc,
                            countdown=min(300, 5 * (2 ** min(retries, 6))),
                            max_retries=1000,
                        )
                    raise
                try:
                    self._finish_legacy_consumer_handoffs(
                        session, handoffs, "PROCESSING_COMPLETE"
                    )
                except (
                        IdempotencyConflict,
                        LegacyTaskConsumerAlreadyComplete,
                        ValueError,
                        LegacyTaskScratchDownloadError):
                    raise
                except Exception as exc:
                    raise self.retry(
                        exc=exc,
                        countdown=min(300, 5 * (2 ** min(retries, 6))),
                        max_retries=1000,
                    )
            else:
                self._finish_legacy_consumer_handoffs(
                    session, handoffs, "COMPLETE"
                )
        return result

    def _store_legacy_consumer_result(
            self, repository, task_id, result, handoffs):
        bindings = [
            {
                "parent_execution_id": handoff.parent_execution_id,
                "consumer_key": handoff.consumer_key,
                "child_execution_id": handoff.execution_id,
            }
            for handoff in handoffs
        ]
        last_error = None
        for attempt in range(3):
            try:
                return repository.store_legacy_task_consumer_result(
                    task_id, result, consumer_bindings=bindings
                )
            except SQLAlchemyError as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.2 * (attempt + 1))
        raise last_error

    def _finalize_prepared_legacy_consumer_result(
            self, repository, task_id, result_record):
        for binding in result_record.get("consumer_bindings") or ():
            repository.finish_legacy_task_consumer_attempt(
                binding["parent_execution_id"],
                binding["consumer_key"],
                binding["child_execution_id"],
                None,
                "COMPLETE",
                task_id=task_id,
                result_sha256=result_record["result_sha256"],
            )
        repository.delete_legacy_task_consumer_result(
            task_id, result_sha256=result_record["result_sha256"]
        )

    def on_success(self, retval, task_id, args, kwargs):
        return super().on_success(retval, task_id, args, kwargs)

    def after_return(self, status, retval, task_id, args, kwargs, einfo):
        if (
                status == "SUCCESS"
                and self.legacy_input_consumer_bindings
                and (
                    settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                    or self._has_legacy_consumer_metadata(kwargs)
                )
        ):
            try:
                task_result = self.backend.get_task_meta(task_id) or {}
                if task_result.get("status") == "SUCCESS":
                    repository = get_workflow_repository()
                    result_record = repository.get_legacy_task_consumer_result(
                        task_id
                    )
                    if result_record is not None:
                        self._finalize_prepared_legacy_consumer_result(
                            repository, task_id, result_record
                        )
            except Exception as exc:
                self.logger.exception(
                    "Unable to finalize successful legacy consumer replay result",
                    extra={"task_id": task_id},
                )
                retries = int(getattr(self.request, "retries", 0) or 0)
                raise self.retry(
                    exc=exc,
                    countdown=min(300, 5 * (2 ** min(retries, 6))),
                    max_retries=1000,
                )
        return super().after_return(
            status, retval, task_id, args, kwargs, einfo
        )

    def _legacy_consumer_outcome(self, exc, request_id, output_id):
        if (
                self.is_forced_to_stop(request_id)
                or self.is_output_forced_to_stop(request_id, output_id)):
            return "CANCELLED"
        if isinstance(exc, (Retry, AttemptLeaseLost, StageAlreadyRunning)):
            return "RETRYABLE"
        return "FAILED"

    def _finish_legacy_consumer_handoffs(self, session, handoffs, outcome):
        error_codes = {
            "RETRYABLE": "consumer_task_retryable",
            "FAILED": "consumer_task_failed",
        }
        finalization_error = None
        for handoff in reversed(handoffs):
            try:
                for attempt in range(3):
                    try:
                        error_code = error_codes.get(outcome)
                        if error_code is None:
                            session.finish_consumer_handoff(
                                handoff, outcome
                            )
                        else:
                            session.finish_consumer_handoff(
                                handoff,
                                outcome,
                                error_code=error_code,
                            )
                        break
                    except SQLAlchemyError:
                        if attempt == 2:
                            raise
                        time.sleep(0.2 * (2 ** attempt))
            except Exception as exc:
                handoff.heartbeat.stop_background_renewal()
                self.logger.exception(
                    "Unable to finalize legacy input consumer handoff",
                    extra={
                        "parent_execution_id": handoff.parent_execution_id,
                        "consumer_key": handoff.consumer_key,
                        "consumer_execution_id": handoff.execution_id,
                        "outcome": outcome,
                    },
                )
                if finalization_error is None:
                    finalization_error = exc
        if finalization_error is not None:
            raise finalization_error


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

