from abc import ABC
from video_streaming import settings
from video_streaming.execution.legacy_task_scratch import (
    current_legacy_task_scratch_session,
    source_reference_sha256,
)
from video_streaming.scratch_paths import ScratchPathIdentityError
from video_streaming.workflows.lease import LegacyTaskExecutionHeartbeat
from video_streaming.workflows.service import get_workflow_repository
from video_streaming.celery import celery_app
from video_streaming.core.constants import CacheKeysTemplates
from video_streaming.core.tasks import ChainCallbackMixin
from video_streaming.ffmpeg.constants import TASK_DECORATOR_KWARGS, \
    InputType
from .base import BaseStreamingTask
from .mixins import AnalyzeInputMixin


class AnalyzeInputTask(
        ChainCallbackMixin,
        AnalyzeInputMixin,
        BaseStreamingTask,
        ABC
        ):

    # rewrite BaseInputMixin.save_failed
    def save_failed(self, request_id, input_number):
        super().save_failed(request_id, input_number)
        # stop reason will only be set if there is no reason before.
        # set common reason for the task after many retries or etc.
        self.save_job_stop_reason(
            self.stop_reason.FAILED_ANALYZE_INPUT,
            request_id
        )


@celery_app.task(name="analyze_input",
                 base=AnalyzeInputTask,
                 **TASK_DECORATOR_KWARGS)
