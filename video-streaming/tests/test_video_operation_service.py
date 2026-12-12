"""Unit tests for typed application operations and MCP identity mapping."""

import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from video_streaming.security import AuthorizationError, RequestPrincipal
from video_streaming.workflows.application import (
    CancelJobService,
    VideoOperationService,
)
from video_streaming.workflows.domain import (
    IdempotencyConflict,
    TenantQuotaExceeded,
    TenantQuotaPolicyMissing,
)
from video_streaming.mcp.server import (
    _principal_from_access_token,
    _safe_tool_call,
)


class FakeRepository:
    def __init__(self):
        self.jobs = {}
        self.commands = []
        self.cancellations = []

    def find_idempotent_job(self, key, request_hash, owner_principal=None):
        existing = self.jobs.get((owner_principal.tenant_id, key))
        if existing is None:
            return None
        if existing["request_hash"] != request_hash:
            raise IdempotencyConflict("conflict")
        return existing["job_id"]

    def create_job(self, **kwargs):
        self.commands.append(kwargs)
        key = (kwargs["owner_principal"].tenant_id, kwargs["idempotency_key"])
        self.jobs[key] = {
            "job_id": kwargs["job_id"],
            "request_hash": kwargs["request_hash"],
        }
        return kwargs["job_id"], True

    def request_job_cancellation(self, job_id, principal, reason):
        self.cancellations.append((job_id, principal.subject, reason))
        return {"job_id": job_id, "status": "CANCEL_REQUESTED", "requested": True}


def principal(scopes=None):
    return RequestPrincipal(
        issuer="https://issuer.example.test/",
        subject="mcp-user",
        tenant_id="tenant-mcp",
        scopes=frozenset(scopes or ["video.jobs:create", "video.jobs:read", "video.jobs:cancel"]),
        roles=frozenset(),
        authentication_method="bearer",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )


