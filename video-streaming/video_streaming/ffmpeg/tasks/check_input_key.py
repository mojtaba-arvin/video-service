from abc import ABC
from video_streaming import settings
from video_streaming.celery import celery_app
from video_streaming.workflows.service import get_workflow_repository
from video_streaming.execution.legacy_task_scratch import current_legacy_task_scratch_session
from video_streaming.ffmpeg.constants import TASK_DECORATOR_KWARGS, \
    InputType
from .base import BaseStreamingTask
from .mixins import CheckInputMixin


class CheckInputKeyTask(
        CheckInputMixin,
        BaseStreamingTask,
        ABC
        ):

    # rewrite BaseCheckMixin.save_failed
    def save_failed(self, request_id):
        super().save_failed(request_id)
        # stop reason will only be set if there is no reason before.
        # set common reason for the task, it's can be connection error
        # after many retries or etc.
        self.save_job_stop_reason(
            self.stop_reason.FAILED_INPUT_KEY_CHECKING,
            request_id
        )


@celery_app.task(name="check_input_key",
                 base=CheckInputKeyTask,
                 **TASK_DECORATOR_KWARGS)
def check_input_key(self,
                    *args,
                    s3_input_key: str = None,
                    s3_input_bucket: str = settings.S3_DEFAULT_INPUT_BUCKET_NAME,
                    request_id: str = None,
                    input_type: str = InputType.VIDEO_INPUT,
                    legacy_video_execution_id: str = None,
                    legacy_watermark_execution_id: str = None
                    ) -> dict:
    """check s3_input_key is exist on s3_input_bucket

    Args:
        self:
        *args:
        s3_input_key:
            The S3 key of input video.
            e.g. "/foo/bar/example.mp4"
        s3_input_bucket:
        request_id:
            job request id as unique id,
            several tasks can be points to one request_id.
            e.g. "3b06519e-1h5c-475b-p473-1c8ao63bbe58"
        input_type:
            to map object_details to the name that will use
            in the download_input task

    Returns:

    """

    if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
        if s3_input_key is not None:
            raise ValueError("raw source keys are not accepted in scratch mode")
        execution_id = (
            legacy_video_execution_id
            if input_type == InputType.VIDEO_INPUT
            else legacy_watermark_execution_id
        )
        if not execution_id:
            raise RuntimeError(
                "durable legacy input execution identifier is missing"
            )
        source_reference = get_workflow_repository().get_legacy_task_source_reference(
            execution_id,
            allow_pending=True,
            allow_failed=True,
        )
        if source_reference is None:
            raise RuntimeError(
                "durable legacy input source reference is unavailable"
            )
        s3_input_key = source_reference["object_key"]
        s3_input_bucket = source_reference["bucket_name"]

    self.check_input_key_requirements(
        request_id=request_id,
        s3_input_key=s3_input_key,
        s3_input_bucket=s3_input_bucket
    )

    if self.is_forced_to_stop(request_id):
        raise self.raise_revoke(request_id)

    self.save_primary_status(
        self.primary_status.CHECKING,
        request_id)

    # get object details by s3_input_key on s3_input_bucket
    object_details = self.get_object_details(s3_input_key, s3_input_bucket)

    # object_details is None for 404 or 403 reason
    if not object_details:
        if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
            repository = get_workflow_repository()
            execution_snapshot = repository.get_legacy_task_execution(
                execution_id
            )
            if execution_snapshot["state"] == "HANDED_OFF":
                handoff = repository.get_legacy_task_handoff(execution_id)
                if handoff is None:
                    raise RuntimeError(
                        "handed-off input has no durable content identity"
                    )
                object_details = {
                    "ContentLength": handoff["execution"]["handoff_size_bytes"]
                }
                self.incr_passed_checks(request_id)
                return {input_type + "_details": object_details}
            if execution_snapshot["state"] == "PENDING":
                session = current_legacy_task_scratch_session(repository)
                claim = repository.claim_legacy_task_execution(
                    execution_id,
                    session.worker_id,
                    session.boot_id,
                    session.process_identity,
                    lease_ttl_seconds=300,
                )
                repository.finish_legacy_task_execution(
                    execution_id,
                    claim["lease_token"],
                    outcome="FAILED",
                    error_code="source_object_missing",
                )
            if execution_snapshot["state"] in ("PENDING", "FAILED"):
                repository.clear_legacy_task_source_reference(execution_id)
            else:
                raise RuntimeError(
                    "input execution is owned by an active worker"
                )
        self.save_primary_status(
            self.primary_status.FAILED,
            request_id)
        self.save_job_stop_reason(
            self.stop_reason.INPUT_VIDEO_ON_S3_IS_404_OR_403,
            request_id
        )
        raise self.raise_ignore(
            message=self.error_messages.INPUT_VIDEO_404_OR_403,
            request_kwargs=self.request.kwargs)

    self.incr_passed_checks(request_id)

    return {input_type+"_details": object_details}
