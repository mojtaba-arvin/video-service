import os
from abc import ABC
from video_streaming.core.services import S3Service
from video_streaming.execution.legacy_task_scratch import (
    LegacyTaskScratchDownloadError,
    current_legacy_task_scratch_session,
    source_reference_sha256,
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
                   input_type: str = InputType.VIDEO_INPUT
                   ) -> dict:
    """download video to local input path

        one of video_details or watermark_details is required according
        to input_type

    Args:
        self:
        *args:
        request_id:
        s3_input_key:
        s3_input_bucket:
        input_number: input_number is using in redis key, to save progress of
            every input also, it's using to create different path
            for inputs
        video_details:
        watermark_details:
        input_type:

    Returns:

    """

    self.check_download_requirements(
        request_id=request_id,
        input_number=input_number,
        video_details=video_details,
        watermark_details=watermark_details,
        input_type=input_type,
        s3_input_key=s3_input_key,
        s3_input_bucket=s3_input_bucket)

    if self.is_forced_to_stop(request_id):
        raise self.raise_revoke(request_id)

    # save primary status using request_id
    self.save_primary_status(
        self.primary_status.INPUTS_DOWNLOADING,
        request_id)

    # save input status using input_number and request_id
    self.save_input_status(
        self.input_status.PREPARATION_DOWNLOAD,
        input_number,
        request_id
    )

    object_details = video_details if \
        input_type == InputType.VIDEO_INPUT \
        else watermark_details

    if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
        object_size = S3Service.get_object_size(object_details)
        if object_size is None or int(object_size) <= 0:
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

        repository = get_workflow_repository()
        session = current_legacy_task_scratch_session(repository)
        stage_key = "legacy-input:{}:{}:download:{}".format(
            input_type, input_number, getattr(self.request, "retries", 0)
        )
        execution = repository.create_legacy_task_execution(
            request_id,
            stage_key,
            "DOWNLOAD_INPUT",
            source_reference_sha256(
                s3_input_bucket, s3_input_key, input_type
            ),
        )
        execution_id = execution["id"]
        claim = repository.claim_legacy_task_execution(
            execution_id,
            session.worker_id,
            session.boot_id,
            session.process_identity,
            lease_ttl_seconds=300,
        )
        file_name = s3_input_key.rpartition("/")[2]
        repository.set_legacy_task_source_reference(
            execution_id,
            claim["lease_token"],
            s3_input_bucket,
            s3_input_key,
            file_name,
            input_type,
        )
        heartbeat = LegacyTaskExecutionHeartbeat(
            repository,
            execution_id,
            claim["lease_token"],
            lease_ttl_seconds=300,
            renew_interval_seconds=100,
        )
        progress = S3DownloadCallback(
            object_size,
            task=self,
            task_id=str(self.request.id),
            input_number=input_number,
            request_id=request_id,
        ).progress
        try:
            result = session.download(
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

        self.save_input_status(
            self.input_status.DOWNLOADING_FINISHED,
            input_number,
            request_id,
        )
        self.incr_ready_inputs(request_id)
        return {
            input_type + "_path": result["file_path"],
            (
                "legacy_video_execution_id"
                if input_type == InputType.VIDEO_INPUT
                else "legacy_watermark_execution_id"
            ): execution_id,
        }

    # generate input_path
    input_path = self.generate_input_path(
        s3_input_key,
        request_id,
        input_number)

    downloaded = os.path.exists(input_path)
    if not downloaded:
        downloaded_successfully = self.download_video(
            input_path,
            object_details,
            s3_input_key,
            s3_input_bucket,
            input_number,
            request_id)

        # downloaded_successfully is False when the input is 404 or 403
        if not downloaded_successfully:
            # set primary status
            self.save_primary_status(
                self.primary_status.FAILED,
                request_id
            )
            # set input status
            self.save_input_status(
                self.input_status.INPUT_FAILED,
                input_number,
                request_id
            )
            # set stop reason
            self.save_job_stop_reason(
                self.stop_reason.INPUT_VIDEO_ON_S3_IS_404_OR_403,
                request_id
            )
            # ignore task
            raise self.raise_ignore(
                message=self.error_messages.INPUT_VIDEO_404_OR_403,
                request_kwargs=self.request.kwargs)

    # save input status using input_number and request_id
    self.save_input_status(self.input_status.DOWNLOADING_FINISHED,
                           input_number,
                           request_id)

    self.incr_ready_inputs(request_id)

    # pass result to next task as video path or watermark path
    return {input_type + "_path": input_path}
