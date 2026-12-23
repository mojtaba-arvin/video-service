"""Versioned gRPC adapter for the external Transcode Provider v1 contract."""

import logging
from datetime import datetime, timezone

import grpc

from video_streaming.grpc.authentication import get_request_principal
from video_streaming.grpc.protos import (
    transcode_provider_pb2,
    transcode_provider_pb2_grpc,
)
from video_streaming.security import AuthorizationError, require_scope
from video_streaming.workflows.transcode_provider import (
    CALLBACK_DELIVERY_POLICY,
    COMPATIBILITY_WINDOW_DAYS,
    CONTRACT_VERSION,
    DEPRECATION_NOTICE_DAYS,
    RESOURCE_BUDGET_POLICY,
    TranscodeProviderApplicationService,
    TranscodeProviderError,
)


logger = logging.getLogger(__name__)

_CODEC_TO_NAME = {
    transcode_provider_pb2.TRANSCODE_CODEC_H264: "h264",
    transcode_provider_pb2.TRANSCODE_CODEC_HEVC: "hevc",
    transcode_provider_pb2.TRANSCODE_CODEC_VP9: "vp9",
    transcode_provider_pb2.TRANSCODE_CODEC_AV1: "av1",
}
_PACKAGING_TO_NAME = {
    transcode_provider_pb2.PACKAGING_FORMAT_HLS: "hls",
    transcode_provider_pb2.PACKAGING_FORMAT_DASH: "dash",
    transcode_provider_pb2.PACKAGING_FORMAT_CMAF: "cmaf",
}
_CODEC_TO_ENUM = {value: key for key, value in _CODEC_TO_NAME.items()}
_PACKAGING_TO_ENUM = {
    value: key for key, value in _PACKAGING_TO_NAME.items()
}


def _error_message(code, message, retryable=False):
    enum_name = "TRANSCODE_ERROR_CODE_{}".format(code)
    enum_value = getattr(
        transcode_provider_pb2,
        enum_name,
        transcode_provider_pb2.TRANSCODE_ERROR_CODE_INTERNAL,
    )
    return transcode_provider_pb2.TranscodeError(
        code=enum_value,
        message=message,
        retryable=bool(retryable),
    )


def _set_error(response, error):
    if isinstance(error, TranscodeProviderError):
        response.error.CopyFrom(_error_message(
            error.code, error.message, error.retryable
        ))
    else:
        response.error.CopyFrom(_error_message(
            "INTERNAL",
            "The provider could not process the request.",
            False,
        ))
    return response


def _state_from_value(value):
    value = getattr(value, "value", value)
    name = str(value or "").upper()
    mapping = {
        "QUEUED": transcode_provider_pb2.TRANSCODE_STATE_QUEUED,
        "RUNNING": transcode_provider_pb2.TRANSCODE_STATE_RUNNING,
        "FINISHED": transcode_provider_pb2.TRANSCODE_STATE_COMPLETED,
        "COMPLETED": transcode_provider_pb2.TRANSCODE_STATE_COMPLETED,
        "FAILED": transcode_provider_pb2.TRANSCODE_STATE_FAILED,
        "CANCEL_REQUESTED": transcode_provider_pb2.TRANSCODE_STATE_CANCEL_REQUESTED,
        "CANCELLED": transcode_provider_pb2.TRANSCODE_STATE_CANCELLED,
        "CANCELED": transcode_provider_pb2.TRANSCODE_STATE_CANCELLED,
    }
    return mapping.get(
        name, transcode_provider_pb2.TRANSCODE_STATE_UNSPECIFIED
    )


def _timestamp_ms(value):
    if value is None:
        return 0
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return 0
    else:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _event_timestamps(snapshot):
    events = snapshot.get("events") or []
    values = []
    for event in events:
        if not isinstance(event, dict):
            continue
        stamp = event.get("occurred_at") or event.get("created_at")
        parsed = _timestamp_ms(stamp)
        if parsed:
            values.append(parsed)
    if not values:
        return 0, 0
    return min(values), max(values)


