"""Application-service authorization, replay and read-only planning tests."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from video_streaming.security import AuthorizationError, RequestPrincipal
from video_streaming.workflows.plan_outputs_v3_service import (
    PlanOutputsV3ApplicationService,
    PlanOutputsV3ServiceError,
    _filter_profiles,
    normalize_plan_preferences,
)


IMAGE = "sha256:" + ("a" * 64)
SOURCE_DIGEST = "b" * 64
NOW = 1_900_000_000


class FakeRepository:
    def __init__(self):
        self.source = {
            "artifact_uri": "s3://tenant-a/input/source.mp4",
            "source_ref_sha256": SOURCE_DIGEST,
            "size_bytes": 100,
        }
        self.existing = None
        self.persisted = None
        self.source_lookups = 0
        self.plan_lookups = 0
        self.scene_lookups = 0

    def get_plan_outputs_v3_source_asset(self, project_id, asset_id, principal):
        self.source_lookups += 1
        return dict(self.source)

    def get_plan_outputs_v3_by_request(self, tenant_id, source_digest, scoped_key):
        self.plan_lookups += 1
        return self.existing

    def get_plan_outputs_v3_scene_analysis(self, project_id, asset_id, principal):
        self.scene_lookups += 1
        return {"scene_analysis": {"schema_version": 1}}

    def persist_plan_outputs_v3(self, *args, **kwargs):
        self.persisted = (args, kwargs)
        return {
            "id": "plan-record-1",
            "plan_digest": "d" * 64,
            "model_version": "pareto-v3",
            "document": {
                "schema_version": 3,
                "source_duration_ms": 30000,
                "plan_digest": "d" * 64,
                "plans": [],
            },
            "created": True,
        }


def principal(scopes=None):
    return RequestPrincipal(
        tenant_id="tenant-a",
        issuer="https://issuer.example.test/",
        subject="plan-service-test",
        scopes=frozenset(scopes or {"video.plans:read", "video.projects:read"}),
        roles=frozenset(),
        authentication_method="test",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )


def profiles():
    return [
        {
            "profile_id": "av1-software-1080p",
            "codec_family": "av1",
            "encoder": "libsvtav1",
            "path": "software",
            "packaging": "hls",
            "width": 1920,
            "height": 1080,
            "base_kbps": 1800,
        },
        {
            "profile_id": "h264-software-720p",
            "codec_family": "h264",
            "encoder": "libx264",
            "path": "software",
            "packaging": "hls",
            "width": 1280,
            "height": 720,
            "base_kbps": 1200,
        },
    ]


class PlanOutputsV3ApplicationServiceTests(unittest.TestCase):
    def setUp(self):
        self.repository = FakeRepository()
        self.config = SimpleNamespace(VIDEO_SERVICE_IMAGE_IDENTITY=IMAGE)
        self.service = PlanOutputsV3ApplicationService(
            repository=self.repository,
            config=self.config,
            profile_provider=lambda now: profiles(),
            cost_model_provider=lambda: {"version": "test-cost-model", "currency": "USD"},
            clock=lambda: NOW,
        )

    def test_requires_both_planning_and_project_read_scopes(self):
        with self.assertRaises(PlanOutputsV3ServiceError) as raised:
            self.service.plan(
                principal({"video.projects:read"}),
                "project-1",
                "asset-1",
                "request-1",
            )
        self.assertEqual(raised.exception.code, "PERMISSION_DENIED")
        self.assertEqual(self.repository.source_lookups, 0)

    def test_expired_principal_is_rejected_before_repository_access(self):
        expired = RequestPrincipal(
            tenant_id="tenant-a",
            issuer="https://issuer.example.test/",
            subject="expired-plan-service-test",
            scopes=frozenset({"video.plans:read", "video.projects:read"}),
            roles=frozenset(),
            authentication_method="test",
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        with self.assertRaises(PlanOutputsV3ServiceError) as raised:
            self.service.plan(expired, "project-1", "asset-1", "request-1")
        self.assertEqual(raised.exception.code, "PERMISSION_DENIED")
        self.assertEqual(self.repository.source_lookups, 0)

    def test_cross_tenant_asset_lookup_is_hidden_as_not_found(self):
        self.repository.get_plan_outputs_v3_source_asset = Mock(
            side_effect=AuthorizationError("tenant mismatch")
        )
        with self.assertRaises(PlanOutputsV3ServiceError) as raised:
            self.service.plan(
                principal(),
                "project-1",
                "asset-1",
                "request-1",
            )
        self.assertEqual(raised.exception.code, "NOT_FOUND")
        self.assertEqual(raised.exception.message, "source asset is not available")
        self.assertEqual(self.repository.plan_lookups, 0)

    def test_namespace_policy_is_rechecked_before_idempotent_replay(self):
        request_hash = self.service._request_hash(
            "project-1", "asset-1", SOURCE_DIGEST, {
                "allowed_codecs": [],
                "allowed_packaging_formats": [],
                "max_width": 0,
                "max_height": 0,
                "max_bitrate_bps": 0,
                "allow_hardware": True,
            }
        )
        self.repository.existing = {
            "id": "existing-plan",
            "request_hash": request_hash,
            "document": {"schema_version": 3, "plans": []},
        }
        with patch(
            "video_streaming.workflows.plan_outputs_v3_service.authorize_tenant_storage_reference",
            side_effect=AuthorizationError("namespace no longer authorized"),
        ):
            with self.assertRaises(PlanOutputsV3ServiceError) as raised:
                self.service.plan(
                    principal(),
                    "project-1",
                    "asset-1",
                    "request-1",
                )
        self.assertEqual(raised.exception.code, "NOT_FOUND")
        self.assertEqual(self.repository.plan_lookups, 0)
        self.assertEqual(self.repository.scene_lookups, 0)

    def test_new_plan_persists_only_immutable_plan_and_never_admits_a_job(self):
        scene = SimpleNamespace(
            source_size_bytes=100,
            source_duration_ms=30000,
            to_planner_shots=lambda: [
                {"shot_id": "shot-1", "start_ms": 0, "end_ms": 30000,
                 "complexity_score": 0.4}
            ],
        )
        document = {
            "schema_version": 3,
            "source_duration_ms": 30000,
            "plan_digest": "d" * 64,
            "plans": [],
        }
        with patch(
            "video_streaming.workflows.plan_outputs_v3_service.authorize_tenant_storage_reference"
        ) as authorize, patch(
            "video_streaming.workflows.plan_outputs_v3_service.validate_scene_analysis_result",
            return_value=scene,
        ), patch(
            "video_streaming.workflows.plan_outputs_v3_service.build_plan_outputs_v3",
            return_value=document,
        ) as build:
            result = self.service.plan(
                principal(),
                "project-1",
                "asset-1",
                "request-1",
            )

        self.assertEqual(result["id"], "plan-record-1")
        self.assertTrue(result["created"])
        authorize.assert_called_once()
        build.assert_called_once()
        args, kwargs = self.repository.persisted
        self.assertEqual(args[0], "tenant-a")
        self.assertEqual(args[1], SOURCE_DIGEST)
        self.assertEqual(args[3], self.service._request_hash(
            "project-1", "asset-1", SOURCE_DIGEST, {
                "allowed_codecs": [],
                "allowed_packaging_formats": [],
                "max_width": 0,
                "max_height": 0,
                "max_bitrate_bps": 0,
                "allow_hardware": True,
            }
        ))
        self.assertTrue(kwargs["enforce_rate_limit"])
        self.assertFalse(hasattr(self.repository, "create_job"))
        self.assertFalse(hasattr(self.repository, "claim_attempt"))
        self.assertFalse(hasattr(self.repository, "enqueue_outbox"))

    def test_default_profile_provider_uses_dedicated_qualified_registry(self):
        service = PlanOutputsV3ApplicationService(
            repository=self.repository,
            config=self.config,
            cost_model_provider=lambda: {},
        )
        with patch(
            "video_streaming.workflows.plan_outputs_v3_service.load_verified_planner_profiles",
            return_value=profiles(),
        ) as load:
            self.assertEqual(service._load_profiles(NOW), profiles())
        load.assert_called_once_with(config=self.config, now_unix=NOW)

    def test_bitrate_ceiling_filters_profiles_by_maximum_shot_target(self):
        candidates = [
            dict(profiles()[0], profile_id="high-rate", base_kbps=2400),
            dict(profiles()[1], profile_id="within-ceiling", base_kbps=1500),
        ]
        preferences = normalize_plan_preferences({"max_bitrate_bps": 2_400_000})
        filtered = _filter_profiles(candidates, preferences)
        self.assertEqual([item["profile_id"] for item in filtered], ["within-ceiling"])

    def test_invalid_preferences_fail_closed_before_source_lookup(self):
        with self.assertRaises(PlanOutputsV3ServiceError) as raised:
            self.service.plan(
                principal(),
                "project-1",
                "asset-1",
                "request-1",
                preferences={"max_width": True},
            )
        self.assertEqual(raised.exception.code, "INVALID_INPUT")
        self.assertEqual(self.repository.source_lookups, 0)


if __name__ == "__main__":
    unittest.main()
