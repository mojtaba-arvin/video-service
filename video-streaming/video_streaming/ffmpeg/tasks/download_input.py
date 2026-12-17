import os
from abc import ABC
from video_streaming.core.services import S3Service
from video_streaming.execution.legacy_task_scratch import (
    LegacyTaskScratchDownloadError,
    current_legacy_task_scratch_session,
)
from video_streaming.ffmpeg.utils import S3DownloadCallback
from video_streaming.workflows.lease import LegacyTaskExecutionHeartbeat
from video_streaming.workflows.service import get_workflow_repository
from video_streaming import settings
from video_streaming.celery import celery_app
from video_streaming.core.tasks import ChordCallbackMixin
from video_streaming.ffmpeg.constants import TASK_DECORATOR_KWARGS, \
    InputType
from .base import BaseStreamingTask
from .mixins import DownloadInputMixin


class DownloadInputTask(
        ChordCallbackMixin,
        DownloadInputMixin,
        BaseStreamingTask,
        ABC
        ):

    # rewrite BaseInputMixin.save_failed
    def save_failed(self, request_id, input_number):
        super().save_failed(request_id, input_number)
        # stop reason will only be set if there is no reason before.
        # set common reason for the task after many retries or etc.
        self.save_job_stop_reason(
            self.stop_reason.DOWNLOADING_FAILED,
            request_id
        )


@celery_app.task(name="download_input",
                 base=DownloadInputTask,
                 **TASK_DECORATOR_KWARGS)
