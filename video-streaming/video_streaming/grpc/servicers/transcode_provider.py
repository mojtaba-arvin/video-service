"""Versioned gRPC adapter for the external Transcode Provider v1 contract."""

import logging
import math
from datetime import datetime, timezone

import grpc

from video_streaming.grpc.authentication import get_request_principal
from video_streaming.grpc.protos import (
    transcode_provider_pb2,
    transcode_provider_pb2_grpc,
)
from video_streaming.security import AuthorizationError, require_scope
from video_streaming.workflows.tracing import (
    SpanKind,
    inject_trace_context,
    validate_trace_context,
    workflow_span,
)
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


def _latest_output_artifact_records(snapshot, output_id=None):
    selected = []
    provenance_complete = True
    selected_by_uri = {}
    for stage in snapshot.get("stages") or []:
        if not isinstance(stage, dict):
            continue
        operation = str(stage.get("operation") or "")
        if (
            operation.startswith("video.input.")
            or operation.startswith("video.inputs.")
        ):
            continue
        attempts = [
            item for item in (stage.get("attempts") or [])
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item.get("id")
        ]
        attempt_by_id = {item["id"]: item for item in attempts}
        output_artifacts = [
            item for item in (stage.get("artifacts") or [])
            if isinstance(item, dict)
            and item.get("type") in (
                "media_file", "streaming_manifest", "package_manifest"
            )
            and str(item.get("status") or "").upper()
            in ("AVAILABLE", "PUBLISHED")
            and (
                output_id is None
                or item.get("output_id") == output_id
            )
        ]
        if any(
            not isinstance(item.get("uri"), str)
            or not item.get("uri", "").startswith("s3://")
            for item in output_artifacts
        ):
            provenance_complete = False
        output_artifacts = [
            item for item in output_artifacts
            if isinstance(item.get("uri"), str)
            and item.get("uri", "").startswith("s3://")
        ]
        finalized_artifacts = []
        for artifact in output_artifacts:
            attempt_id = artifact.get("attempt_id")
            if not isinstance(attempt_id, str) or attempt_id not in attempt_by_id:
                provenance_complete = False
                continue
            attempt_status = str(
                attempt_by_id[attempt_id].get("status") or ""
            ).upper()
            if attempt_status in ("FAILED", "CANCELLED", "CANCELED", "RUNNING"):
                continue
            if attempt_status not in ("SUCCEEDED", "SUCCESS", "COMPLETED"):
                provenance_complete = False
                continue
            finalized_artifacts.append(artifact)
        output_artifacts = finalized_artifacts
        if not output_artifacts:
            continue
        latest_attempt_id = max(
            {item["attempt_id"] for item in output_artifacts},
            key=lambda attempt_id: int(
                attempt_by_id[attempt_id].get("number") or 0
            ),
        )
        for artifact in output_artifacts:
            if artifact.get("attempt_id") != latest_attempt_id:
                continue
            uri = artifact.get("uri")
            artifact_id = artifact.get("id")
            if not isinstance(uri, str) or not uri.startswith("s3://"):
                provenance_complete = False
                continue
            if not isinstance(artifact_id, str) or not artifact_id:
                provenance_complete = False
                selected_by_uri.pop(uri, None)
                continue
            # A later publish stage may register the same immutable object
            # again. Keep one authoritative record per object URI.
            selected_by_uri[uri] = artifact
    selected = list(selected_by_uri.values())
    return selected, provenance_complete


