"""Tenant-bound S3 namespace authorization at the workflow boundary."""

from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace

from video_streaming.security import AuthorizationError, RequestPrincipal
from video_streaming.workflows import application as application_module
from video_streaming.workflows.application import (
    SubmitJobCommand,
    SubmitJobService,
    authorize_tenant_storage_plan,
    authorize_tenant_storage_reference,
    authorize_tenant_storage_request,
)


TENANT_POLICY = {
    "tenant-a": {
        "input": [{"bucket": "video-input", "prefix": "tenant-a/"}],
        "output": [{"bucket": "video-output", "prefix": "tenant-a/"}],
    },
}


def principal(tenant_id="tenant-a"):
    return RequestPrincipal(
        issuer="https://issuer.example.test/",
        subject="subject-a",
        tenant_id=tenant_id,
        scopes=frozenset({"video.jobs:create"}),
        roles=frozenset(),
        authentication_method="bearer",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )


def valid_request():
    return {
        "video": {"bucket": "video-input", "key": "tenant-a/source.mp4"},
        "watermark": {
            "input_bucket": "video-input",
            "input_key": "tenant-a/watermark.png",
            "output_bucket": "video-output",
            "output_key": "tenant-a/watermarked.mp4",
            "create_bucket": False,
        },
        "playlists": [{
            "bucket": "video-output",
            "key": "tenant-a/hls/master.m3u8",
            "create_bucket": False,
        }],
        "thumbnails": [{
            "bucket": "video-output",
            "key": "tenant-a/thumbs/0.jpg",
            "create_bucket": False,
        }],
    }


def valid_plan():
    return {
        "nodes": [
            {
                "operation": "video.input.check",
                "parameters": {
                    "bucket": "video-input",
                    "key": "tenant-a/source.mp4",
                },
            },
            {
                "operation": "video.hls.package",
                "parameters": {
                    "bucket": "video-output",
                    "key": "tenant-a/hls/master.m3u8",
                    "protocol": "hls",
                },
            },
            {
                "operation": "video.watermark.apply",
                "parameters": {
                    "watermark_output_bucket": "video-output",
                    "watermark_output_key": "tenant-a/watermarked/output.mp4",
                },
            },
            {
                "operation": "video.output.bucket.check",
                "parameters": {
                    "bucket": "video-output",
                    "create_bucket": False,
                },
            },
            {
                "operation": "video.output.upload_file",
                "parameters": {
                    "bucket": "video-output",
                    "key": "tenant-a/thumbs/0.jpg",
                    "create_bucket": False,
                },
            },
        ],
    }


