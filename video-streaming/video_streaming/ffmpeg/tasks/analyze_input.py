from abc import ABC
from video_streaming import settings
from video_streaming.core.services import S3Service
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


def _sanitize_ffprobe_output(output):
    """Keep local input paths out of shared cache metadata."""
    if not isinstance(output, dict):
        return output
    sanitized = dict(output)
    format_info = sanitized.get("format")
    if isinstance(format_info, dict):
        sanitized["format"] = dict(format_info)
        sanitized["format"].pop("filename", None)
    return sanitized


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
                  legacy_video_execution_id: str = None,
                  legacy_watermark_execution_id: str = None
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

    parent_execution_id = (
        legacy_video_execution_id
        if input_type == InputType.VIDEO_INPUT
        else legacy_watermark_execution_id
    )
    scratch_mode = (
        settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
        or bool(parent_execution_id)
    )
    self.check_analyze_requirements(
        request_id=request_id,
        input_number=input_number,
        video_path=video_path,
        watermark_path=watermark_path,
        input_type=input_type,
        legacy_execution_id=parent_execution_id,
        scratch_mode=scratch_mode,
    )

    if self.is_forced_to_stop(request_id):
        raise self.raise_revoke(request_id)

    # save input status using input_number and request_id
    self.save_input_status(
        self.input_status.ANALYZING,
        input_number,
        request_id
    )

    if scratch_mode:
        if not parent_execution_id:
            raise RuntimeError(
                "durable legacy input execution identifier is missing"
            )

        repository = get_workflow_repository()
        session = current_legacy_task_scratch_session(repository)
        parent_handoff = repository.get_legacy_task_handoff(
            parent_execution_id
        )
        if parent_handoff is None:
            raise RuntimeError(
                "durable legacy input handoff disappeared"
            )
        source_reference = repository.get_legacy_task_source_reference(
            parent_execution_id
        )
        if source_reference is None:
            raise RuntimeError(
                "durable legacy input source reference is missing"
            )
        legacy_source_key = source_reference["object_key"]
        legacy_source_bucket = source_reference["bucket_name"]
        legacy_file_name = source_reference["file_name"]
        handoff_digest = parent_handoff["execution"]["handoff_sha256"]
        handoff_size = parent_handoff["execution"]["handoff_size_bytes"]

        handoff_path = None
        if getattr(self.request, "retries", 0) == 0:
            try:
                handoff_path = session.verify_handoff(
                    parent_execution_id, legacy_file_name
                )
            except ScratchPathIdentityError:
                # A foreign or unverifiable path is never used; re-fetch below.
                handoff_path = None

        analysis_is_child = handoff_path is None
        if analysis_is_child:
            retry_kind = (
                "analysis-rehydrate"
                if getattr(self.request, "retries", 0) == 0
                else "analysis-retry"
            )
            execution = repository.create_legacy_task_execution(
                request_id,
                "legacy-input:{}:{}:{}:{}".format(
                    input_type, input_number, retry_kind,
                    getattr(self.request, "retries", 0),
                ),
                "DOWNLOAD_INPUT",
                source_reference_sha256(
                    legacy_source_bucket, legacy_source_key, input_type
                ),
            )
            execution_id = execution["id"]
        else:
            execution_id = parent_execution_id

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
            if analysis_is_child:
                repository.set_legacy_task_source_reference(
                    execution_id,
                    claim["lease_token"],
                    legacy_source_bucket,
                    legacy_source_key,
                    legacy_file_name,
                    input_type,
                )
            if self.is_forced_to_stop(request_id):
                session.finish(
                    execution_id,
                    claim["lease_token"],
                    outcome="CANCELLED",
                )
                raise self.raise_revoke(request_id)

            if analysis_is_child:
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
                    purpose="input-analysis",
                    complete_handoff=False,
                    heartbeat=heartbeat,
                )
                input_path = downloaded["file_path"]
                if (
                        downloaded["sha256"] != handoff_digest
                        or downloaded["size_bytes"] != handoff_size):
                    raise RuntimeError(
                        "re-fetched source content differs from immutable handoff"
                    )
            else:
                input_path = handoff_path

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
                    _sanitize_ffprobe_output(ffprobe.out),
                )

            self.save_input_status(
                self.input_status.ANALYZING_FINISHED,
                input_number,
                request_id,
            )
            heartbeat.assert_owned()
            if analysis_is_child:
                repository.finish_legacy_task_execution(
                    execution_id,
                    claim["lease_token"],
                    outcome="COMPLETE",
                )
                repository.mark_legacy_task_scratch_cleanup_pending(
                    execution_id
                )
            else:
                repository.complete_legacy_task_handoff(
                    execution_id,
                    claim["lease_token"],
                    handoff_digest,
                    handoff_size,
                )
            return {
                (
                    "legacy_video_execution_id"
                    if input_type == InputType.VIDEO_INPUT
                    else "legacy_watermark_execution_id"
                ): parent_execution_id,
            }
        except Exception as exc:
            retryable = isinstance(exc, S3Service.RETRY_FOR)
            if analysis_is_child:
                try:
                    execution = repository.get_legacy_task_execution(
                        execution_id
                    )
                    if execution and execution.get("state") not in (
                            "COMPLETE", "FAILED", "CANCELLED"):
                        if retryable:
                            repository.release_legacy_task_execution(
                                execution_id, claim["lease_token"]
                            )
                        else:
                            session.finish(
                                execution_id,
                                claim["lease_token"],
                                outcome="FAILED",
                                error_code="input_analysis_failed",
                            )
                    execution = repository.get_legacy_task_execution(
                        execution_id
                    )
                    if execution and execution.get("state") in (
                            "COMPLETE", "FAILED", "CANCELLED"):
                        repository.clear_legacy_task_source_reference(
                            execution_id
                        )
                except Exception:
                    pass
            elif retryable:
                try:
                    repository.release_legacy_task_execution(
                        execution_id, claim["lease_token"]
                    )
                except Exception:
                    pass
            else:
                try:
                    session.finish(
                        execution_id,
                        claim["lease_token"],
                        outcome="FAILED",
                        error_code="input_analysis_failed",
                    )
                    repository.clear_legacy_task_source_reference(
                        execution_id
                    )
                except Exception:
                    pass
            if analysis_is_child and not retryable:
                try:
                    parent_claim = repository.claim_legacy_task_execution(
                        parent_execution_id,
                        session.worker_id,
                        session.boot_id,
                        session.process_identity,
                        lease_ttl_seconds=300,
                    )
                    session.finish(
                        parent_execution_id,
                        parent_claim["lease_token"],
                        outcome=(
                            "CANCELLED"
                            if self.is_forced_to_stop(request_id)
                            else "FAILED"
                        ),
                        error_code="input_analysis_failed",
                    )
                    repository.clear_legacy_task_source_reference(
                        parent_execution_id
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