def _output_artifacts(snapshot):
    metadata = snapshot.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    lifecycle_hint = metadata.get("lifecycle_hint")
    lifecycle_hint_source = metadata.get("lifecycle_hint_source")
    hint_values = {
        "HOT": transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_HOT,
        "WARM": transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_WARM,
        "COLD": transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_COLD,
    }
    source_values = {
        "CALLER": transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_SOURCE_CALLER,
        "PROVIDER_POLICY": (
            transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_SOURCE_PROVIDER_POLICY
        ),
    }
    artifacts, _ = _latest_output_artifact_records(snapshot)
    for artifact in artifacts:
        uri = artifact.get("uri")
        if not isinstance(uri, str) or not uri.startswith("s3://"):
            continue
        output = transcode_provider_pb2.OutputArtifact(
            uri=uri,
            artifact_type=str(artifact.get("type") or ""),
            artifact_id=str(artifact.get("id") or ""),
            attempt_id=str(artifact.get("attempt_id") or ""),
        )
        artifact_metadata = artifact.get("metadata") or {}
        if not isinstance(artifact_metadata, dict):
            artifact_metadata = {}
        readback_verified = artifact_metadata.get("readback_verified")
        if isinstance(readback_verified, bool):
            output.readback_verified = readback_verified
        if readback_verified is True:
            size = artifact.get("size_bytes")
            if isinstance(size, int) and not isinstance(size, bool) and size > 0:
                output.size_bytes = size
            checksum = artifact.get("checksum_sha256")
            if isinstance(checksum, str) and checksum:
                output.checksum_sha256 = checksum
            measurement_source = artifact_metadata.get(
                "measurement_source", "object_store_head_object"
            )
            if isinstance(measurement_source, str) and measurement_source:
                output.measurement_source = measurement_source
        if isinstance(lifecycle_hint, str) and lifecycle_hint in hint_values:
            output.lifecycle_hint = hint_values[lifecycle_hint]
            source = (
                source_values.get(lifecycle_hint_source)
                if isinstance(lifecycle_hint_source, str) else None
            )
            if source is not None:
                output.lifecycle_hint_source = source
        yield output


def _measurement_number(value, *, positive=False):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0 or (positive and number <= 0):
        return None
    return number