class TenantStorageAuthorizationTests(TestCase):
    def setUp(self):
        self.policy_patch = patch(
            "video_streaming.workflows.application.settings.TENANT_STORAGE_NAMESPACE_MAP",
            TENANT_POLICY,
            create=True,
        )
        self.policy_patch.start()
        self.addCleanup(self.policy_patch.stop)
        self.assertEqual(
            application_module.settings.TENANT_STORAGE_NAMESPACE_MAP,
            TENANT_POLICY,
        )

    def test_normalized_request_accepts_only_configured_tenant_namespaces(self):
        authorize_tenant_storage_request(principal(), valid_request())

    def test_bucket_only_access_is_limited_to_explicit_output_preflight(self):
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_reference(
                principal(), "video-output", None, "output"
            )
        authorize_tenant_storage_reference(
            principal(), "video-output", None, "output",
            allow_bucket_only=True,
        )
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_reference(
                principal(), "video-input", None, "input",
                allow_bucket_only=True,
            )

    def test_object_key_whitespace_is_preserved_and_authorized_exactly(self):
        key = "tenant-a/source video.mp4 "
        authorize_tenant_storage_reference(
            principal(), "video-input", key, "input"
        )

    def test_unkeyed_watermark_bucket_creation_is_rejected(self):
        request = valid_request()
        request["watermark"] = {"create_bucket": True}
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_request(principal(), request)

    def test_request_rejects_another_tenants_bucket_or_prefix(self):
        request = valid_request()
        request["video"] = {
            "bucket": "video-input",
            "key": "tenant-b/source.mp4",
        }
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_request(principal(), request)

    def test_request_rejects_unknown_buckets_and_malformed_object_keys(self):
        request = valid_request()
        request["video"]["bucket"] = "attacker-controlled-bucket"
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_request(principal(), request)

        for key in ("", "/tenant-a/source.mp4", "tenant-a//source.mp4",
                    "tenant-a\\\\source.mp4", "tenant-a/./source.mp4"):
            request = valid_request()
            request["video"]["key"] = key
            with self.assertRaises(AuthorizationError):
                authorize_tenant_storage_request(principal(), request)

    def test_request_rejects_unauthorized_destination_namespace(self):
        request = valid_request()
        request["playlists"][0]["bucket"] = "video-input"
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_request(principal(), request)

    def test_request_rejects_path_traversal_and_bucket_creation(self):
        request = valid_request()
        request["thumbnails"][0]["key"] = "tenant-a/../tenant-b/output.jpg"
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_request(principal(), request)

        request = valid_request()
        request["playlists"][0]["create_bucket"] = True
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_request(principal(), request)

    def test_storage_authorization_accepts_explicit_settings_injection(self):
        custom_settings = SimpleNamespace(TENANT_STORAGE_NAMESPACE_MAP={
            "tenant-a": {
                "input": [{"bucket": "custom-input", "prefix": "tenant-a/"}],
                "output": [{"bucket": "custom-output", "prefix": "tenant-a/"}],
            },
        })
        custom_request = {
            "video": {"bucket": "custom-input", "key": "tenant-a/source.mp4"},
            "watermark": {},
            "playlists": [{
                "bucket": "custom-output",
                "key": "tenant-a/master.m3u8",
                "create_bucket": False,
            }],
            "thumbnails": [],
        }
        authorize_tenant_storage_reference(
            principal(), "custom-input", "tenant-a/source.mp4", "input",
            settings=custom_settings,
        )
        authorize_tenant_storage_request(
            principal(), custom_request, settings=custom_settings
        )
        custom_plan = {
            "nodes": [
                {
                    "operation": "video.input.check",
                    "parameters": {
                        "bucket": "custom-input",
                        "key": "tenant-a/source.mp4",
                    },
                },
                {
                    "operation": "video.hls.package",
                    "parameters": {
                        "bucket": "custom-output",
                        "key": "tenant-a/master.m3u8",
                    },
                },
            ],
        }
        authorize_tenant_storage_plan(
            principal(), custom_plan, settings=custom_settings
        )

    def test_missing_tenant_mapping_fails_closed(self):
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_request(principal("tenant-unprovisioned"), valid_request())

    def test_execution_plan_rechecks_all_input_and_output_references(self):
        authorize_tenant_storage_plan(principal(), valid_plan())

        plan = valid_plan()
        plan["nodes"][-1]["parameters"]["key"] = "tenant-b/foreign.jpg"
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_plan(principal(), plan)

    def test_unknown_plan_operation_cannot_smuggle_storage_references(self):
        plan = valid_plan()
        plan["nodes"].append({
            "operation": "custom.untrusted.storage",
            "parameters": {
                "bucket": "video-input",
                "key": "tenant-a/source.mp4",
            },
        })
        with self.assertRaises(AuthorizationError):
            authorize_tenant_storage_plan(principal(), plan)

    def test_shared_submission_service_rejects_cross_tenant_plan_before_repository_write(self):
        class Repository:
            touched = False
            lookups = 0
            creates = 0

            def find_idempotent_job(self, *args, **kwargs):
                self.touched = True
                self.lookups += 1
                return None

            def create_job(self, **kwargs):
                self.touched = True
                self.creates += 1
                return kwargs["job_id"], True

        repository = Repository()
        plan = valid_plan()
        plan["nodes"][0]["parameters"]["key"] = "tenant-b/foreign.mp4"
        command = SubmitJobCommand(
            job_id="job-1",
            idempotency_key="key-1",
            request_hash="hash-1",
            reference_id="job-1",
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
            outbox_dedupe_key="outbox-1",
            principal=principal(),
            project_id=None,
            project_revision_id=None,
            secret_envelopes=(),
            quota_enforcement_enabled=False,
            metadata={},
        )
        with self.assertRaises(AuthorizationError):
            SubmitJobService(repository).execute(command)
        self.assertTrue(repository.touched)
        self.assertEqual(repository.lookups, 1)
        self.assertEqual(repository.creates, 0)