def _output_artifacts(snapshot):
    seen = set()
    for stage in snapshot.get("stages") or []:
        if not isinstance(stage, dict):
            continue
        for artifact in stage.get("artifacts") or []:
            if not isinstance(artifact, dict):
                continue
            artifact_type = artifact.get("type")
            uri = artifact.get("uri")
            status = str(artifact.get("status") or "").upper()
            if (
                artifact_type not in ("streaming_manifest", "package_manifest")
                or not isinstance(uri, str)
                or not uri.startswith("s3://")
                or status not in ("AVAILABLE", "PUBLISHED")
                or uri in seen
            ):
                continue
            seen.add(uri)
            yield uri, artifact_type


def _failed_job_error(snapshot):
    for stage in reversed(snapshot.get("stages") or []):
        if not isinstance(stage, dict):
            continue
        for attempt in reversed(stage.get("attempts") or []):
            if not isinstance(attempt, dict):
                continue
            raw_code = str(attempt.get("error_code") or "").upper()
            if not raw_code:
                continue
            if "RESOURCE" in raw_code or "QUOTA" in raw_code:
                return _error_message(
                    "RESOURCE_EXCEEDED",
                    "The transcode exceeded a provider resource or quota limit.",
                    False,
                )
            if "INVALID" in raw_code or "INPUT" in raw_code:
                return _error_message(
                    "INVALID_INPUT",
                    "The provider could not process the supplied media input.",
                    False,
                )
            if any(token in raw_code for token in (
                "CAPACITY", "UNAVAILABLE", "TIMEOUT", "WORKER_LOST", "LEASE"
            )):
                return _error_message(
                    "PROVIDER_UNAVAILABLE",
                    "A provider dependency or execution worker was unavailable.",
                    True,
                )
            return _error_message(
                "INTERNAL", "The transcode job failed inside the provider.", False
            )
    return _error_message(
        "INTERNAL", "The transcode job failed inside the provider.", False
    )


def _status_response(job_id, snapshot):
    state = _state_from_value(snapshot.get("status"))
    created_at, updated_at = _event_timestamps(snapshot)
    response = transcode_provider_pb2.GetTranscodeStatusResponse(
        job_id=job_id,
        reference_id=str(snapshot.get("reference_id") or ""),
        state=state,
        created_at_unix_ms=created_at,
        updated_at_unix_ms=updated_at,
        cancellation_requested=state in (
            transcode_provider_pb2.TRANSCODE_STATE_CANCEL_REQUESTED,
            transcode_provider_pb2.TRANSCODE_STATE_CANCELLED,
        ),
    )
    for uri, artifact_type in _output_artifacts(snapshot):
        response.outputs.add(uri=uri, artifact_type=artifact_type)
    if state == transcode_provider_pb2.TRANSCODE_STATE_FAILED:
        response.error.CopyFrom(_failed_job_error(snapshot))
    elif state == transcode_provider_pb2.TRANSCODE_STATE_CANCELLED:
        response.error.CopyFrom(_error_message(
            "CANCELLED", "The transcode job was cancelled.", False
        ))
    return response