def _output_resource_usage(snapshot):
    metadata = snapshot.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    profile = metadata.get("output_profile") or {}
    if not isinstance(profile, dict):
        profile = {}

    provider_output_id = metadata.get("provider_output_id")
    if not isinstance(provider_output_id, str) or not provider_output_id:
        # Legacy jobs retain their historical stage-key identity.
        provider_output_id = metadata.get("output_id") or "output-0"
    usage = transcode_provider_pb2.OutputResourceUsage(
        output_id=str(provider_output_id),
        measurement_source=(
            "attempt_resource_meter+ffprobe+object_store_head"
        ),
        coverage=(
            transcode_provider_pb2.RESOURCE_USAGE_COVERAGE_PARTIAL
        ),
    )
    stages = snapshot.get("stages") or []
    attempts = []
    cpu_values = []
    peak_values = []
    gpu_values = []
    input_duration = None
    output_artifacts, output_measurement_complete = (
        _latest_output_artifact_records(
            snapshot,
            output_id=(
                provider_output_id
                if metadata.get("provider_output_id") else None
            ),
        )
    )
    output_artifact_ids = [item["id"] for item in output_artifacts]
    output_sizes = []
    for artifact in output_artifacts:
        artifact_metadata = artifact.get("metadata") or {}
        size = artifact.get("size_bytes")
        if (
            not isinstance(artifact_metadata, dict)
            or artifact_metadata.get("readback_verified") is not True
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size <= 0
        ):
            output_measurement_complete = False
            continue
        output_sizes.append(size)

    for stage in stages:
        if not isinstance(stage, dict):
            continue
        operation = str(stage.get("operation") or "")
        stage_attempts = [
            item for item in (stage.get("attempts") or [])
            if isinstance(item, dict)
        ]
        for attempt in stage_attempts:
            attempt_id = attempt.get("id")
            if isinstance(attempt_id, str) and attempt_id:
                attempts.append(attempt_id)
            cpu = _measurement_number(attempt.get("cpu_seconds"))
            if cpu is not None:
                cpu_values.append(cpu)
            peak = _measurement_number(
                attempt.get("peak_memory_bytes"), positive=True
            )
            if peak is not None and peak.is_integer():
                peak_values.append(int(peak))
            metrics = attempt.get("metrics") or {}
            if isinstance(metrics, dict):
                gpu = _measurement_number(metrics.get("gpu_seconds"))
                if gpu is not None:
                    gpu_values.append(gpu)
                if "input" in operation and "analyze" in operation:
                    duration = _measurement_number(
                        metrics.get("input_duration_seconds"), positive=True
                    )
                    if duration is not None:
                        input_duration = duration

    unique_attempt_ids = list(dict.fromkeys(attempts))
    usage.attempt_ids.extend(unique_attempt_ids)
    usage.artifact_ids.extend(list(dict.fromkeys(output_artifact_ids)))

    unavailable = []
    if cpu_values:
        usage.cpu_seconds = sum(cpu_values)
        usage.measured_fields.append("cpu_seconds")
        if len(cpu_values) < len(unique_attempt_ids):
            unavailable.append("cpu_seconds_attempt_coverage")
    else:
        unavailable.append("cpu_seconds")

    if peak_values:
        usage.peak_rss_bytes = max(peak_values)
        usage.measured_fields.append("peak_rss_bytes")
        if len(peak_values) < len(unique_attempt_ids):
            unavailable.append("peak_rss_bytes_attempt_coverage")
    else:
        unavailable.append("peak_rss_bytes")

    if gpu_values:
        usage.gpu_seconds = sum(gpu_values)
        usage.measured_fields.append("gpu_seconds")
        if len(gpu_values) < len(unique_attempt_ids):
            unavailable.append("gpu_seconds_attempt_coverage")
    else:
        unavailable.append("gpu_seconds")

    if output_sizes and output_measurement_complete:
        usage.output_bytes = sum(output_sizes)
        usage.measured_fields.append("output_bytes")
    else:
        unavailable.append("output_bytes")

    if input_duration is not None:
        usage.input_duration_seconds = input_duration
        usage.measured_fields.append("input_duration_seconds")
    else:
        unavailable.append("input_duration_seconds")

    encoder = profile.get("encoder")
    if isinstance(encoder, str) and encoder.strip():
        usage.encoder = encoder.strip()
        usage.measured_fields.append("encoder")
    else:
        unavailable.append("encoder")

    usage.unavailable_fields.extend(unavailable)
    if not unavailable:
        usage.coverage = (
            transcode_provider_pb2.RESOURCE_USAGE_COVERAGE_COMPLETE
        )
    return usage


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
    for artifact in _output_artifacts(snapshot):
        response.outputs.add().CopyFrom(artifact)
    response.resource_usage.CopyFrom(_output_resource_usage(snapshot))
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
    def _trace_context_from_rpc(context):
        """Read only the W3C traceparent field from gRPC invocation metadata."""
        metadata_reader = getattr(context, "invocation_metadata", None)
        try:
            incoming_metadata = (
                tuple(metadata_reader() or ())
                if callable(metadata_reader) else ()
            )
        except Exception:
            incoming_metadata = ()
        incoming_trace_headers = {}
        for metadata_item in incoming_metadata:
            try:
                key, value = metadata_item
            except (TypeError, ValueError):
                continue
            if key == "traceparent":
                incoming_trace_headers[key] = value
        return validate_trace_context(incoming_trace_headers)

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
            resource_usage_supported=True,
            artifact_accounting_supported=True,
            artifact_lifecycle_hints_supported=True,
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
            lifecycle_hint = None
            if request.HasField("lifecycle_hint"):
                lifecycle_hint = {
                    transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_HOT: "HOT",
                    transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_WARM: "WARM",
                    transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_COLD: "COLD",
                }.get(request.lifecycle_hint)
                if lifecycle_hint is None:
                    raise TranscodeProviderError(
                        "INVALID_INPUT",
                        "lifecycle_hint must be HOT, WARM, or COLD.",
                    )
            resource_budget = (
                {
                    "max_cpu_seconds": request.resource_budget.max_cpu_seconds,
                    "max_memory_bytes": request.resource_budget.max_memory_bytes,
                }
                if request.HasField("resource_budget")
                else None
            )
            incoming_trace_context = self._trace_context_from_rpc(context)
            with workflow_span(
                    "workflow.provider.submit",
                    headers=incoming_trace_context,
                    kind=SpanKind.SERVER) as submit_span:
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
                    lifecycle_hint=lifecycle_hint,
                    trace_context=inject_trace_context(),
                )
                if submit_span is not None:
                    submit_span.set_attribute("job.id", result.job_id)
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
                    # The durable Job is accepted; the caller can recover by polling.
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
            incoming_trace_context = self._trace_context_from_rpc(context)
            with workflow_span(
                    "workflow.provider.status",
                    {"job.id": request.job_id},
                    headers=incoming_trace_context,
                    kind=SpanKind.SERVER):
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
            incoming_trace_context = self._trace_context_from_rpc(context)
            with workflow_span(
                    "workflow.provider.cancel",
                    {"job.id": request.job_id},
                    headers=incoming_trace_context,
                    kind=SpanKind.SERVER):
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
                    snapshot = self._service().get_status(
                        request.job_id, principal
                    )
                    status = _status_response(request.job_id, snapshot)
                    response.state = status.state
                    response.cancellation_requested = (
                        status.cancellation_requested
                    )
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