def download_input(self,
                   *args,
                   request_id: str = None,
                   s3_input_key: str = None,
                   s3_input_bucket: str = settings.S3_DEFAULT_INPUT_BUCKET_NAME,
                   input_number: int = None,
                   video_details: dict = None,
                   watermark_details: dict = None,
                   input_type: str = InputType.VIDEO_INPUT,
                   legacy_video_execution_id: str = None,
                   legacy_watermark_execution_id: str = None
                   ) -> dict:
    """Download an input to worker-local scratch or the legacy path."""
    input_execution_id = None
    source_reference = None
    repository = None
    original_execution = None
    if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
        if s3_input_key is not None:
            raise ValueError("raw source keys are not accepted in scratch mode")
        input_execution_id = (
            legacy_video_execution_id
            if input_type == InputType.VIDEO_INPUT
            else legacy_watermark_execution_id
        )
        if not input_execution_id:
            raise RuntimeError(
                "durable legacy input execution identifier is missing"
            )
        repository = get_workflow_repository()
        original_execution = repository.get_legacy_task_execution(
            input_execution_id
        )
        if original_execution["state"] == "HANDED_OFF":
            return {
                (
                    "legacy_video_execution_id"
                    if input_type == InputType.VIDEO_INPUT
                    else "legacy_watermark_execution_id"
                ): input_execution_id,
            }
        if original_execution["state"] == "ACTIVE":
            raise RuntimeError(
                "legacy input execution is still owned by an active worker"
            )
        if original_execution["state"] not in ("PENDING", "FAILED"):
            raise RuntimeError(
                "legacy input execution is not eligible for download"
            )
        retries = int(getattr(self.request, "retries", 0) or 0)
        execution_id = input_execution_id
        if retries > 0 or original_execution["state"] == "FAILED":
            task_id = str(getattr(self.request, "id", None) or request_id)
            stage_key = "legacy-input:{}:{}:download-retry:{}:{}".format(
                input_type, input_number, task_id, retries
            )
            source_reference = repository.get_legacy_task_source_reference(
                input_execution_id,
                allow_pending=True,
                allow_failed=True,
            )
            execution = repository.get_legacy_task_execution_by_stage(
                request_id, stage_key
            )
            if execution is None:
                if source_reference is None:
                    raise RuntimeError(
                        "durable legacy input source reference is unavailable"
                    )
                execution = repository.create_legacy_task_execution(
                    request_id,
                    stage_key,
                    "DOWNLOAD_INPUT",
                    original_execution["source_ref_sha256"],
                    source_reference=source_reference,
                )
            execution_id = execution["id"]
            if execution["state"] == "HANDED_OFF":
                return {
                    (
                        "legacy_video_execution_id"
                        if input_type == InputType.VIDEO_INPUT
                        else "legacy_watermark_execution_id"
                    ): execution_id,
                }
            if execution["state"] not in ("PENDING", "ACTIVE"):
                raise RuntimeError(
                    "deterministic retry execution is not eligible for download"
                )
            if source_reference is None:
                source_reference = repository.get_legacy_task_source_reference(
                    execution_id,
                    allow_pending=True,
                    allow_failed=True,
                )
        else:
            source_reference = repository.get_legacy_task_source_reference(
                input_execution_id,
                allow_pending=True,
                allow_failed=True,
            )
        if source_reference is None:
            raise RuntimeError(
                "durable legacy input source reference is unavailable"
            )
        s3_input_key = source_reference["object_key"]
        s3_input_bucket = source_reference["bucket_name"]

    self.check_download_requirements(
        request_id=request_id,
        input_number=input_number,
        video_details=video_details,
        watermark_details=watermark_details,
        input_type=input_type,
        s3_input_key=s3_input_key,
        s3_input_bucket=s3_input_bucket,
    )

    if (
            self.is_forced_to_stop(request_id)
            and not settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED):
        raise self.raise_revoke(request_id)

    self.save_primary_status(
        self.primary_status.INPUTS_DOWNLOADING,
        request_id,
    )
    self.save_input_status(
        self.input_status.PREPARATION_DOWNLOAD,
        input_number,
        request_id,
    )

    object_details = (
        video_details
        if input_type == InputType.VIDEO_INPUT
        else watermark_details
    )

    if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
        session = current_legacy_task_scratch_session(repository)
        claim = repository.claim_legacy_task_execution(
            execution_id,
            session.worker_id,
            session.boot_id,
            session.process_identity,
            lease_ttl_seconds=300,
        )
        heartbeat = LegacyTaskExecutionHeartbeat(
            repository,
            execution_id,
            claim["lease_token"],
            lease_ttl_seconds=300,
            renew_interval_seconds=100,
        )

        if self.is_forced_to_stop(request_id):
            session.finish(
                execution_id,
                claim["lease_token"],
                outcome="CANCELLED",
            )
            if execution_id != input_execution_id:
                try:
                    repository.clear_legacy_task_source_reference(
                        input_execution_id
                    )
                except Exception:
                    pass
            raise self.raise_revoke(request_id)

        object_size = S3Service.get_object_size(object_details)
        if object_size is None or int(object_size) <= 0:
            session.finish(
                execution_id,
                claim["lease_token"],
                outcome="FAILED",
                error_code="source_object_missing",
            )
            try:
                repository.clear_legacy_task_source_reference(execution_id)
            except Exception:
                pass
            if execution_id != input_execution_id:
                try:
                    repository.clear_legacy_task_source_reference(
                        input_execution_id
                    )
                except Exception:
                    pass
            self.save_primary_status(self.primary_status.FAILED, request_id)
            self.save_input_status(
                self.input_status.INPUT_FAILED, input_number, request_id
            )
            self.save_job_stop_reason(
                self.stop_reason.INPUT_VIDEO_ON_S3_IS_404_OR_403,
                request_id,
            )
            raise self.raise_ignore(
                message=self.error_messages.INPUT_VIDEO_404_OR_403,
                request_kwargs=self.request.kwargs,
            )

        file_name = source_reference["file_name"]
        progress = S3DownloadCallback(
            object_size,
            task=self,
            task_id=str(self.request.id),
            input_number=input_number,
            request_id=request_id,
        ).progress
        try:
            session.download(
                execution_id,
                claim["lease_token"],
                self.s3_service,
                s3_input_bucket,
                s3_input_key,
                file_name,
                object_size,
                callback=progress,
                heartbeat=heartbeat,
            )
        except LegacyTaskScratchDownloadError:
            try:
                repository.clear_legacy_task_source_reference(execution_id)
            except Exception:
                pass
            if execution_id != input_execution_id:
                try:
                    repository.clear_legacy_task_source_reference(
                        input_execution_id
                    )
                except Exception:
                    pass
            self.save_primary_status(self.primary_status.FAILED, request_id)
            self.save_input_status(
                self.input_status.INPUT_FAILED, input_number, request_id
            )
            self.save_job_stop_reason(
                self.stop_reason.INPUT_VIDEO_ON_S3_IS_404_OR_403,
                request_id,
            )
            raise self.raise_ignore(
                message=self.error_messages.INPUT_VIDEO_404_OR_403,
                request_kwargs=self.request.kwargs,
            )
        except Exception as exc:
            retryable = isinstance(exc, S3Service.RETRY_FOR)
            if execution_id != input_execution_id:
                try:
                    repository.clear_legacy_task_source_reference(
                        execution_id
                    )
                except Exception:
                    pass
            if not retryable:
                try:
                    repository.clear_legacy_task_source_reference(
                        input_execution_id
                    )
                except Exception:
                    pass
            raise

        if execution_id != input_execution_id:
            repository.clear_legacy_task_source_reference(input_execution_id)

        self.save_input_status(
            self.input_status.DOWNLOADING_FINISHED,
            input_number,
            request_id,
        )
        self.incr_ready_inputs(request_id)
        return {
            (
                "legacy_video_execution_id"
                if input_type == InputType.VIDEO_INPUT
                else "legacy_watermark_execution_id"
            ): execution_id,
        }

    input_path = self.generate_input_path(
        s3_input_key,
        request_id,
        input_number,
    )
    downloaded = os.path.exists(input_path)
    if not downloaded:
        downloaded_successfully = self.download_video(
            input_path,
            object_details,
            s3_input_key,
            s3_input_bucket,
            input_number,
            request_id,
        )
        if not downloaded_successfully:
            self.save_primary_status(
                self.primary_status.FAILED,
                request_id,
            )
            self.save_input_status(
                self.input_status.INPUT_FAILED,
                input_number,
                request_id,
            )
            self.save_job_stop_reason(
                self.stop_reason.INPUT_VIDEO_ON_S3_IS_404_OR_403,
                request_id,
            )
            raise self.raise_ignore(
                message=self.error_messages.INPUT_VIDEO_404_OR_403,
                request_kwargs=self.request.kwargs,
            )

    self.save_input_status(
        self.input_status.DOWNLOADING_FINISHED,
        input_number,
        request_id,
    )
    self.incr_ready_inputs(request_id)
    return {input_type + "_path": input_path}