class VideoOperationServiceTests(unittest.TestCase):
    def setUp(self):
        self.storage_policy_patch = patch(
            "video_streaming.workflows.application.settings.TENANT_STORAGE_NAMESPACE_MAP",
            {
                "tenant-mcp": {
                    "input": [{"bucket": "input-bucket", "prefix": "source/"}],
                    "output": [
                        {"bucket": "output-bucket", "prefix": "thumbs/"},
                        {"bucket": "output-bucket", "prefix": "vod/"},
                    ],
                },
                "different-tenant": {
                    "input": [
                        {"bucket": "input-bucket-other", "prefix": "source/"},
                    ],
                    "output": [],
                },
            },
            create=True,
        )
        self.storage_policy_patch.start()
        self.addCleanup(self.storage_policy_patch.stop)
        self.repository = FakeRepository()
        self.owner = principal()
        self.service = VideoOperationService(
            self.repository,
            durable_dispatch_enabled=True,
            quota_enforcement_enabled=True,
        )

    def test_probe_submits_a_typed_async_plan_with_stable_job_identity(self):
        result = self.service.probe_video(
            "input-bucket", "source/video.mp4", "probe-idempotency", self.owner
        )
        self.assertEqual(result["submission_status"], "accepted")
        self.assertTrue(result["created"])
        command = self.repository.commands[-1]
        plan = command["execution_plan"]
        self.assertEqual(plan["job_id"], command["job_id"])
        self.assertEqual(
            [node["operation"] for node in plan["nodes"]],
            [
                "video.input.check",
                "video.input.download",
                "video.input.analyze",
            ],
        )
        self.assertEqual(command["execution_backend"], "durable_vod_v1")
        self.assertTrue(command["enqueue_dispatch"])
        self.assertTrue(command["quota_enforcement_enabled"])
        self.assertNotIn("ffmpeg_args", str(plan))
        self.assertNotIn("provider_credentials", str(plan))

    def test_thumbnail_uses_existing_allowlisted_plan_operations(self):
        self.service.generate_thumbnail(
            "input-bucket", "source/video.mp4",
            "output-bucket", "thumbs/cover.jpg",
            "00:00:12", "thumbnail-idempotency", self.owner,
            scale_width=640, scale_height=360,
        )
        plan = self.repository.commands[-1]["execution_plan"]
        operations = [node["operation"] for node in plan["nodes"]]
        self.assertIn("video.thumbnail.generate", operations)
        self.assertIn("video.output.upload_file", operations)
        key_check = next(
            node for node in plan["nodes"]
            if node["operation"] == "video.output.key.check"
        )
        self.assertTrue(key_check["parameters"]["dont_replace"])
        thumbnail = next(
            node for node in plan["nodes"]
            if node["operation"] == "video.thumbnail.generate"
        )
        self.assertEqual(thumbnail["parameters"]["thumbnail_time"], "00:00:12")
        self.assertEqual(thumbnail["parameters"]["scale_width"], 640)
        self.assertNotIn("command", thumbnail["parameters"])

    def test_object_keys_are_preserved_exactly_in_authorization_and_plan(self):
        input_key = "source/video.mp4 "
        self.service.probe_video(
            "input-bucket", input_key, "preserve-input-key", self.owner
        )
        input_node = next(
            node for node in self.repository.commands[-1]["execution_plan"]["nodes"]
            if node["operation"] == "video.input.check"
        )
        self.assertEqual(input_node["parameters"]["key"], input_key)

        output_key = "thumbs/cover.jpg "
        self.service.generate_thumbnail(
            "input-bucket", "source/video.mp4",
            "output-bucket", output_key,
            "00:00:12", "preserve-output-key", self.owner,
        )
        output_node = next(
            node for node in self.repository.commands[-1]["execution_plan"]["nodes"]
            if node["operation"] == "video.output.key.check"
        )
        self.assertEqual(output_node["parameters"]["key"], output_key)

        transcode_key = "vod/master.m3u8 "
        self.service.transcode_video(
            "input-bucket", "source/video.mp4",
            "output-bucket", transcode_key,
            "hls", "preserve-transcode-key", self.owner,
        )
        transcode_node = next(
            node for node in self.repository.commands[-1]["execution_plan"]["nodes"]
            if node["operation"] == "video.output.key.check"
        )
        self.assertEqual(transcode_node["parameters"]["key"], transcode_key)

    def test_thumbnail_idempotency_hash_uses_normalized_timestamp(self):
        first = self.service.generate_thumbnail(
            "input-bucket", "source/video.mp4",
            "output-bucket", "thumbs/canonical.jpg",
            "00:00:12", "canonical-time-key", self.owner,
        )
        second = self.service.generate_thumbnail(
            "input-bucket", "source/video.mp4",
            "output-bucket", "thumbs/canonical.jpg",
            " 00:00:12 ", "canonical-time-key", self.owner,
        )
        self.assertEqual(first["job_id"], second["job_id"])
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(len(self.repository.commands), 1)

    def test_transcode_accepts_only_typed_protocol_and_codec_choices(self):
        self.service.transcode_video(
            "input-bucket", "source/video.mp4",
            "output-bucket", "vod/master.m3u8",
            "hls", "transcode-idempotency", self.owner,
            quality_names=["360p", "720p"], encode_format="hevc",
        )
        plan = self.repository.commands[-1]["execution_plan"]
        package = next(
            node for node in plan["nodes"]
            if node["operation"] == "video.hls.package"
        )
        self.assertEqual(package["parameters"]["protocol"], "hls")
        self.assertEqual(package["parameters"]["encode_format"], "hevc")
        self.assertEqual(package["parameters"]["quality_names"], ["360p", "720p"])
        key_check = next(
            node for node in plan["nodes"]
            if node["operation"] == "video.output.key.check"
        )
        self.assertTrue(key_check["parameters"]["dont_replace"])
        self.assertNotIn("ffmpeg_args", package["parameters"])

        with self.assertRaises(ValueError):
            self.service.transcode_video(
                "input-bucket", "source/video.mp4",
                "output-bucket", "vod/out.m3u8", "custom",
                "bad-protocol", self.owner,
            )
        with self.assertRaises(ValueError):
            self.service.transcode_video(
                "input-bucket", "source/video.mp4",
                "output-bucket", "vod/out.m3u8", "hls",
                "bad-codec", self.owner, encode_format="arbitrary-command",
            )
        with self.assertRaisesRegex(ValueError, "unsupported profiles"):
            self.service.transcode_video(
                "input-bucket", "source/video.mp4",
                "output-bucket", "vod/out.m3u8", "hls",
                "bad-quality", self.owner, quality_names=["900p"],
            )

    def test_idempotent_replay_returns_original_job_after_storage_policy_change(self):
        first = self.service.probe_video(
            "input-bucket", "source/video.mp4", "same-key", self.owner
        )
        self.storage_policy_patch.new["tenant-mcp"]["input"] = []
        second = self.service.probe_video(
            "input-bucket", "source/video.mp4", "same-key", self.owner
        )
        self.assertEqual(first["job_id"], second["job_id"])
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(len(self.repository.commands), 1)

    def test_new_submission_still_checks_current_storage_policy(self):
        self.storage_policy_patch.new["tenant-mcp"]["input"] = []
        with self.assertRaises(AuthorizationError):
            self.service.probe_video(
                "input-bucket", "source/video.mp4", "new-policy-key", self.owner
            )
        self.assertEqual(self.repository.commands, [])

    def test_idempotency_keys_are_scoped_to_verified_tenant_identity(self):
        first = self.service.probe_video(
            "input-bucket", "source/video.mp4", "same-caller-key", self.owner
        )
        other_tenant = RequestPrincipal(
            issuer=self.owner.issuer,
            subject=self.owner.subject,
            tenant_id="different-tenant",
            scopes=self.owner.scopes,
            roles=self.owner.roles,
            authentication_method="bearer",
            expires_at=self.owner.expires_at,
        )
        second = self.service.probe_video(
            "input-bucket-other", "source/video.mp4",
            "same-caller-key", other_tenant
        )
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertNotEqual(
            self.repository.commands[0]["idempotency_key"],
            self.repository.commands[1]["idempotency_key"],
        )

    def test_idempotency_scope_encoding_cannot_collide_on_backslash_zero(self):
        first_owner = RequestPrincipal(
            issuer=self.owner.issuer,
            subject="a",
            tenant_id=self.owner.tenant_id,
            scopes=self.owner.scopes,
            roles=self.owner.roles,
            authentication_method="bearer",
            expires_at=self.owner.expires_at,
        )
        second_owner = RequestPrincipal(
            issuer=self.owner.issuer,
            subject="a\\0b",
            tenant_id=self.owner.tenant_id,
            scopes=self.owner.scopes,
            roles=self.owner.roles,
            authentication_method="bearer",
            expires_at=self.owner.expires_at,
        )
        first = self.service.probe_video(
            "input-bucket", "source/video.mp4", "b\\0c", first_owner
        )
        second = self.service.probe_video(
            "input-bucket", "source/video.mp4", "c", second_owner
        )
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertNotEqual(
            self.repository.commands[0]["idempotency_key"],
            self.repository.commands[1]["idempotency_key"],
        )

    def test_submission_fails_closed_when_durable_dispatch_is_disabled(self):
        disabled = VideoOperationService(
            self.repository, durable_dispatch_enabled=False
        )
        with self.assertRaisesRegex(RuntimeError, "DURABLE_DISPATCH_ENABLED"):
            disabled.probe_video(
                "input-bucket", "source/video.mp4", "disabled-key", self.owner
            )
        self.assertFalse(self.repository.commands)

    def test_submission_fails_closed_when_tenant_quotas_are_disabled(self):
        unmetered = VideoOperationService(
            self.repository,
            durable_dispatch_enabled=True,
            quota_enforcement_enabled=False,
        )
        with self.assertRaisesRegex(RuntimeError, "TENANT_JOB_QUOTA"):
            unmetered.probe_video(
                "input-bucket", "source/video.mp4", "unmetered-key", self.owner
            )
        self.assertFalse(self.repository.commands)

    def test_cancel_service_requires_scope_and_uses_shared_repository(self):
        service = CancelJobService(self.repository)
        result = service.execute("job-123", self.owner, "operator request")
        self.assertEqual(result.status, "CANCEL_REQUESTED")
        self.assertTrue(result.requested)
        self.assertEqual(
            self.repository.cancellations,
            [("job-123", "mcp-user", "operator request")],
        )
        with self.assertRaises(AuthorizationError):
            service.execute(
                "job-456", principal(["video.jobs:read"]), "unauthorized"
            )