def analyze_input(self,
                  *args,
                  video_path: str = None,
                  watermark_path: str = None,
                  request_id: str = None,
                  input_number: int = None,
                  input_type: str = InputType.VIDEO_INPUT,
                  legacy_execution_id: str = None,
                  legacy_source_key: str = None,
                  legacy_source_bucket: str = None,
                  legacy_file_name: str = None,
                  legacy_handoff_sha256: str = None,
                  legacy_handoff_size_bytes: int = None,
                  legacy_input_type: str = None
                  ) -> dict:
    """analyze input with ffprobe/.. to save input information on the cache

    one of video_details or watermark_details is required according
    to input_type

    Args:
        self ():
        *args ():
        video_path (): the local path of downloaded video
        watermark_path (): the local path of downloaded watermark
        request_id ():
        input_number ():
        input_type ():

    Returns:

    """

    self.check_analyze_requirements(
        request_id=request_id,
        input_number=input_number,
        video_path=video_path,
        watermark_path=watermark_path,
        input_type=input_type)

    if self.is_forced_to_stop(request_id):
        raise self.raise_revoke(request_id)

    # save input status using input_number and request_id
    self.save_input_status(
        self.input_status.ANALYZING,
        input_number,
        request_id
    )

    if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
        if (
                not legacy_execution_id
                or not legacy_source_key
                or not legacy_source_bucket
                or not legacy_file_name
                or legacy_input_type != input_type):
            raise RuntimeError(
                "durable legacy input handoff metadata is incomplete"
            )

        repository = get_workflow_repository()
        session = current_legacy_task_scratch_session(repository)
        execution_id = legacy_execution_id
        handoff_path = None
        handoff_digest = legacy_handoff_sha256
        handoff_size = legacy_handoff_size_bytes
        if getattr(self.request, "retries", 0) == 0:
            handoff = repository.get_legacy_task_handoff(execution_id)
            if handoff is None:
                raise RuntimeError(
                    "durable legacy input handoff disappeared"
                )
            handoff_digest = handoff["execution"]["handoff_sha256"]
            handoff_size = handoff["execution"]["handoff_size_bytes"]
            try:
                handoff_path = session.verify_handoff(
                    execution_id, legacy_file_name
                )
            except ScratchPathIdentityError:
                # A foreign or unverifiable path is never used; re-fetch below.
                handoff_path = None
        else:
            if not handoff_digest or handoff_size is None:
                raise RuntimeError(
                    "retry is missing the immutable input content identity"
                )
            execution = repository.create_legacy_task_execution(
                request_id,
                "legacy-input:{}:{}:analysis-retry:{}".format(
                    input_type, input_number, self.request.retries
                ),
                "DOWNLOAD_INPUT",
                source_reference_sha256(
                    legacy_source_bucket, legacy_source_key, input_type
                ),
            )
            execution_id = execution["id"]
            handoff_path = None
            handoff_digest = None
            handoff_size = None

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
        try:
            if self.is_forced_to_stop(request_id):
                session.finish(
                    execution_id,
                    claim["lease_token"],
                    outcome="CANCELLED",
                )
                raise self.raise_revoke(request_id)

            if handoff_path is None:
                object_details = self.s3_service.head(
                    legacy_source_key,
                    bucket_name=legacy_source_bucket,
                )
                object_size = self.s3_service.get_object_size(object_details)
                expected_size = handoff_size or object_size
                downloaded = session.download(
                    execution_id,
                    claim["lease_token"],
                    self.s3_service,
                    legacy_source_bucket,
                    legacy_source_key,
                    legacy_file_name,
                    expected_size,
                    purpose=(
                        "input-download"
                        if getattr(self.request, "retries", 0) > 0
                        else "input-analysis"
                    ),
                    complete_handoff=False,
                    heartbeat=heartbeat,
                )
                input_path = downloaded["file_path"]
                if (
                        handoff_digest is not None
                        and downloaded["sha256"] != handoff_digest):
                    raise RuntimeError(
                        "re-fetched source content differs from immutable handoff"
                    )
                handoff_digest = downloaded["sha256"]
                handoff_size = downloaded["size_bytes"]
            else:
                input_path = handoff_path
                if handoff_digest is None or handoff_size is None:
                    raise RuntimeError(
                        "durable legacy input handoff digest is missing"
                    )

            heartbeat.assert_owned()
            if input_type == InputType.VIDEO_INPUT:
                ffprobe = self.analyze_video(input_path)
                if ffprobe.streams().video()["codec_type"] != "video":
                    self.save_job_stop_reason(
                        self.stop_reason.INPUT_VIDEO_CODEC_TYPE_IN_NOT_VIDEO,
                        request_id,
                    )
                    raise self.raise_ignore(
                        message=self.error_messages.INPUT_CODEC_TYPE_IN_NOT_VIDEO,
                        request_kwargs=self.request.kwargs,
                    )
                self.cache.set(
                    CacheKeysTemplates.INPUT_FFPROBE_DATA.format(
                        request_id=request_id,
                        input_number=input_number,
                    ),
                    ffprobe.out,
                )

            self.save_input_status(
                self.input_status.ANALYZING_FINISHED,
                input_number,
                request_id,
            )
            heartbeat.assert_owned()
            repository.complete_legacy_task_handoff(
                execution_id,
                claim["lease_token"],
                handoff_digest,
                handoff_size,
            )
            return {
                input_type + "_path": input_path,
                "legacy_execution_id": execution_id,
                "legacy_source_key": legacy_source_key,
                "legacy_source_bucket": legacy_source_bucket,
                "legacy_file_name": legacy_file_name,
                "legacy_handoff_sha256": handoff_digest,
                "legacy_handoff_size_bytes": handoff_size,
                "legacy_input_type": input_type,
            }
        except Exception:
            try:
                session.finish(
                    execution_id,
                    claim["lease_token"],
                    outcome="FAILED",
                    error_code="input_analysis_failed",
                )
            except Exception:
                pass
            raise

    if input_type == InputType.VIDEO_INPUT:
        input_path = video_path
        ffprobe = self.analyze_video(input_path)
        """
        examples :
            ffprobe.format()
            ffprobe.all()
            ffprobe.streams().audio().get('bit_rate', 0)
        """

        if ffprobe.streams().video()['codec_type'] != 'video':
            self.save_job_stop_reason(
                self.stop_reason.INPUT_VIDEO_CODEC_TYPE_IN_NOT_VIDEO,
                request_id)
            raise self.raise_ignore(
                message=self.error_messages.INPUT_CODEC_TYPE_IN_NOT_VIDEO,
                request_kwargs=self.request.kwargs)

        self.cache.set(
            CacheKeysTemplates.INPUT_FFPROBE_DATA.format(
                request_id=request_id,
                input_number=input_number
            ),
            ffprobe.out)

    else:
        input_path = watermark_path
        # TODO analyze watermark
        # TODO convert svg to png

    # save input status using input_number and request_id
    self.save_input_status(
        self.input_status.ANALYZING_FINISHED,
        input_number,
        request_id
    )

    return {input_type + "_path": input_path}
