from abc import ABC
from video_streaming import settings
from celery import states
from video_streaming.celery import celery_app
from video_streaming.core.constants import CacheKeysTemplates, \
    PrimaryStatus
from video_streaming.core.tasks import ChainCallbackMixin
from video_streaming.workflows.service import get_workflow_repository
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

    if not settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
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
        legacy_execution_ids = {
            InputType.VIDEO_INPUT:
                kwargs.get("legacy_video_execution_id"),
            InputType.WATERMARK_INPUT:
                kwargs.get("legacy_watermark_execution_id"),
        }
        if not any(legacy_execution_ids.values()):
            raise RuntimeError(
                "durable legacy input execution identifier is missing at the funnel"
            )
        for input_type, execution_id in legacy_execution_ids.items():
            if execution_id:
                self.cache.set(
                    CacheKeysTemplates.INPUT_LEGACY_EXECUTION_ID.format(
                        request_id=request_id,
                        input_type=input_type,
                    ),
                    execution_id,
                )

    if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
        aggregated_inputs = sum(
            1
            for input_type in (
                InputType.VIDEO_INPUT,
                InputType.WATERMARK_INPUT,
            )
            if self.cache.get(
                CacheKeysTemplates.INPUT_LEGACY_EXECUTION_ID.format(
                    request_id=request_id,
                    input_type=input_type,
                )
            )
        )
    else:
        aggregated_inputs = self.incr("AGGREGATED_INPUTS", request_id)
    if aggregated_inputs != total_inputs:
        # do not stop the job, just ignore this task
        raise self.raise_ignore(
            message=self.error_messages.WAITING_FOR_AGGREGATE_INPUTS,
            state=states.REVOKED,
            request_kwargs=self.request.kwargs)

    if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
        result = {}
    else:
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
            execution_id = self.cache.get(
                CacheKeysTemplates.INPUT_LEGACY_EXECUTION_ID.format(
                    request_id=request_id,
                    input_type=input_type,
                )
            )
            if execution_id is not None:
                result[prefix + "_execution_id"] = execution_id
        if not result.get("legacy_video_execution_id"):
            raise RuntimeError(
                "video input durable execution was not aggregated"
            )
        watermark_required = any(
            job_details.get(key)
            for key in (
                "watermarked_outputs_ids",
                "watermarked_playlists_ids",
                "watermarked_thumbnails_ids",
            )
        )
        if (
                watermark_required
                and not result.get("legacy_watermark_execution_id")):
            raise RuntimeError(
                "watermark input durable execution was not aggregated"
            )

        video_consumer_keys = list(
            kwargs.get("legacy_video_consumer_keys") or ()
        )
        watermark_consumer_keys = list(
            kwargs.get("legacy_watermark_consumer_keys") or ()
        )
        expected_video_consumer_keys = list(
            job_details.get("no_watermarked_playlists_ids") or ()
        ) + list(job_details.get("no_watermarked_thumbnails_ids") or ())
        expected_watermark_consumer_keys = []
        if watermark_required:
            expected_video_consumer_keys.append("watermark-transform")
            expected_watermark_consumer_keys.append("watermark-transform")
        if (
                sorted(video_consumer_keys)
                != sorted(expected_video_consumer_keys)
                or sorted(watermark_consumer_keys)
                != sorted(expected_watermark_consumer_keys)):
            raise RuntimeError(
                "registered input consumer set does not match the output graph"
            )

        repository = get_workflow_repository()
        repository.register_legacy_task_consumers(
            result["legacy_video_execution_id"],
            video_consumer_keys,
        )
        if watermark_required:
            repository.register_legacy_task_consumers(
                result["legacy_watermark_execution_id"],
                watermark_consumer_keys,
            )
    return result



