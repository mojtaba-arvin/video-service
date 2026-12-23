"""gRPC contract and adapter tests for Transcode Provider v1."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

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
            "events": [
                {"occurred_at": "2026-12-23T09:00:00+00:00"},
                {"occurred_at": "2026-12-23T09:02:00+00:00"},
            ],
            "stages": [{
                "artifacts": [{
                    "type": "streaming_manifest",
                    "uri": "s3://deliverables/transcode/master.m3u8",
                    "status": "AVAILABLE",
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
        self.assertEqual(
            response.state,
            transcode_provider_pb2.TRANSCODE_STATE_COMPLETED,
        )
        self.assertEqual(response.reference_id, "caller-reference")
        self.assertEqual(
            response.outputs[0].uri,
            "s3://deliverables/transcode/master.m3u8",
        )
        self.assertGreater(response.created_at_unix_ms, 0)
        self.assertGreater(
            response.updated_at_unix_ms, response.created_at_unix_ms
        )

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


if __name__ == "__main__":
    unittest.main()
