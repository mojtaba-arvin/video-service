from abc import ABC
from video_streaming import settings
from celery import states
from video_streaming.celery import celery_app
from video_streaming.core.constants import CacheKeysTemplates, \
    PrimaryStatus
from video_streaming.core.tasks import ChainCallbackMixin
from video_streaming.ffmpeg.constants import TASK_DECORATOR_KWARGS, \
    InputType
from .base import BaseStreamingTask


class InputsFunnelTask(
        ChainCallbackMixin,
        BaseStreamingTask,
        ABC
        ):

    def save_failed(self, request_id):
        self.save_primary_status(
            self.primary_status.FAILED,
            request_id
        )
        # stop reason will only be set if there is no reason before.
        self.save_job_stop_reason(
            self.stop_reason.AGGREGATE_INPUTS_FAILED,
            request_id
        )

    def on_failure(self, *request_args, **request_kwargs):
        request_id = request_kwargs.get('request_id', None)
        if request_id is not None:
            self.save_failed(request_id)
        return super().on_failure(*request_args, **request_kwargs)

    def raise_ignore(self,
                     message=None,
                     state=states.FAILURE,
                     request_kwargs: dict = None):
        if request_kwargs:
            request_id = request_kwargs.get('request_id', None)
            if request_id is not None and state == states.FAILURE:
                self.save_failed(request_id)

        super().raise_ignore(
            message=message,
            state=state,
            request_kwargs=request_kwargs)


@celery_app.task(name="inputs_funnel",
                 base=InputsFunnelTask,
                 **TASK_DECORATOR_KWARGS)
def inputs_funnel(self,
                  *args,
                  request_id: str = None,
                  watermark_path: str = None,
                  video_path: str = None,
                  **kwargs
                  ) -> dict:
    """

    Args:
        self ():
        *args ():
        request_id ():
        watermark_path ():
        video_path ():
        **kwargs ():

    Returns:

    """

    if request_id is None:
        self.save_job_stop_reason(
            self.stop_reason.INTERNAL_ERROR,
            request_id)
        raise self.raise_ignore(
            message=self.error_messages.REQUEST_ID_IS_REQUIRED,
            request_kwargs=self.request.kwargs)

    if self.is_forced_to_stop(request_id):
        raise self.raise_revoke(request_id)

    job_details: dict = self.cache.get(
        CacheKeysTemplates.JOB_DETAILS.format(
            request_id=request_id))
    if not job_details:
        self.save_job_stop_reason(
            self.stop_reason.JOB_TIMEOUT,
            request_id)
        raise self.raise_ignore(
            message=self.error_messages.JOB_DETAILS_NOT_FOUND,
            request_kwargs=self.request.kwargs)
    total_inputs: int = job_details['total_inputs']

    if video_path:
        self.cache.set(
            CacheKeysTemplates.INPUT_VIDEO_PATH.format(
                request_id=request_id),
            video_path
        )
    if watermark_path:
        self.cache.set(
            CacheKeysTemplates.INPUT_WATERMARK_PATH.format(
                request_id=request_id),
            watermark_path
        )

    if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
        legacy_input_type = kwargs.get("legacy_input_type")
        legacy_execution_id = kwargs.get("legacy_execution_id")
        if (
                not legacy_execution_id
                or legacy_input_type not in (
                    InputType.VIDEO_INPUT, InputType.WATERMARK_INPUT
                )):
            raise RuntimeError(
                "durable legacy input reference is missing at the funnel"
            )
        legacy_values = {
            CacheKeysTemplates.INPUT_LEGACY_EXECUTION_ID:
                legacy_execution_id,
            CacheKeysTemplates.INPUT_LEGACY_SOURCE_KEY:
                kwargs.get("legacy_source_key"),
            CacheKeysTemplates.INPUT_LEGACY_SOURCE_BUCKET:
                kwargs.get("legacy_source_bucket"),
            CacheKeysTemplates.INPUT_LEGACY_FILE_NAME:
                kwargs.get("legacy_file_name"),
            CacheKeysTemplates.INPUT_LEGACY_HANDOFF_SHA256:
                kwargs.get("legacy_handoff_sha256"),
            CacheKeysTemplates.INPUT_LEGACY_HANDOFF_SIZE:
                kwargs.get("legacy_handoff_size_bytes"),
        }
        if any(value is None for value in legacy_values.values()):
            raise RuntimeError(
                "durable legacy input reference metadata is incomplete"
            )
        for template, value in legacy_values.items():
            self.cache.set(
                template.format(
                    request_id=request_id,
                    input_type=legacy_input_type,
                ),
                value,
            )

    aggregated_inputs: int = self.incr("AGGREGATED_INPUTS", request_id)
    if aggregated_inputs != total_inputs:
        # do not stop the job, just ignore this task
        raise self.raise_ignore(
            message=self.error_messages.WAITING_FOR_AGGREGATE_INPUTS,
            state=states.REVOKED,
            request_kwargs=self.request.kwargs)

    result = dict(
        video_path=self.cache.get(
            CacheKeysTemplates.INPUT_VIDEO_PATH.format(
                request_id=request_id),
            decode=False
        ),
        watermark_path=self.cache.get(
            CacheKeysTemplates.INPUT_WATERMARK_PATH.format(
                request_id=request_id),
            decode=False
        )
    )
    if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
        for input_type, prefix in (
                (InputType.VIDEO_INPUT, "legacy_video"),
                (InputType.WATERMARK_INPUT, "legacy_watermark")):
            templates = {
                "execution_id": CacheKeysTemplates.INPUT_LEGACY_EXECUTION_ID,
                "source_key": CacheKeysTemplates.INPUT_LEGACY_SOURCE_KEY,
                "source_bucket": CacheKeysTemplates.INPUT_LEGACY_SOURCE_BUCKET,
                "file_name": CacheKeysTemplates.INPUT_LEGACY_FILE_NAME,
                "handoff_sha256": CacheKeysTemplates.INPUT_LEGACY_HANDOFF_SHA256,
                "handoff_size_bytes": CacheKeysTemplates.INPUT_LEGACY_HANDOFF_SIZE,
            }
            for suffix, template in templates.items():
                value = self.cache.get(
                    template.format(
                        request_id=request_id,
                        input_type=input_type,
                    )
                )
                if value is not None:
                    result[prefix + "_" + suffix] = value
        if not result.get("legacy_video_execution_id"):
            raise RuntimeError(
                "video input durable execution was not aggregated"
            )
        if result.get("watermark_path") and not result.get(
                "legacy_watermark_execution_id"):
            raise RuntimeError(
                "watermark input durable execution was not aggregated"
            )
    return result



