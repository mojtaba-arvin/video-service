"""gRPC contract and adapter tests for Transcode Provider v1."""

import os
import unittest
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from video_streaming.security import AuthorizationError

try:
    import grpc
    from video_streaming.grpc.protos import (
        transcode_provider_pb2,
        transcode_provider_pb2_grpc,
    )
    from video_streaming.grpc.servicers.transcode_provider import (
        TranscodeProvider,
        _failed_job_error,
    )
    from video_streaming.workflows.tracing import SpanKind
    from video_streaming.workflows.transcode_provider import (
        TranscodeProviderError,
        get_supported_output_profiles,
    )
except ImportError:
    # Generated protobuf modules and grpcio are installed in the dedicated
    # integration lane. That lane must fail rather than silently skip.
    if os.environ.get("VIDEO_STREAMING_REQUIRE_GRPC_TESTS") == "1":
        raise
    grpc = None
    transcode_provider_pb2 = None
    transcode_provider_pb2_grpc = None
    TranscodeProvider = None
    get_supported_output_profiles = None


@unittest.skipIf(
    transcode_provider_pb2 is None or TranscodeProvider is None,
    "gRPC modules are generated in the dedicated integration job",
)
class TranscodeProviderGrpcTests(unittest.TestCase):
    def setUp(self):
        self.principal = SimpleNamespace(
            tenant_id="tenant-a",
            issuer="https://issuer.example.test/",
            subject="grpc-provider-test",
            scopes=frozenset({
                "video.jobs:create",
                "video.jobs:read",
                "video.jobs:cancel",
            }),
        )
        self.application = Mock()
        self.application.capabilities.return_value = {
            "provider_ready": True,
            "unavailable_reason": "",
            "durable_jobs_supported": True,
            "callback_supported": True,
            "callback_signing_supported": True,
            "tenant_max_active_jobs": 10,
            "tenant_max_submissions_per_minute": 30,
            "submission_rate_window_seconds": 60,
            "supported_profiles": tuple(
                profile for profile in get_supported_output_profiles()
                if profile.quality_name == "144p"
            ),
        }
        self.streaming = Mock()
        self.context = Mock()
        self.servicer = TranscodeProvider(
            self.streaming,
            application_service_factory=lambda: self.application,
        )
        self.principal_patch = patch(
            "video_streaming.grpc.servicers.transcode_provider.get_request_principal",
            return_value=self.principal,
        )
        self.scope_patch = patch(
            "video_streaming.grpc.servicers.transcode_provider.require_scope"
        )
        self.principal_patch.start()
        self.scope_patch.start()
        self.addCleanup(self.principal_patch.stop)
        self.addCleanup(self.scope_patch.stop)

    def profile_request(self):
        spec = next(
            item for item in get_supported_output_profiles()
            if item.codec == "h264"
            and item.packaging == "hls"
            and item.quality_name == "720p"
        )
        return transcode_provider_pb2.OutputProfile(
            codec=transcode_provider_pb2.TRANSCODE_CODEC_H264,
            width=spec.width,
            height=spec.height,
            video_bitrate_bps=spec.video_bitrate_bps,
            audio_bitrate_bps=spec.audio_bitrate_bps,
            packaging=transcode_provider_pb2.PACKAGING_FORMAT_HLS,
        )

    def test_proto_is_versioned_and_exposes_required_operations(self):
        usage = transcode_provider_pb2.OutputResourceUsage()
        request = transcode_provider_pb2.SubmitTranscodeRequest()
        artifact = transcode_provider_pb2.OutputArtifact()
        self.assertFalse(usage.HasField("cpu_seconds"))
        self.assertFalse(usage.HasField("gpu_seconds"))
        self.assertFalse(request.HasField("lifecycle_hint"))
        self.assertFalse(artifact.HasField("size_bytes"))
        self.assertFalse(artifact.HasField("checksum_sha256"))
        self.assertFalse(artifact.HasField("readback_verified"))
        self.assertFalse(artifact.HasField("lifecycle_hint"))
        self.assertEqual(
            transcode_provider_pb2.DESCRIPTOR.package,
            "video_service.provider.v1",
        )
        self.assertTrue(hasattr(
            transcode_provider_pb2_grpc, "TranscodeProviderStub"
        ))
        methods = {
            method.name
            for method in transcode_provider_pb2.DESCRIPTOR.services_by_name[
                "TranscodeProvider"
            ].methods
        }
        self.assertEqual(methods, {
            "GetCapabilities",
            "PlanOutputsV3",
            "SubmitTranscode",
            "GetTranscodeStatus",
            "CancelTranscode",
        })

    def test_capabilities_publish_only_verified_v1_profiles(self):
        response = self.servicer.GetCapabilities(
            transcode_provider_pb2.GetCapabilitiesRequest(
                tenant_id="tenant-a"
            ),
            self.context,
        )
        self.assertEqual(response.contract_version, "v1")
        self.assertEqual(response.compatibility_window_days, 365)
        self.assertEqual(response.deprecation_notice_days, 90)
        self.assertTrue(response.provider_ready)
        self.assertTrue(response.idempotency_supported)
        self.assertTrue(response.resource_usage_supported)
        self.assertTrue(response.artifact_accounting_supported)
        self.assertTrue(response.artifact_lifecycle_hints_supported)
        self.assertFalse(response.watch_supported)
        self.assertFalse(response.resource_budget_supported)
        self.assertTrue(response.callback_supported)
        self.assertTrue(response.callback_signing_supported)
        self.assertEqual(response.tenant_max_active_jobs, 10)
        self.assertEqual(response.tenant_max_submissions_per_minute, 30)
        self.assertEqual(response.submission_rate_window_seconds, 60)
        self.assertGreater(len(response.supported_profiles), 0)
        self.assertIn(
            transcode_provider_pb2.TRANSCODE_CODEC_AV1,
            response.unsupported_codecs,
        )
        self.assertIn(
            transcode_provider_pb2.TRANSCODE_CODEC_VP9,
            response.supported_codecs,
        )
        self.assertNotIn(
            transcode_provider_pb2.TRANSCODE_CODEC_VP9,
            response.unsupported_codecs,
        )
        self.assertIn(
            transcode_provider_pb2.TRANSCODE_CODEC_H264,
            response.supported_codecs,
        )
        self.assertIn(
            transcode_provider_pb2.TRANSCODE_CODEC_HEVC,
            response.supported_codecs,
        )
        self.assertIn(
            transcode_provider_pb2.PACKAGING_FORMAT_CMAF,
            response.unsupported_packaging_formats,
        )

    def test_submit_rejects_explicit_unspecified_lifecycle_hint(self):
        request = transcode_provider_pb2.SubmitTranscodeRequest(
            tenant_id="tenant-a",
            input_uri="s3://source/incoming/video.mp4",
            idempotency_key="client-key-lifecycle-hint",
            lifecycle_hint=(
                transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_UNSPECIFIED
            ),
        )
        request.output_profile.CopyFrom(self.profile_request())
        self.assertTrue(request.HasField("lifecycle_hint"))
        response = self.servicer.SubmitTranscode(request, self.context)
        self.assertTrue(response.HasField("error"))
        self.assertEqual(
            response.error.code,
            transcode_provider_pb2.TRANSCODE_ERROR_CODE_INVALID_INPUT,
        )
        self.application.submit.assert_not_called()

    def test_submit_returns_durable_job_id_and_actual_replay_state(self):
        job_id = "11111111-1111-4111-8111-111111111111"
        self.application.submit.return_value = SimpleNamespace(
            job_id=job_id, created=True
        )
        self.application.get_status.return_value = {
            "status": "RUNNING",
            "reference_id": "caller-reference",
            "events": [],
            "stages": [],
        }
        request = transcode_provider_pb2.SubmitTranscodeRequest(
            tenant_id="tenant-a",
            input_uri="s3://source/incoming/video.mp4",
            output_profile=self.profile_request(),
            idempotency_key="caller-idempotency-key",
        )

        response = self.servicer.SubmitTranscode(request, self.context)

        self.assertEqual(response.job_id, job_id)
        self.assertTrue(response.created)
        self.assertEqual(
            response.state,
            transcode_provider_pb2.TRANSCODE_STATE_RUNNING,
        )
        self.application.submit.assert_called_once()
        self.assertEqual(
            self.application.submit.call_args.kwargs["tenant_id"],
            "tenant-a",
        )

    def test_submit_propagates_only_valid_traceparent_to_application(self):
        job_id = "11111111-1111-4111-8111-111111111111"
        traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        self.context.invocation_metadata.return_value = (
            ("traceparent", traceparent),
            ("tracestate", "vendor=must-not-propagate"),
            ("authorization", "Bearer must-not-propagate"),
        )
        self.application.submit.return_value = SimpleNamespace(
            job_id=job_id, created=True
        )
        self.application.get_status.return_value = {
            "status": "QUEUED", "events": [], "stages": [],
        }
        request = transcode_provider_pb2.SubmitTranscodeRequest(
            tenant_id="tenant-a",
            input_uri="s3://source/incoming/video.mp4",
            output_profile=self.profile_request(),
            idempotency_key="caller-idempotency-key-trace",
        )
        child_traceparent = (
            "00-0123456789abcdef0123456789abcdef-fedcba9876543210-01"
        )
        with patch.dict(
            os.environ, {"WORKFLOW_TRACING_ENABLED": "true"}
        ), patch(
            "video_streaming.grpc.servicers.transcode_provider.inject_trace_context",
            return_value={"traceparent": child_traceparent},
        ):
            response = self.servicer.SubmitTranscode(request, self.context)
        self.assertEqual(response.job_id, job_id)
        propagated = self.application.submit.call_args.kwargs["trace_context"]
        self.assertEqual(set(propagated), {"traceparent"})
        self.assertEqual(propagated["traceparent"], child_traceparent)
        self.assertEqual(
            propagated["traceparent"].split("-")[1],
            traceparent.split("-")[1],
        )
        self.assertNotEqual(
            propagated["traceparent"].split("-")[2],
            traceparent.split("-")[2],
        )

    def test_submit_uses_unspecified_state_when_replay_status_is_unavailable(self):
        job_id = "11111111-1111-4111-8111-111111111111"
        self.application.submit.return_value = SimpleNamespace(
            job_id=job_id, created=False
        )
        self.application.get_status.side_effect = TranscodeProviderError(
            "PROVIDER_UNAVAILABLE",
            "The status repository is temporarily unavailable.",
            retryable=True,
        )
        request = transcode_provider_pb2.SubmitTranscodeRequest(
            tenant_id="tenant-a",
            input_uri="s3://source/incoming/video.mp4",
            output_profile=self.profile_request(),
            idempotency_key="caller-idempotency-key",
        )
        response = self.servicer.SubmitTranscode(request, self.context)
        self.assertEqual(response.job_id, job_id)
        self.assertFalse(response.created)
        self.assertEqual(
            response.state,
            transcode_provider_pb2.TRANSCODE_STATE_UNSPECIFIED,
        )

    def test_failed_job_error_does_not_use_a_recovered_prior_stage_attempt(self):
        error = _failed_job_error({
            "stages": [
                {"attempts": [{"error_code": "WORKER_LEASE_EXPIRED"}]},
                {"attempts": [{"error_code": "PACKAGE_PUBLICATION_FAILED"}]},
            ],
        })
        self.assertEqual(
            error.code,
            transcode_provider_pb2.TRANSCODE_ERROR_CODE_INTERNAL,
        )
        self.assertFalse(error.retryable)

    def test_status_returns_manifest_uri_state_and_timestamps(self):
        self.application.get_status.return_value = {
            "status": "FINISHED",
            "reference_id": "caller-reference",
            "metadata": {
                "lifecycle_hint": "HOT",
                "lifecycle_hint_source": "CALLER",
            },
            "events": [
                {"occurred_at": "2026-12-23T09:00:00+00:00"},
                {"occurred_at": "2026-12-23T09:02:00+00:00"},
            ],
            "stages": [{
                "operation": "video.playlist.package",
                "attempts": [{
                    "id": "artifact-attempt-1",
                    "number": 1,
                    "status": "SUCCEEDED",
                    "cpu_seconds": 1.0,
                    "peak_memory_bytes": 4096,
                    "metrics": {},
                }],
                "artifacts": [
                    {
                        "id": "manifest-artifact-1",
                        "attempt_id": "artifact-attempt-1",
                        "type": "streaming_manifest",
                        "uri": "s3://deliverables/transcode/master.m3u8",
                        "size_bytes": 1234,
                        "checksum_sha256": "a" * 64,
                        "status": "AVAILABLE",
                        "metadata": {
                            "readback_verified": True,
                            "measurement_source": "object_store_head_object",
                        },
                    },
                    {
                        "id": "media-artifact-1",
                        "attempt_id": "artifact-attempt-1",
                        "type": "media_file",
                        "uri": "s3://deliverables/transcode/segment-0001.m4s",
                        "size_bytes": 5678,
                        "checksum_sha256": "b" * 64,
                        "status": "AVAILABLE",
                        "metadata": {
                            "readback_verified": True,
                            "measurement_source": "object_store_head_object",
                        },
                    },
                ],
            }],
        }
        response = self.servicer.GetTranscodeStatus(
            transcode_provider_pb2.GetTranscodeStatusRequest(
                tenant_id="tenant-a",
                job_id="11111111-1111-4111-8111-111111111111",
            ),
            self.context,
        )
        self.assertEqual(
            response.state,
            transcode_provider_pb2.TRANSCODE_STATE_COMPLETED,
        )
        self.assertEqual(response.reference_id, "caller-reference")
        self.assertEqual(len(response.outputs), 2)
        manifest = response.outputs[0]
        self.assertEqual(
            manifest.uri,
            "s3://deliverables/transcode/master.m3u8",
        )
        self.assertEqual(manifest.artifact_id, "manifest-artifact-1")
        self.assertEqual(manifest.attempt_id, "artifact-attempt-1")
        self.assertEqual(manifest.size_bytes, 1234)
        self.assertEqual(manifest.checksum_sha256, "a" * 64)
        self.assertTrue(manifest.readback_verified)
        self.assertEqual(
            manifest.measurement_source, "object_store_head_object"
        )
        self.assertEqual(
            manifest.lifecycle_hint,
            transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_HOT,
        )
        self.assertEqual(
            manifest.lifecycle_hint_source,
            transcode_provider_pb2.ARTIFACT_LIFECYCLE_HINT_SOURCE_CALLER,
        )
        self.assertEqual(response.outputs[1].artifact_type, "media_file")
        self.assertEqual(response.outputs[1].size_bytes, 5678)
        self.assertGreater(response.created_at_unix_ms, 0)
        self.assertGreater(
            response.updated_at_unix_ms, response.created_at_unix_ms
        )

    def test_status_reports_per_output_usage_without_retry_double_counting(self):
        self.application.get_status.return_value = {
            "status": "FAILED",
            "reference_id": "usage-reference",
            "metadata": {
                "output_id": "output-0",
                "output_profile": {"encoder": "libx264"},
            },
            "stages": [
                {
                    "operation": "video.input.analyze",
                    "attempts": [{
                        "id": "probe-attempt",
                        "number": 1,
                        "status": "SUCCEEDED",
                        "cpu_seconds": 0.2,
                        "peak_memory_bytes": 1024,
                        "metrics": {"input_duration_seconds": 12.5},
                    }],
                    "artifacts": [],
                },
                {
                    "operation": "video.playlist.package",
                    "attempts": [
                        {
                            "id": "package-attempt-1",
                            "number": 1,
                            "status": "FAILED",
                            "cpu_seconds": 1.5,
                            "peak_memory_bytes": 4096,
                            "metrics": {},
                        },
                        {
                            "id": "package-attempt-2",
                            "number": 2,
                            "status": "SUCCEEDED",
                            "cpu_seconds": 2.5,
                            "peak_memory_bytes": 8192,
                            "metrics": {},
                        },
                    ],
                    "artifacts": [
                        {
                            "id": "old-manifest",
                            "attempt_id": "package-attempt-1",
                            "type": "streaming_manifest",
                            "logical_name": "output.manifest",
                            "uri": "s3://deliverables/old/master.m3u8",
                            "size_bytes": 100,
                            "status": "AVAILABLE",
                            "metadata": {"readback_verified": True},
                        },
                        {
                            "id": "new-manifest",
                            "attempt_id": "package-attempt-2",
                            "type": "streaming_manifest",
                            "logical_name": "output.manifest",
                            "uri": "s3://deliverables/new/master.m3u8",
                            "size_bytes": 120,
                            "status": "AVAILABLE",
                            "metadata": {"readback_verified": True},
                        },
                        {
                            "id": "new-segment",
                            "attempt_id": "package-attempt-2",
                            "type": "media_file",
                            "logical_name": "output.segment.0001",
                            "uri": "s3://deliverables/new/segment-0001.m4s",
                            "size_bytes": 900,
                            "status": "AVAILABLE",
                            "metadata": {"readback_verified": True},
                        },
                    ],
                },
                {
                    "operation": "video.output.publish",
                    "attempts": [{
                        "id": "publish-attempt",
                        "number": 1,
                        "status": "SUCCEEDED",
                        "cpu_seconds": 0.1,
                        "peak_memory_bytes": 2048,
                        "metrics": {},
                    }],
                    "artifacts": [{
                        "id": "published-manifest",
                        "attempt_id": "publish-attempt",
                        "type": "streaming_manifest",
                        "logical_name": "output.manifest",
                        "uri": "s3://deliverables/new/master.m3u8",
                        "size_bytes": 120,
                        "status": "AVAILABLE",
                        "metadata": {"readback_verified": True},
                    }],
                },
            ],
        }
        response = self.servicer.GetTranscodeStatus(
            transcode_provider_pb2.GetTranscodeStatusRequest(
                tenant_id="tenant-a",
                job_id="11111111-1111-4111-8111-111111111111",
            ),
            self.context,
        )
        usage = response.resource_usage
        self.assertEqual(usage.output_id, "output-0")
        self.assertAlmostEqual(usage.cpu_seconds, 4.3)
        self.assertEqual(usage.peak_rss_bytes, 8192)
        self.assertEqual(usage.output_bytes, 1020)
        self.assertEqual(usage.input_duration_seconds, 12.5)
        self.assertEqual(usage.encoder, "libx264")
        self.assertFalse(usage.HasField("gpu_seconds"))
        self.assertEqual(
            usage.coverage,
            transcode_provider_pb2.RESOURCE_USAGE_COVERAGE_PARTIAL,
        )
        self.assertEqual(
            set(usage.attempt_ids),
            {"probe-attempt", "package-attempt-1", "package-attempt-2", "publish-attempt"},
        )
        self.assertEqual(
            set(usage.artifact_ids), {"published-manifest", "new-segment"}
        )
        self.assertEqual(
            {item.artifact_id for item in response.outputs},
            {"published-manifest", "new-segment"},
        )
        self.assertIn("gpu_seconds", usage.unavailable_fields)

    def test_status_never_reports_unverified_output_bytes_as_measured(self):
        self.application.get_status.return_value = {
            "status": "COMPLETED",
            "metadata": {"output_profile": {"encoder": "libx264"}},
            "stages": [{
                "operation": "video.playlist.package",
                "attempts": [{
                    "id": "package-attempt",
                    "number": 1,
                    "status": "SUCCEEDED",
                    "cpu_seconds": 1.0,
                    "peak_memory_bytes": 4096,
                    "metrics": {},
                }],
                "artifacts": [{
                    "id": "unverified-manifest",
                    "attempt_id": "package-attempt",
                    "type": "streaming_manifest",
                    "logical_name": "output.manifest",
                    "uri": "s3://deliverables/output/master.m3u8",
                    "size_bytes": 100,
                    "status": "AVAILABLE",
                    "metadata": {"readback_verified": False},
                }],
            }],
        }
        response = self.servicer.GetTranscodeStatus(
            transcode_provider_pb2.GetTranscodeStatusRequest(
                tenant_id="tenant-a",
                job_id="11111111-1111-4111-8111-111111111111",
            ),
            self.context,
        )
        usage = response.resource_usage
        self.assertFalse(usage.HasField("output_bytes"))
        self.assertFalse(usage.HasField("gpu_seconds"))
        self.assertEqual(len(response.outputs), 1)
        self.assertFalse(response.outputs[0].HasField("size_bytes"))
        self.assertFalse(response.outputs[0].HasField("checksum_sha256"))
        self.assertTrue(response.outputs[0].HasField("readback_verified"))
        self.assertFalse(response.outputs[0].readback_verified)
        self.assertFalse(response.outputs[0].HasField("lifecycle_hint"))
        self.assertIn("output_bytes", usage.unavailable_fields)
        self.assertIn("input_duration_seconds", usage.unavailable_fields)

    def test_cancel_is_idempotent_and_signals_existing_worker_path(self):
        job_id = "11111111-1111-4111-8111-111111111111"
        self.application.cancel.return_value = SimpleNamespace(
            status="CANCEL_REQUESTED", requested=True
        )
        self.application.get_status.return_value = {
            "status": "CANCEL_REQUESTED",
            "reference_id": "caller-reference",
            "events": [],
            "stages": [],
        }
        response = self.servicer.CancelTranscode(
            transcode_provider_pb2.CancelTranscodeRequest(
                tenant_id="tenant-a", job_id=job_id
            ),
            self.context,
        )
        self.assertEqual(
            response.state,
            transcode_provider_pb2.TRANSCODE_STATE_CANCEL_REQUESTED,
        )
        self.assertTrue(response.requested)
        self.assertTrue(response.cancellation_requested)
        self.streaming._revoke_job.assert_called_once_with(job_id)

    def test_fake_engine_consumer_uses_published_grpc_stub_over_loopback(self):
        """Exercise the contract as a caller, not by invoking the servicer directly."""
        job_id = "11111111-1111-4111-8111-111111111111"
        self.application.submit.return_value = SimpleNamespace(
            job_id=job_id, created=True
        )
        self.application.get_status.return_value = {
            "status": "RUNNING",
            "reference_id": "engine-reference",
            "events": [],
            "stages": [],
        }

        server = grpc.server(ThreadPoolExecutor(max_workers=2))
        transcode_provider_pb2_grpc.add_TranscodeProviderServicer_to_server(
            self.servicer, server
        )
        port = server.add_insecure_port("127.0.0.1:0")
        self.assertGreater(port, 0)
        server.start()
        channel = grpc.insecure_channel("127.0.0.1:{}".format(port))
        try:
            stub = transcode_provider_pb2_grpc.TranscodeProviderStub(channel)
            capabilities = stub.GetCapabilities(
                transcode_provider_pb2.GetCapabilitiesRequest(
                    tenant_id="tenant-a"
                ),
                timeout=3,
            )
            self.assertEqual(capabilities.contract_version, "v1")
            self.assertTrue(capabilities.provider_ready)

            submitted = stub.SubmitTranscode(
                transcode_provider_pb2.SubmitTranscodeRequest(
                    tenant_id="tenant-a",
                    input_uri="s3://source/incoming/video.mp4",
                    output_profile=self.profile_request(),
                    idempotency_key="fake-engine-idempotency-key",
                    client_reference_id="fake-engine-request-001",
                ),
                timeout=3,
            )
            self.assertEqual(submitted.job_id, job_id)
            self.assertTrue(submitted.created)

            status = stub.GetTranscodeStatus(
                transcode_provider_pb2.GetTranscodeStatusRequest(
                    tenant_id="tenant-a", job_id=job_id
                ),
                timeout=3,
            )
            self.assertEqual(
                status.state,
                transcode_provider_pb2.TRANSCODE_STATE_RUNNING,
            )
            self.assertEqual(status.reference_id, "engine-reference")
        finally:
            channel.close()
            server.stop(grace=0).wait(timeout=3)

    def test_tenant_scoped_status_hides_cross_tenant_artifact_references(self):
        self.application.get_status.side_effect = TranscodeProviderError(
            "NOT_FOUND", "No transcode job exists for this tenant."
        )
        response = self.servicer.GetTranscodeStatus(
            transcode_provider_pb2.GetTranscodeStatusRequest(
                tenant_id="tenant-a",
                job_id="11111111-1111-4111-8111-111111111111",
            ),
            self.context,
        )
        self.assertEqual(
            response.error.code,
            transcode_provider_pb2.TRANSCODE_ERROR_CODE_NOT_FOUND,
        )
        self.assertEqual(
            response.job_id, "11111111-1111-4111-8111-111111111111"
        )
        self.assertEqual(response.reference_id, "")
        self.assertEqual(len(response.outputs), 0)

    def test_tenant_scoped_cancel_hides_cross_tenant_job_existence(self):
        self.application.cancel.side_effect = TranscodeProviderError(
            "NOT_FOUND", "No transcode job exists for this tenant."
        )
        response = self.servicer.CancelTranscode(
            transcode_provider_pb2.CancelTranscodeRequest(
                tenant_id="tenant-a",
                job_id="11111111-1111-4111-8111-111111111111",
            ),
            self.context,
        )
        self.assertEqual(
            response.error.code,
            transcode_provider_pb2.TRANSCODE_ERROR_CODE_NOT_FOUND,
        )
        self.assertEqual(
            response.job_id, "11111111-1111-4111-8111-111111111111"
        )
        self.assertFalse(response.requested)
        self.assertFalse(response.cancellation_requested)
        self.assertEqual(
            response.state,
            transcode_provider_pb2.TRANSCODE_STATE_UNSPECIFIED,
        )

    def test_status_and_cancel_create_tenant_scoped_server_spans(self):
        job_id = "11111111-1111-4111-8111-111111111111"
        traceparent = (
            "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        )
        self.application.get_status.return_value = {
            "status": "QUEUED",
            "reference_id": "caller-reference",
            "events": [],
            "stages": [],
        }
        self.application.cancel.return_value = SimpleNamespace(
            status="QUEUED", requested=False
        )
        spans = []

        @contextmanager
        def capture_span(name, attributes=None, headers=None, kind=None):
            spans.append((name, attributes, headers, kind))
            yield None

        with patch.object(
            self.servicer,
            "_trace_context_from_rpc",
            return_value={"traceparent": traceparent},
        ), patch(
            "video_streaming.grpc.servicers.transcode_provider.workflow_span",
            side_effect=capture_span,
        ):
            self.servicer.GetTranscodeStatus(
                transcode_provider_pb2.GetTranscodeStatusRequest(
                    tenant_id="tenant-a", job_id=job_id
                ),
                self.context,
            )
            self.servicer.CancelTranscode(
                transcode_provider_pb2.CancelTranscodeRequest(
                    tenant_id="tenant-a", job_id=job_id
                ),
                self.context,
            )

        self.assertEqual(
            [span[0] for span in spans],
            ["workflow.provider.status", "workflow.provider.cancel"],
        )
        for name, attributes, headers, kind in spans:
            self.assertEqual(attributes, {"job.id": job_id})
            self.assertEqual(headers, {"traceparent": traceparent})
            self.assertEqual(kind, SpanKind.SERVER)


    def test_cross_tenant_status_is_hidden_as_not_found(self):
        response = self.servicer.GetTranscodeStatus(
            transcode_provider_pb2.GetTranscodeStatusRequest(
                tenant_id="tenant-b",
                job_id="11111111-1111-4111-8111-111111111111",
            ),
            self.context,
        )
        self.assertEqual(
            response.error.code,
            transcode_provider_pb2.TRANSCODE_ERROR_CODE_NOT_FOUND,
        )
        self.application.get_status.assert_not_called()


    def test_plan_outputs_v3_delegates_to_shared_service_and_returns_canonical_document(self):
        principal = SimpleNamespace(
            tenant_id="tenant-a",
            scopes=frozenset({"video.plans:read"}),
        )
        service = Mock()
        document = {
            "schema_version": 3,
            "source_duration_ms": 30000,
            "plans": [],
        }
        service.plan.return_value = {
            "id": "plan-outputs-v3-record",
            "project_id": "project-1",
            "source_asset_id": "asset-1",
            "source_ref_sha256": "a" * 64,
            "request_key": "client-request-1",
            "request_hash": "b" * 64,
            "model_version": "pareto-v3",
            "plan_digest": "c" * 64,
            "document": document,
            "created": True,
        }
        self.servicer._plan_outputs_v3_service_factory = lambda: service
        request = transcode_provider_pb2.PlanOutputsV3Request(
            tenant_id="tenant-a",
            project_id="project-1",
            source_asset_id="asset-1",
            idempotency_key="client-request-1",
            preferences=transcode_provider_pb2.PlanOutputsV3Preferences(
                allowed_codecs=[transcode_provider_pb2.TRANSCODE_CODEC_AV1],
                allowed_packaging_formats=[transcode_provider_pb2.PACKAGING_FORMAT_HLS],
                max_width=1920,
                max_height=1080,
                max_bitrate_bps=5000000,
                allow_hardware=False,
            ),
        )
        with patch.object(self.servicer, "_principal", return_value=principal):
            response = self.servicer.PlanOutputsV3(request, self.context)

        self.assertFalse(response.HasField("error"))
        self.assertEqual(response.plan_outputs_v3_id, "plan-outputs-v3-record")
        self.assertEqual(response.plan_digest, "c" * 64)
        self.assertEqual(response.schema_version, 3)
        self.assertTrue(response.created)
        self.assertEqual(
            response.document_json,
            '{"plans":[],"schema_version":3,"source_duration_ms":30000}',
        )
        service.plan.assert_called_once_with(
            principal=principal,
            project_id="project-1",
            source_asset_id="asset-1",
            request_key="client-request-1",
            preferences={
                "allowed_codecs": ["av1"],
                "allowed_packaging_formats": ["hls"],
                "max_width": 1920,
                "max_height": 1080,
                "max_bitrate_bps": 5000000,
                "allow_hardware": False,
            },
            trace_id="",
        )

    def test_plan_outputs_v3_rejects_missing_scope_before_calling_planner(self):
        principal = SimpleNamespace(
            tenant_id="tenant-a",
            scopes=frozenset({"video.jobs:create"}),
        )
        service = Mock()
        self.servicer._plan_outputs_v3_service_factory = lambda: service
        request = transcode_provider_pb2.PlanOutputsV3Request(
            tenant_id="tenant-a",
            project_id="project-1",
            source_asset_id="asset-1",
            idempotency_key="client-request-1",
        )
        with patch.object(self.servicer, "_principal", return_value=principal), patch(
            "video_streaming.grpc.servicers.transcode_provider.require_scope",
            side_effect=AuthorizationError("missing provider scope"),
        ):
            response = self.servicer.PlanOutputsV3(request, self.context)
        self.assertEqual(
            response.error.code,
            transcode_provider_pb2.TRANSCODE_ERROR_CODE_PERMISSION_DENIED,
        )
        service.plan.assert_not_called()

    def test_plan_outputs_v3_hides_tenant_mismatch_and_rejects_unknown_enum_values(self):
        principal = SimpleNamespace(
            tenant_id="tenant-a",
            scopes=frozenset({"video.plans:read"}),
        )
        service = Mock()
        self.servicer._plan_outputs_v3_service_factory = lambda: service
        mismatch = transcode_provider_pb2.PlanOutputsV3Request(
            tenant_id="tenant-b",
            project_id="project-1",
            source_asset_id="asset-1",
            idempotency_key="client-request-1",
        )
        with patch.object(self.servicer, "_principal", return_value=principal):
            mismatch_response = self.servicer.PlanOutputsV3(mismatch, self.context)
        self.assertEqual(
            mismatch_response.error.code,
            transcode_provider_pb2.TRANSCODE_ERROR_CODE_PERMISSION_DENIED,
        )
        service.plan.assert_not_called()

        invalid_preference = transcode_provider_pb2.PlanOutputsV3Request(
            tenant_id="tenant-a",
            project_id="project-1",
            source_asset_id="asset-1",
            idempotency_key="client-request-1",
            preferences=transcode_provider_pb2.PlanOutputsV3Preferences(
                allowed_codecs=[999],
            ),
        )
        with patch.object(self.servicer, "_principal", return_value=principal):
            invalid_response = self.servicer.PlanOutputsV3(
                invalid_preference, self.context
            )
        self.assertEqual(
            invalid_response.error.code,
            transcode_provider_pb2.TRANSCODE_ERROR_CODE_INVALID_INPUT,
        )
        service.plan.assert_not_called()


    def test_plan_outputs_v3_maps_real_canonical_planner_document_on_create_and_replay(self):
        try:
            from test_plan_outputs_v3_repository import plan_document
        except ImportError:
            from video_streaming.tests.test_plan_outputs_v3_repository import plan_document

        document = plan_document()
        result = {
            "id": "plan-outputs-v3-record",
            "project_id": "project-1",
            "source_asset_id": "asset-1",
            "source_ref_sha256": "a" * 64,
            "request_key": "client-request-1",
            "request_hash": "b" * 64,
            "model_version": document["model_version"],
            "plan_digest": document["plan_digest"],
            "document": document,
            "created": True,
        }
        created = transcode_provider_pb2.PlanOutputsV3Response()
        TranscodeProvider._plan_outputs_v3_response(created, result)
        self.assertEqual(len(created.plans), 2)
        for actual, canonical in zip(created.plans, document["plans"]):
            self.assertEqual(actual.execution_path, canonical["execution_path"])
            self.assertEqual(actual.preset, canonical["preset"])
            self.assertEqual(actual.width, canonical["width"])
            self.assertEqual(actual.height, canonical["height"])
            self.assertEqual(actual.base_kbps, canonical["base_kbps"])
            self.assertEqual(len(actual.shot_plans), len(canonical["shots"]))
            for actual_shot, canonical_shot in zip(actual.shot_plans, canonical["shots"]):
                self.assertEqual(actual_shot.shot_id, canonical_shot["shot_id"])
                self.assertEqual(actual_shot.complexity_score, canonical_shot["complexity_score"])
                self.assertEqual(actual_shot.estimated_bytes, canonical_shot["estimated_bytes"])

        replay_result = dict(result, created=False)
        replay = transcode_provider_pb2.PlanOutputsV3Response()
        TranscodeProvider._plan_outputs_v3_response(replay, replay_result)
        self.assertFalse(replay.created)
        self.assertEqual(
            [plan.SerializeToString() for plan in replay.plans],
            [plan.SerializeToString() for plan in created.plans],
        )


if __name__ == "__main__":
    unittest.main()