class MCPIdentityTests(unittest.TestCase):
    def test_expected_operation_failures_are_protocol_tool_errors(self):
        try:
            from mcp.server.mcpserver.exceptions import ToolError
        except ImportError:
            self.skipTest("MCP SDK is exercised in the Python 3.12 lane")

        expected_errors = (
            AuthorizationError("denied"),
            TenantQuotaExceeded("quota"),
            TenantQuotaPolicyMissing("missing policy"),
            IdempotencyConflict("idempotency conflict"),
            ValueError("invalid request"),
            PermissionError("denied"),
        )
        for expected in expected_errors:
            def fail(error=expected):
                raise error

            with self.subTest(error=type(expected).__name__):
                with self.assertRaises(ToolError):
                    _safe_tool_call("video_test", fail)

        def fail_with_sensitive_detail():
            raise ValueError("private bucket identifier")

        with self.assertRaises(ToolError) as raised:
            _safe_tool_call("video_test", fail_with_sensitive_detail)
        self.assertNotIn("private bucket identifier", str(raised.exception))

    def test_verified_mcp_claims_become_the_shared_request_principal(self):
        expiry = int((datetime.now(timezone.utc) + timedelta(minutes=2)).timestamp())
        token = SimpleNamespace(
            claims={
                "video_service_principal": {
                    "issuer": "https://issuer.example.test/",
                    "subject": "verified-subject",
                    "tenant_id": "verified-tenant",
                    "roles": ["operator"],
                }
            },
            scopes=["video.jobs:read", "video.jobs:cancel"],
            expires_at=expiry,
        )
        result = _principal_from_access_token(token)
        self.assertEqual(result.subject, "verified-subject")
        self.assertEqual(result.tenant_id, "verified-tenant")
        self.assertEqual(result.scopes, frozenset([
            "video.jobs:read", "video.jobs:cancel",
        ]))

    def test_missing_or_untrusted_mcp_identity_fails_closed(self):
        with self.assertRaises(AuthorizationError):
            _principal_from_access_token(None)
        with self.assertRaises(AuthorizationError):
            _principal_from_access_token(SimpleNamespace(
                claims={}, scopes=[], expires_at=9999999999,
            ))


if __name__ == "__main__":
    unittest.main()
