"""Tests for the external Transcode Provider application adapter."""

import hashlib
import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from video_streaming.security import AuthorizationError, RequestPrincipal
from video_streaming.workflows.domain import (
    ProviderAdmissionCapacityExceeded,
    TenantQuotaExceeded,
    TenantSubmissionRateExceeded,
)
from video_streaming.workflows.transcode_provider import (
    TranscodeProviderApplicationService,
    TranscodeProviderError,
    _bitrate_to_bps,
    get_supported_output_profiles,
    get_verified_output_profiles,
    parse_s3_uri,
    resolve_output_profile,
)


class TranscodeProviderApplicationTests(unittest.TestCase):
    def test_ffmpeg_bitrate_suffixes_are_converted_to_bits_per_second(self):
        self.assertEqual(_bitrate_to_bps("95k"), 95 * 1024)
        self.assertEqual(_bitrate_to_bps("1.5M"), int(1.5 * 1024 * 1024))
        self.assertEqual(_bitrate_to_bps(320 * 1024), 320 * 1024)
        with self.assertRaises(ValueError):
            _bitrate_to_bps("95kbps")
        with self.assertRaises(ValueError):
            _bitrate_to_bps("0k")

    def test_supported_profile_bitrates_match_source_quality_values(self):
        profile = next(
            item for item in get_supported_output_profiles()
            if item.codec == "h264" and item.packaging == "hls"
            and item.quality_name == "144p"
        )
        self.assertEqual(profile.video_bitrate_bps, 95 * 1024)
        self.assertEqual(profile.audio_bitrate_bps, 64 * 1024)

    def setUp(self):
        self.principal = RequestPrincipal(
            tenant_id="tenant-a",
            issuer="https://issuer.example.test/",
            subject="provider-test",
            scopes=frozenset({"video.jobs:create"}),
            roles=frozenset(),
            authentication_method="bearer",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        self.repository = Mock()
        self.repository.find_idempotent_job.return_value = None
        self.repository.count_active_provider_jobs.return_value = 0
        self.repository.get_tenant_job_quota_policy.return_value = {
            "max_active_jobs": 10,
            "max_submissions_per_minute": 30,
        }
        self.config = SimpleNamespace(
            WORKFLOW_DURABLE_DISPATCH_ENABLED=True,
            TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED=True,
            WORKFLOW_PROVIDER_MAX_ACTIVE_JOBS=100,
            WEBHOOK_ALLOW_LOOPBACK_CALLBACKS=False,
        )
        self.service = TranscodeProviderApplicationService(
            repository=self.repository,
            config=self.config,
            secret_key_provider_factory=lambda: object(),
        )
        self.profile = next(
            profile for profile in get_supported_output_profiles()
            if profile.codec == "h264"
            and profile.packaging == "hls"
            and profile.quality_name == "720p"
        )
        self.profile_request = {
            "codec": self.profile.codec,
            "packaging": self.profile.packaging,
            "width": self.profile.width,
            "height": self.profile.height,
            "video_bitrate_bps": self.profile.video_bitrate_bps,
            "audio_bitrate_bps": self.profile.audio_bitrate_bps,
        }
        self.verified_profiles_patch = patch(
            "video_streaming.workflows.transcode_provider.get_verified_output_profiles",
            return_value=(self.profile,),
        )
        self.verified_profiles_patch.start()
        self.addCleanup(self.verified_profiles_patch.stop)

    def provider_patches(self):
        return (
            patch(
                "video_streaming.workflows.transcode_provider._tenant_storage_entries",
                return_value=[{
                    "bucket": "deliverables",
                    "prefix": "tenant-a/",
                }],
            ),
            patch(
                "video_streaming.workflows.transcode_provider.authorize_tenant_storage_reference"
            ),
        )

    def test_verified_profile_loader_uses_service_config_and_clock(self):
        candidate = next(iter(get_supported_output_profiles()))
        with patch(
            "video_streaming.workflows.worker_capability_registry.load_verified_runtime_capabilities",
            return_value=[{
                "profile_id": candidate.profile_id,
                "codec": candidate.codec,
                "encoder": candidate.video_codec,
                "width": candidate.width,
                "height": candidate.height,
                "pixel_format": "yuv420p",
                "packaging": candidate.packaging,
                "path": "software",
                "status": "verified",
                "smoke_test_id": "a" * 64,
            }],
        ) as loader:
            profiles = get_verified_output_profiles(
                config=self.config,
                now_unix=1234,
            )
        self.assertEqual(profiles, (candidate,))
        loader.assert_called_once_with(config=self.config, now_unix=1234)

    def test_s3_uri_parser_accepts_only_object_references(self):
        self.assertEqual(
            parse_s3_uri("s3://source/incoming/video%20one.mp4"),
            ("source", "incoming/video one.mp4"),
        )
        for invalid in (
            "",
            "https://source/incoming/video.mp4",
            "s3://source",
            "s3://source/",
            "s3://user@source/key",
            "s3://source/key?versionId=1",
            "s3://source/key#fragment",
            "s3://source//key",
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(TranscodeProviderError) as raised:
                    parse_s3_uri(invalid)
                self.assertEqual(raised.exception.code, "INVALID_INPUT")

    def test_verified_profile_projection_requires_exact_smoke_evidence(self):
        candidate = next(
            profile for profile in get_supported_output_profiles()
            if profile.profile_id == "h264-hls-144p"
        )
        records = [
            {
                "profile_id": "h264-hls-144p",
                "codec": "h264",
                "encoder": "libx264",
                "width": candidate.width,
                "height": candidate.height,
                "pixel_format": "yuv420p",
                "packaging": "hls",
                "path": "software",
                "status": "verified",
                "smoke_test_id": "a" * 64,
            },
            {
                "profile_id": "hevc-hls-144p",
                "codec": "hevc",
                "encoder": "libx265",
                "width": 256,
                "height": 144,
                "pixel_format": "yuv420p",
                "packaging": "hls",
                "path": "software",
                "status": "unprobed",
                "smoke_test_id": "b" * 64,
            },
            {
                "profile_id": "vp9-hls-144p",
                "codec": "vp9",
                "encoder": "libx264",
                "width": 256,
                "height": 144,
                "pixel_format": "yuv420p",
                "packaging": "hls",
                "path": "software",
                "status": "verified",
                "smoke_test_id": "c" * 64,
            },
            {
                "profile_id": "h264-dash-144p",
                "codec": "h264",
                "encoder": "libx264",
                "width": 256,
                "height": 144,
                "pixel_format": "yuv420p",
                "packaging": "dash",
                "path": "software",
                "status": "verified",
                "smoke_test_id": "not-a-digest",
            },
            {
                "profile_id": "not-a-provider-profile",
                "codec": "h264",
                "encoder": "libx264",
                "width": 256,
                "height": 144,
                "pixel_format": "yuv420p",
                "packaging": "hls",
                "path": "software",
                "status": "verified",
                "smoke_test_id": "d" * 64,
            },
        ]
        with patch(
            "video_streaming.workflows.worker_capability_registry.load_verified_runtime_capabilities",
            return_value=records,
        ):
            self.assertEqual(get_verified_output_profiles(), (candidate,))

    def test_profile_registry_is_source_backed_and_rejects_av1_and_cmaf(self):
        profiles = get_supported_output_profiles()
        self.assertTrue(profiles)
        self.assertTrue(any(
            item.codec == "h264" and item.packaging == "hls"
            for item in profiles
        ))
        self.assertTrue(any(
            item.codec == "hevc" and item.packaging == "dash"
            for item in profiles
        ))
        with self.assertRaises(TranscodeProviderError) as codec_error:
            resolve_output_profile("av1", "hls", 1280, 720, 1_000_000)
        self.assertEqual(codec_error.exception.code, "INVALID_INPUT")
        with self.assertRaises(TranscodeProviderError) as packaging_error:
            resolve_output_profile("h264", "cmaf", 1280, 720, 1_000_000)
        self.assertEqual(packaging_error.exception.code, "INVALID_INPUT")

    @patch("video_streaming.workflows.transcode_provider.build_vod_execution_plan")
    @patch("video_streaming.workflows.transcode_provider.SubmitJobService")
    def test_submit_uses_durable_plan_tenant_storage_and_idempotency(
        self, submit_service_class, build_plan
    ):
        build_plan.return_value = {"schema_version": 1, "workflow_name": "video.vod", "workflow_version": "1", "job_id": "job-test", "nodes": []}
        submit_service_class.return_value.execute.return_value = SimpleNamespace(
            job_id="job-accepted", created=True
        )
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization as authorize:
            result = self.service.submit(
                principal=self.principal,
                tenant_id="tenant-a",
                input_uri="s3://source/incoming/video.mp4",
                output_profile=self.profile_request,
                idempotency_key="client-key-001",
                client_reference_id="catalog-ingest-42",
                lifecycle_hint="HOT",
            )

        self.assertEqual(result.job_id, "job-accepted")
        self.assertTrue(result.created)
        command = submit_service_class.return_value.execute.call_args.args[0]
        self.assertEqual(command.execution_backend, "durable_vod_v1")
        self.assertTrue(command.enqueue_dispatch)
        self.assertEqual(command.global_active_job_limit, 100)
        self.assertTrue(command.idempotency_key.startswith("provider:"))
        self.assertEqual(len(command.idempotency_key), len("provider:") + 64)
        self.assertNotEqual(command.idempotency_key, "client-key-001")
        self.assertEqual(command.reference_id, "catalog-ingest-42")
        self.assertEqual(command.secret_envelopes, ())
        self.assertEqual(
            command.metadata["provider_contract_version"], "v1"
        )
        self.assertEqual(command.metadata["lifecycle_hint"], "HOT")
        self.assertEqual(command.metadata["lifecycle_hint_source"], "CALLER")
        self.assertEqual(
            command.metadata["result_details"]["no_watermarked_playlists_ids"],
            ["p0"],
        )
        self.assertEqual(command.execution_plan, build_plan.return_value)
        self.assertRegex(command.request_hash, re.compile(r"^[0-9a-f]{64}$"))
        self.assertTrue(command.outbox_dedupe_key.startswith("workflow.dispatch:"))
        self.assertEqual(authorize.call_count, 2)
        output_reference = authorize.call_args_list[0].args
        self.assertEqual(output_reference[1], "deliverables")
        self.assertIn("tenant-a/transcode-provider/v1/", output_reference[2])
        self.assertTrue(output_reference[2].endswith("/master.m3u8"))

    @patch("video_streaming.workflows.transcode_provider.build_vod_execution_plan")
    @patch("video_streaming.workflows.transcode_provider.SubmitJobService")
    def test_omitted_lifecycle_hint_preserves_legacy_idempotency_fingerprint(
        self, submit_service_class, build_plan
    ):
        build_plan.return_value = {"schema_version": 1, "workflow_name": "video.vod", "workflow_version": "1", "job_id": "job-test", "nodes": []}
        submit_service_class.return_value.execute.return_value = SimpleNamespace(
            job_id="job-without-lifecycle-hint", created=True
        )
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization:
            self.service.submit(
                principal=self.principal,
                tenant_id="tenant-a",
                input_uri="s3://source/incoming/video.mp4",
                output_profile=self.profile_request,
                idempotency_key="legacy-client-key",
                client_reference_id="catalog-ingest-42",
            )
        command = submit_service_class.return_value.execute.call_args.args[0]
        legacy_fingerprint = {
            "contract_version": "v1",
            "tenant_id": "tenant-a",
            "input": {"bucket": "source", "key": "incoming/video.mp4"},
            "profile": self.profile.to_contract_dict(),
            "callback_url_sha256": None,
            "callback_signing_secret_sha256": None,
            "reference_id": "catalog-ingest-42",
        }
        expected = hashlib.sha256(json.dumps(
            legacy_fingerprint,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        self.assertEqual(command.request_hash, expected)
        self.assertNotIn("lifecycle_hint", command.metadata)

    def test_submit_rejects_unknown_lifecycle_hint(self):
        with self.assertRaises(TranscodeProviderError) as caught:
            self.service.submit(
                principal=self.principal,
                tenant_id="tenant-a",
                input_uri="s3://source/incoming/video.mp4",
                output_profile=self.profile_request,
                idempotency_key="client-key-invalid-hint",
                lifecycle_hint="ROOM_TEMPERATURE",
            )
        self.assertEqual(caught.exception.code, "INVALID_INPUT")
        self.repository.find_idempotent_job.assert_not_called()

    @patch("video_streaming.workflows.transcode_provider.build_vod_execution_plan")
    @patch("video_streaming.workflows.transcode_provider.SubmitJobService")
    def test_lifecycle_hint_changes_request_fingerprint(
        self, submit_service_class, build_plan
    ):
        build_plan.return_value = {"schema_version": 1, "workflow_name": "video.vod", "workflow_version": "1", "job_id": "job-test", "nodes": []}
        submit_service_class.return_value.execute.return_value = SimpleNamespace(
            job_id="job-lifecycle-hint", created=True
        )
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization:
            self.service.submit(
                principal=self.principal,
                tenant_id="tenant-a",
                input_uri="s3://source/incoming/video.mp4",
                output_profile=self.profile_request,
                idempotency_key="same-idempotency-key",
                lifecycle_hint="HOT",
            )
            hot_hash = submit_service_class.return_value.execute.call_args_list[
                0
            ].args[0].request_hash
            self.service.submit(
                principal=self.principal,
                tenant_id="tenant-a",
                input_uri="s3://source/incoming/video.mp4",
                output_profile=self.profile_request,
                idempotency_key="same-idempotency-key",
                lifecycle_hint="COLD",
            )
            cold_hash = submit_service_class.return_value.execute.call_args_list[
                1
            ].args[0].request_hash
        self.assertNotEqual(hot_hash, cold_hash)

    @patch("video_streaming.workflows.transcode_provider.build_vod_execution_plan")
    @patch("video_streaming.workflows.transcode_provider.prepare_secret")
    @patch("video_streaming.workflows.transcode_provider.resolve_webhook_target")
    @patch("video_streaming.workflows.transcode_provider.SubmitJobService")
    def test_callback_url_and_signing_secret_are_encrypted_and_referenced(
        self, submit_service_class, resolve_target, prepare, build_plan
    ):
        build_plan.return_value = {"schema_version": 1, "workflow_name": "video.vod", "workflow_version": "1", "job_id": "job-test", "nodes": []}
        submit_service_class.return_value.execute.return_value = SimpleNamespace(
            job_id="job-callback", created=True
        )
        prepare.side_effect = [
            SimpleNamespace(secret_id="callback-secret-ref"),
            SimpleNamespace(secret_id="signing-secret-ref"),
        ]
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization:
            self.service.submit(
                principal=self.principal,
                tenant_id="tenant-a",
                input_uri="s3://source/incoming/video.mp4",
                output_profile=self.profile_request,
                idempotency_key="client-key-callback",
                callback_url="https://callback.example.test/transcode",
                callback_signing_secret="s" * 32,
            )

        self.assertEqual(prepare.call_count, 2)
        plan_kwargs = build_plan.call_args.kwargs
        self.assertEqual(
            plan_kwargs["webhook_secret_ref"], "callback-secret-ref"
        )
        self.assertEqual(
            plan_kwargs["webhook_signing_secret_ref"], "signing-secret-ref"
        )
        command = submit_service_class.return_value.execute.call_args.args[0]
        self.assertEqual(len(command.secret_envelopes), 2)
        self.assertNotIn(
            "https://callback.example.test/transcode",
            repr(command.metadata),
        )
        self.assertNotIn("s" * 32, repr(command.metadata))

    @patch("video_streaming.workflows.transcode_provider.build_vod_execution_plan")
    @patch("video_streaming.workflows.transcode_provider.SubmitJobService")
    def test_idempotency_key_is_scoped_to_authenticated_caller(
        self, submit_service_class, build_plan
    ):
        build_plan.return_value = {"schema_version": 1, "workflow_name": "video.vod", "workflow_version": "1", "job_id": "job-test", "nodes": []}
        submit_service_class.return_value.execute.return_value = SimpleNamespace(
            job_id="job-accepted", created=True
        )
        other_principal = RequestPrincipal(
            tenant_id="tenant-a",
            issuer="https://issuer.example.test/",
            subject="different-caller",
            scopes=frozenset({"video.jobs:create"}),
            roles=frozenset(),
            authentication_method="bearer",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization:
            for principal in (self.principal, other_principal):
                self.service.submit(
                    principal=principal,
                    tenant_id="tenant-a",
                    input_uri="s3://source/incoming/video.mp4",
                    output_profile=self.profile_request,
                    idempotency_key="shared-client-key",
                )
        commands = [
            call.args[0]
            for call in submit_service_class.return_value.execute.call_args_list
        ]
        self.assertEqual(len(commands), 2)
        self.assertNotEqual(
            commands[0].idempotency_key, commands[1].idempotency_key
        )

    def test_accepted_replay_precedes_mutable_storage_and_callback_dependencies(self):
        self.repository.find_idempotent_job.return_value = "job-existing"
        with patch(
            "video_streaming.workflows.transcode_provider.get_verified_output_profiles",
            return_value=(),
        ) as verified_profiles:
            with patch(
                "video_streaming.workflows.transcode_provider._tenant_storage_entries",
                return_value=[{"bucket": "deliverables", "prefix": "tenant-a/"}],
            ) as storage_entries:
                with patch(
                    "video_streaming.workflows.transcode_provider.authorize_tenant_storage_reference"
                ) as authorize:
                    with patch(
                        "video_streaming.workflows.transcode_provider.resolve_webhook_target"
                    ) as resolve_callback:
                        with patch(
                            "video_streaming.workflows.transcode_provider.prepare_secret"
                        ) as prepare:
                            result = self.service.submit(
                                    principal=self.principal,
                                    tenant_id="tenant-a",
                                    input_uri="s3://source/incoming/video.mp4",
                                    output_profile=self.profile_request,
                                    idempotency_key="client-key-replay",
                                    callback_url="https://callback.example.test/transcode",
                                    callback_signing_secret="s" * 32,
                                )
        self.assertEqual(result.job_id, "job-existing")
        self.assertFalse(result.created)
        verified_profiles.assert_not_called()
        storage_entries.assert_not_called()
        authorize.assert_not_called()
        resolve_callback.assert_not_called()
        prepare.assert_not_called()
        self.repository.find_idempotent_job.assert_called_once()

    @patch("video_streaming.workflows.transcode_provider.build_vod_execution_plan")
    @patch("video_streaming.workflows.transcode_provider.SubmitJobService")
    def test_rolling_submission_limit_is_retryable(
        self, submit_service_class, build_plan
    ):
        build_plan.return_value = {"schema_version": 1, "workflow_name": "video.vod", "workflow_version": "1", "job_id": "job-test", "nodes": []}
        submit_service_class.return_value.execute.side_effect = (
            TenantSubmissionRateExceeded("rate window full")
        )
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization:
            with self.assertRaises(TranscodeProviderError) as raised:
                self.service.submit(
                    principal=self.principal,
                    tenant_id="tenant-a",
                    input_uri="s3://source/incoming/video.mp4",
                    output_profile=self.profile_request,
                    idempotency_key="client-key-rate",
                )
        self.assertEqual(raised.exception.code, "RESOURCE_EXCEEDED")
        self.assertTrue(raised.exception.retryable)

    @patch("video_streaming.workflows.transcode_provider.build_vod_execution_plan")
    @patch("video_streaming.workflows.transcode_provider.SubmitJobService")
    def test_provider_global_saturation_maps_to_retryable_unavailable(
        self, submit_service_class, build_plan
    ):
        build_plan.return_value = {"schema_version": 1, "workflow_name": "video.vod", "workflow_version": "1", "job_id": "job-test", "nodes": []}
        submit_service_class.return_value.execute.side_effect = (
            ProviderAdmissionCapacityExceeded("provider queue full")
        )
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization:
            with self.assertRaises(TranscodeProviderError) as raised:
                self.service.submit(
                    principal=self.principal,
                    tenant_id="tenant-a",
                    input_uri="s3://source/incoming/video.mp4",
                    output_profile=self.profile_request,
                    idempotency_key="client-key-provider-capacity",
                )
        self.assertEqual(raised.exception.code, "PROVIDER_UNAVAILABLE")
        self.assertTrue(raised.exception.retryable)
        self.assertIn("bounded backoff", raised.exception.message)

    def test_missing_provider_global_limit_fails_readiness(self):
        self.config.WORKFLOW_PROVIDER_MAX_ACTIVE_JOBS = 0
        storage_entries, _storage_authorization = self.provider_patches()
        with storage_entries:
            capabilities = self.service.capabilities(
                self.principal, "tenant-a"
            )
        self.assertFalse(capabilities["provider_ready"])
        self.assertIn(
            "provider-wide active Job limit is not configured",
            capabilities["unavailable_reason"],
        )

    @patch("video_streaming.workflows.transcode_provider.build_vod_execution_plan")
    @patch("video_streaming.workflows.transcode_provider.SubmitJobService")
    def test_active_job_quota_rejection_is_retryable(
        self, submit_service_class, build_plan
    ):
        build_plan.return_value = {"schema_version": 1, "workflow_name": "video.vod", "workflow_version": "1", "job_id": "job-test", "nodes": []}
        submit_service_class.return_value.execute.side_effect = (
            TenantQuotaExceeded("active quota full")
        )
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization:
            with self.assertRaises(TranscodeProviderError) as raised:
                self.service.submit(
                    principal=self.principal,
                    tenant_id="tenant-a",
                    input_uri="s3://source/incoming/video.mp4",
                    output_profile=self.profile_request,
                    idempotency_key="client-key-active-quota",
                )
        self.assertEqual(raised.exception.code, "RESOURCE_EXCEEDED")
        self.assertTrue(raised.exception.retryable)

    def test_submission_rejects_profiles_without_fresh_worker_verification(self):
        unverified = next(
            item for item in get_supported_output_profiles()
            if item.codec == "hevc"
        )
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization:
            with self.assertRaises(TranscodeProviderError) as raised:
                self.service.submit(
                    principal=self.principal,
                    tenant_id="tenant-a",
                    input_uri="s3://source/incoming/video.mp4",
                    output_profile={
                        "codec": unverified.codec,
                        "packaging": unverified.packaging,
                        "width": unverified.width,
                        "height": unverified.height,
                        "video_bitrate_bps": unverified.video_bitrate_bps,
                        "audio_bitrate_bps": unverified.audio_bitrate_bps,
                    },
                    idempotency_key="client-key-unverified-profile",
                )
        self.assertEqual(raised.exception.code, "INVALID_INPUT")

    def test_submission_fails_closed_when_worker_capabilities_are_stale(self):
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization:
            with patch(
                "video_streaming.workflows.transcode_provider.get_verified_output_profiles",
                return_value=(),
            ):
                with self.assertRaises(TranscodeProviderError) as raised:
                    self.service.submit(
                        principal=self.principal,
                        tenant_id="tenant-a",
                        input_uri="s3://source/incoming/video.mp4",
                        output_profile=self.profile_request,
                        idempotency_key="client-key-stale-capabilities",
                    )
        self.assertEqual(raised.exception.code, "PROVIDER_UNAVAILABLE")
        self.assertTrue(raised.exception.retryable)

    def test_resource_budget_is_rejected_instead_of_silently_ignored(self):
        storage_entries, _storage_authorization = self.provider_patches()
        with storage_entries:
            with self.assertRaises(TranscodeProviderError) as raised:
                self.service.submit(
                    principal=self.principal,
                    tenant_id="tenant-a",
                    input_uri="s3://source/incoming/video.mp4",
                    output_profile=self.profile_request,
                    idempotency_key="client-key-budget",
                    resource_budget={
                        "max_cpu_seconds": 300,
                        "max_memory_bytes": 2 * 1024 * 1024 * 1024,
                    },
                )
        self.assertEqual(raised.exception.code, "RESOURCE_EXCEEDED")

    def test_signing_secret_requires_callback_url(self):
        storage_entries, _storage_authorization = self.provider_patches()
        with storage_entries:
            with self.assertRaises(TranscodeProviderError) as raised:
                self.service.submit(
                    principal=self.principal,
                    tenant_id="tenant-a",
                    input_uri="s3://source/incoming/video.mp4",
                    output_profile=self.profile_request,
                    idempotency_key="client-key-signing",
                    callback_signing_secret="s" * 32,
                )
        self.assertEqual(raised.exception.code, "INVALID_INPUT")

    def test_capabilities_report_provider_and_callback_readiness(self):
        storage_entries, _storage_authorization = self.provider_patches()
        with storage_entries:
            capabilities = self.service.capabilities(
                self.principal, "tenant-a"
            )
        self.assertTrue(capabilities["provider_ready"])
        self.assertTrue(capabilities["durable_jobs_supported"])
        self.assertTrue(capabilities["callback_supported"])
        self.assertTrue(capabilities["callback_signing_supported"])
        self.assertEqual(capabilities["tenant_max_active_jobs"], 10)
        self.assertEqual(capabilities["tenant_max_submissions_per_minute"], 30)
        self.assertEqual(capabilities["submission_rate_window_seconds"], 60)
        self.assertEqual(
            capabilities["supported_profiles"], (self.profile,)
        )

    def test_capabilities_report_provider_global_saturation(self):
        self.repository.count_active_provider_jobs.return_value = 100
        storage_entries, _storage_authorization = self.provider_patches()
        with storage_entries:
            capabilities = self.service.capabilities(
                self.principal, "tenant-a"
            )
        self.assertFalse(capabilities["provider_ready"])
        self.assertIn(
            "provider-wide active Job capacity is saturated",
            capabilities["unavailable_reason"],
        )

    def test_capabilities_reject_empty_output_bucket(self):
        with patch(
            "video_streaming.workflows.transcode_provider._tenant_storage_entries",
            return_value=[{"bucket": "", "prefix": "tenant-a/"}],
        ):
            capabilities = self.service.capabilities(
                self.principal, "tenant-a"
            )
        self.assertFalse(capabilities["provider_ready"])
        self.assertIn(
            "tenant output storage is not configured",
            capabilities["unavailable_reason"],
        )

    def test_submit_readiness_rejects_empty_output_bucket(self):
        with patch(
            "video_streaming.workflows.transcode_provider._tenant_storage_entries",
            return_value=[{"bucket": "", "prefix": "tenant-a/"}],
        ):
            with self.assertRaises(TranscodeProviderError) as raised:
                self.service._require_provider_ready(
                    self.principal, verified_profiles=(self.profile,)
                )
        self.assertEqual(raised.exception.code, "PROVIDER_UNAVAILABLE")

    def test_secret_key_provider_retries_after_transient_factory_failure(self):
        calls = []
        provider = object()

        def factory():
            calls.append("called")
            if len(calls) == 1:
                raise RuntimeError("temporary key-provider startup failure")
            return provider

        service = TranscodeProviderApplicationService(
            repository=self.repository,
            config=self.config,
            secret_key_provider_factory=factory,
        )
        with self.assertRaises(TranscodeProviderError) as raised:
            service._get_secret_key_provider()
        self.assertEqual(raised.exception.code, "PROVIDER_UNAVAILABLE")
        self.assertTrue(raised.exception.retryable)
        self.assertIs(service._get_secret_key_provider(), provider)
        self.assertEqual(len(calls), 2)

    @patch("video_streaming.workflows.transcode_provider.get_verified_output_profiles", return_value=())
    def test_submit_rejects_profiles_without_fresh_runtime_verification(self, _profiles):
        storage_entries, storage_authorization = self.provider_patches()
        with storage_entries, storage_authorization as authorize:
            with self.assertRaises(TranscodeProviderError) as raised:
                self.service.submit(
                    principal=self.principal,
                    tenant_id="tenant-a",
                    input_uri="s3://source/incoming/video.mp4",
                    output_profile=self.profile_request,
                    idempotency_key="client-key-unverified",
                )
        self.assertEqual(raised.exception.code, "PROVIDER_UNAVAILABLE")
        self.assertTrue(raised.exception.retryable)
        self.repository.find_idempotent_job.assert_called_once()
        authorize.assert_not_called()

    def test_submit_rejects_candidate_outside_fresh_runtime_allowlist(self):
        verified_profiles = tuple(
            profile for profile in get_supported_output_profiles()
            if profile.profile_id != self.profile.profile_id
        )
        with patch(
            "video_streaming.workflows.transcode_provider.get_verified_output_profiles",
            return_value=verified_profiles,
        ):
            storage_entries, storage_authorization = self.provider_patches()
            with storage_entries, storage_authorization:
                with self.assertRaises(TranscodeProviderError) as raised:
                    self.service.submit(
                        principal=self.principal,
                        tenant_id="tenant-a",
                        input_uri="s3://source/incoming/video.mp4",
                        output_profile=self.profile_request,
                        idempotency_key="client-key-unverified-profile",
                    )
        self.assertEqual(raised.exception.code, "INVALID_INPUT")
        self.repository.find_idempotent_job.assert_called_once()

    @patch("video_streaming.workflows.transcode_provider.CancelJobService")
    def test_cross_tenant_cancel_is_not_found(self, cancel_service):
        cancel_service.return_value.execute.side_effect = AuthorizationError(
            "resource not found or access denied"
        )
        with self.assertRaises(TranscodeProviderError) as raised:
            self.service.cancel(
                "11111111-1111-4111-8111-111111111111",
                self.principal,
            )
        self.assertEqual(raised.exception.code, "NOT_FOUND")

    @patch("video_streaming.workflows.transcode_provider.GetJobStatusService")
    def test_cross_tenant_status_lookup_is_not_found(self, status_service):
        status_service.return_value.execute.side_effect = AuthorizationError(
            "resource not found or access denied"
        )
        with self.assertRaises(TranscodeProviderError) as raised:
            self.service.get_status(
                "11111111-1111-4111-8111-111111111111",
                self.principal,
            )
        self.assertEqual(raised.exception.code, "NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