class TranscodeProvider(
    transcode_provider_pb2_grpc.TranscodeProviderServicer
):
    """External provider contract; delegates execution to durable VOD services."""

    def __init__(
            self, streaming_servicer=None,
            application_service_factory=TranscodeProviderApplicationService):
        self._streaming = streaming_servicer
        self._application_service_factory = application_service_factory
        self._application_service = None

    def _service(self):
        if self._application_service is None:
            self._application_service = self._application_service_factory()
        return self._application_service

    @staticmethod
    def _principal(context):
        try:
            principal = get_request_principal()
        except Exception:
            context.abort(
                grpc.StatusCode.UNAUTHENTICATED,
                "A valid bearer token is required.",
            )
        if principal is None:
            context.abort(
                grpc.StatusCode.UNAUTHENTICATED,
                "A valid bearer token is required.",
            )
        return principal

    @staticmethod
    def _require_scope(principal, scope):
        try:
            require_scope(principal, scope)
        except AuthorizationError:
            raise TranscodeProviderError(
                "PERMISSION_DENIED",
                "The bearer token does not grant the required provider scope.",
            ) from None

    @staticmethod
    def _check_tenant(principal, tenant_id, hide_mismatch=False):
        if not isinstance(tenant_id, str) or not tenant_id:
            raise TranscodeProviderError(
                "INVALID_INPUT", "tenant_id is required."
            )
        if tenant_id != getattr(principal, "tenant_id", None):
            code = "NOT_FOUND" if hide_mismatch else "PERMISSION_DENIED"
            message = (
                "No transcode job exists for this tenant."
                if hide_mismatch
                else "tenant_id does not match the authenticated tenant."
            )
            raise TranscodeProviderError(code, message)

    @staticmethod
    def _profile_request(profile):
        codec = _CODEC_TO_NAME.get(profile.codec)
        packaging = _PACKAGING_TO_NAME.get(profile.packaging)
        if codec is None or packaging is None:
            raise TranscodeProviderError(
                "INVALID_INPUT",
                "The requested codec or packaging format is unspecified or unsupported.",
            )
        return {
            "codec": codec,
            "packaging": packaging,
            "width": profile.width,
            "height": profile.height,
            "video_bitrate_bps": profile.video_bitrate_bps,
            "audio_bitrate_bps": profile.audio_bitrate_bps,
        }

    def _unexpected(self, operation, exc):
        # Do not log request data, callback URLs, secrets, or exception text.
        logger.error(
            "Transcode Provider v1 %s failed (%s)",
            operation,
            type(exc).__name__,
        )
        return TranscodeProviderError(
            "INTERNAL",
            "The provider could not process the request.",
            False,
        )

    def GetCapabilities(self, request, context):
        response = transcode_provider_pb2.GetCapabilitiesResponse(
            contract_version=CONTRACT_VERSION,
            compatibility_window_days=COMPATIBILITY_WINDOW_DAYS,
            deprecation_notice_days=DEPRECATION_NOTICE_DAYS,
            idempotency_supported=True,
            watch_supported=False,
            resource_budget_supported=False,
            resource_budget_policy=RESOURCE_BUDGET_POLICY,
            callback_delivery_policy=CALLBACK_DELIVERY_POLICY,
            max_output_profiles_per_job=1,
        )
        try:
            principal = self._principal(context)
            self._require_scope(principal, "video.jobs:read")
            self._check_tenant(principal, request.tenant_id)

            capabilities = self._service().capabilities(
                principal, request.tenant_id
            )
            response.provider_ready = capabilities["provider_ready"]
            response.unavailable_reason = capabilities["unavailable_reason"]
            response.durable_jobs_supported = capabilities[
                "durable_jobs_supported"
            ]
            response.callback_supported = capabilities["callback_supported"]
            response.callback_signing_supported = capabilities[
                "callback_signing_supported"
            ]
            response.tenant_max_active_jobs = capabilities[
                "tenant_max_active_jobs"
            ]
            response.tenant_max_submissions_per_minute = capabilities[
                "tenant_max_submissions_per_minute"
            ]
            response.submission_rate_window_seconds = capabilities[
                "submission_rate_window_seconds"
            ]

            verified_profiles = capabilities.get("supported_profiles", ())
            supported_codecs = {spec.codec for spec in verified_profiles}
            supported_packaging = {
                spec.packaging for spec in verified_profiles
            }
            for codec in ("h264", "hevc", "vp9", "av1"):
                target = (
                    response.supported_codecs
                    if codec in supported_codecs
                    else response.unsupported_codecs
                )
                target.append(_CODEC_TO_ENUM[codec])
            for packaging in ("hls", "dash", "cmaf"):
                target = (
                    response.supported_packaging_formats
                    if packaging in supported_packaging
                    else response.unsupported_packaging_formats
                )
                target.append(_PACKAGING_TO_ENUM[packaging])

            for spec in verified_profiles:
                supported = response.supported_profiles.add()
                supported.profile_id = spec.profile_id
                supported.profile.codec = _CODEC_TO_ENUM[spec.codec]
                supported.profile.width = spec.width
                supported.profile.height = spec.height
                supported.profile.video_bitrate_bps = spec.video_bitrate_bps
                supported.profile.audio_bitrate_bps = spec.audio_bitrate_bps
                supported.profile.packaging = _PACKAGING_TO_ENUM[
                    spec.packaging
                ]
            return response
        except TranscodeProviderError as exc:
            return _set_error(response, exc)
        except Exception as exc:
            return _set_error(response, self._unexpected("GetCapabilities", exc))

    def SubmitTranscode(self, request, context):
        response = transcode_provider_pb2.SubmitTranscodeResponse()
        try:
            principal = self._principal(context)
            self._require_scope(principal, "video.jobs:create")
            self._check_tenant(principal, request.tenant_id)
            if not request.HasField("output_profile"):
                raise TranscodeProviderError(
                    "INVALID_INPUT", "output_profile is required."
                )
            profile = self._profile_request(request.output_profile)
            resource_budget = (
                {
                    "max_cpu_seconds": request.resource_budget.max_cpu_seconds,
                    "max_memory_bytes": request.resource_budget.max_memory_bytes,
                }
                if request.HasField("resource_budget")
                else None
            )
            result = self._service().submit(
                principal=principal,
                tenant_id=request.tenant_id,
                input_uri=request.input_uri,
                output_profile=profile,
                idempotency_key=request.idempotency_key,
                callback_url=request.callback_url,
                callback_signing_secret=request.callback_signing_secret,
                resource_budget=resource_budget,
                client_reference_id=request.client_reference_id,
            )
            response.job_id = result.job_id
            response.created = bool(result.created)
            response.state = transcode_provider_pb2.TRANSCODE_STATE_QUEUED
            try:
                snapshot = self._service().get_status(result.job_id, principal)
                status = _status_response(result.job_id, snapshot)
                response.state = status.state
                if status.HasField("error"):
                    response.error.CopyFrom(status.error)
            except TranscodeProviderError:
                # The durable job is accepted, but its current state is unknown.
                # Preserve the ID and let the caller recover by polling.
                response.state = (
                    transcode_provider_pb2.TRANSCODE_STATE_UNSPECIFIED
                )
            return response
        except TranscodeProviderError as exc:
            return _set_error(response, exc)
        except Exception as exc:
            return _set_error(response, self._unexpected("SubmitTranscode", exc))

    def GetTranscodeStatus(self, request, context):
        response = transcode_provider_pb2.GetTranscodeStatusResponse(
            job_id=request.job_id
        )
        try:
            principal = self._principal(context)
            self._require_scope(principal, "video.jobs:read")
            self._check_tenant(principal, request.tenant_id, hide_mismatch=True)
            snapshot = self._service().get_status(request.job_id, principal)
            return _status_response(request.job_id, snapshot)
        except TranscodeProviderError as exc:
            return _set_error(response, exc)
        except Exception as exc:
            return _set_error(
                response, self._unexpected("GetTranscodeStatus", exc)
            )

    def CancelTranscode(self, request, context):
        response = transcode_provider_pb2.CancelTranscodeResponse(
            job_id=request.job_id
        )
        try:
            principal = self._principal(context)
            self._require_scope(principal, "video.jobs:cancel")
            self._check_tenant(principal, request.tenant_id, hide_mismatch=True)
            result = self._service().cancel(request.job_id, principal)
            if result.requested and self._streaming is not None:
                try:
                    self._streaming._revoke_job(request.job_id)
                except Exception as exc:
                    logger.warning(
                        "Transcode Provider v1 best-effort revoke failed (%s)",
                        type(exc).__name__,
                    )

            response.requested = bool(result.requested)
            try:
                snapshot = self._service().get_status(request.job_id, principal)
                status = _status_response(request.job_id, snapshot)
                response.state = status.state
                response.cancellation_requested = status.cancellation_requested
            except TranscodeProviderError:
                response.state = _state_from_value(result.status)
                response.cancellation_requested = response.state in (
                    transcode_provider_pb2.TRANSCODE_STATE_CANCEL_REQUESTED,
                    transcode_provider_pb2.TRANSCODE_STATE_CANCELLED,
                )
            return response
        except TranscodeProviderError as exc:
            return _set_error(response, exc)
        except Exception as exc:
            return _set_error(response, self._unexpected("CancelTranscode", exc))

    def _add_to_server(self, server):
        transcode_provider_pb2_grpc.add_TranscodeProviderServicer_to_server(
            self, server
        )
