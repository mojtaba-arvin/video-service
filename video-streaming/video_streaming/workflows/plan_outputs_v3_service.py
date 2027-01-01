"""Shared application service for tenant-authorized PlanOutputs v3 requests.

This service is the single planning boundary for gRPC and the MCP adapter. It
reads an already-qualified scene-analysis sidecar, uses provider-owned runtime
profiles and cost inputs, and persists only the immutable PlanOutputs record.
It never creates a Job, Attempt, Outbox entry, capacity reservation, or object.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from urllib.parse import urlsplit

from video_streaming.ffmpeg.scene_detection import (
    SceneDetectionError,
    validate_scene_analysis_result,
)
from video_streaming.workflows.application import authorize_tenant_storage_reference
from video_streaming.security import AuthorizationError, require_scope
from video_streaming.workflows.domain import (
    IdempotencyConflict,
    TenantQuotaPolicyMissing,
    TenantSubmissionRateExceeded,
)
from video_streaming.workflows.pareto_planner import (
    PlanOutputsError,
    build_plan_outputs_v3,
)
from video_streaming.workflows.service import get_workflow_repository
from video_streaming.workflows.planner_profile_registry import (
    load_verified_planner_profiles,
)
from video_streaming import settings


_LOG = logging.getLogger(__name__)
_REQUEST_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SOURCE_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_IMAGE_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_ALLOWED_CODECS = frozenset({"h264", "hevc", "vp9", "av1"})
_ALLOWED_PACKAGING = frozenset({"hls", "dash", "cmaf"})
_MAX_WIDTH = 7680
_MAX_HEIGHT = 4320
_MAX_BITRATE_BPS = 100_000_000


class PlanOutputsV3ServiceError(Exception):
    """Stable application error that adapters can map to their transport."""

    def __init__(self, code, message, retryable=False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = bool(retryable)


def _canonical_json(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha256(value):
    return hashlib.sha256(value).hexdigest()


def normalize_plan_preferences(preferences=None):
    """Validate and canonicalize the bounded caller-controlled preference set."""
    if preferences is None:
        preferences = {}
    if not isinstance(preferences, dict):
        raise ValueError("planning preferences must be an object")
    allowed_fields = {
        "allowed_codecs", "allowed_packaging_formats", "max_width",
        "max_height", "max_bitrate_bps", "allow_hardware",
    }
    if set(preferences) - allowed_fields:
        raise ValueError("planning preferences contain unsupported fields")

    codecs = preferences.get("allowed_codecs", [])
    packaging = preferences.get("allowed_packaging_formats", [])
    if (
        not isinstance(codecs, (list, tuple))
        or len(codecs) > len(_ALLOWED_CODECS)
        or any(not isinstance(value, str) for value in codecs)
        or len(set(codecs)) != len(codecs)
        or not set(codecs).issubset(_ALLOWED_CODECS)
    ):
        raise ValueError("allowed_codecs contains an unsupported or duplicate value")
    if (
        not isinstance(packaging, (list, tuple))
        or len(packaging) > len(_ALLOWED_PACKAGING)
        or any(not isinstance(value, str) for value in packaging)
        or len(set(packaging)) != len(packaging)
        or not set(packaging).issubset(_ALLOWED_PACKAGING)
    ):
        raise ValueError("allowed_packaging_formats contains an unsupported or duplicate value")

    bounds = (
        ("max_width", _MAX_WIDTH),
        ("max_height", _MAX_HEIGHT),
        ("max_bitrate_bps", _MAX_BITRATE_BPS),
    )
    normalized = {}
    for field, maximum in bounds:
        value = preferences.get(field, 0)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
            raise ValueError(f"{field} must be between zero and {maximum}")
        normalized[field] = value
    allow_hardware = preferences.get("allow_hardware", True)
    if not isinstance(allow_hardware, bool):
        raise ValueError("allow_hardware must be boolean")
    normalized.update({
        "allowed_codecs": sorted(codecs),
        "allowed_packaging_formats": sorted(packaging),
        "allow_hardware": allow_hardware,
    })
    return normalized


def _codec_name(value):
    return str(value or "").lower().replace(".", "").replace("-", "").replace("_", "")


def _filter_profiles(profiles, preferences):
    filtered = []
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        codec = _codec_name(profile.get("codec_family"))
        packaging = str(profile.get("packaging") or "").lower()
        path = str(profile.get("path") or "").lower()
        if preferences["allowed_codecs"] and codec not in preferences["allowed_codecs"]:
            continue
        if (
            preferences["allowed_packaging_formats"]
            and packaging not in preferences["allowed_packaging_formats"]
        ):
            continue
        if not preferences["allow_hardware"] and path == "hardware":
            continue
        width = profile.get("width")
        height = profile.get("height")
        bitrate = profile.get("base_kbps")
        if preferences["max_width"] and (
            isinstance(width, bool) or not isinstance(width, int)
            or width > preferences["max_width"]
        ):
            continue
        if preferences["max_height"] and (
            isinstance(height, bool) or not isinstance(height, int)
            or height > preferences["max_height"]
        ):
            continue
        # The planner scales each profile's base rate by up to 1.30 for
        # high-complexity shots. Filter on that maximum generated target, not
        # only the profile's base rate, so no persisted shot can exceed the
        # caller's bitrate ceiling.
        max_target_kbps = (
            max(64, (bitrate * 13 + 9) // 10)
            if isinstance(bitrate, int) and not isinstance(bitrate, bool)
            else None
        )
        if preferences["max_bitrate_bps"] and (
            max_target_kbps is None
            or max_target_kbps * 1000 > preferences["max_bitrate_bps"]
        ):
            continue
        filtered.append(profile)
    return filtered


class PlanOutputsV3ApplicationService:
    """Tenant-scoped, idempotent, read-only media planning application service."""

    def __init__(
        self,
        repository=None,
        config=None,
        profile_provider=None,
        cost_model_provider=None,
        clock=None,
        logger=None,
    ):
        self.repository = repository or get_workflow_repository()
        self.config = config or settings
        self.profile_provider = profile_provider or self._load_profiles
        self.cost_model_provider = cost_model_provider or self._load_cost_model
        self.clock = clock or time.time
        self.logger = logger or _LOG

    def _load_profiles(self, now_unix):
        return load_verified_planner_profiles(
            config=self.config, now_unix=now_unix
        )

    def _load_cost_model(self):
        card = getattr(self.config, "PLAN_OUTPUTS_V3_ACCELERATOR_PRICE_CARD", None)
        if isinstance(card, str) and card.strip():
            try:
                card = json.loads(card)
            except ValueError as exc:
                raise PlanOutputsV3ServiceError(
                    "PROVIDER_UNAVAILABLE", "provider accelerator price card is invalid"
                ) from exc
        return {
            "version": getattr(
                self.config, "PLAN_OUTPUTS_V3_COST_MODEL_VERSION",
                "provider-cost-model-v1",
            ),
            "currency": getattr(self.config, "PLAN_OUTPUTS_V3_COST_CURRENCY", "USD"),
            "cpu_cost_per_second": getattr(
                self.config, "PLAN_OUTPUTS_V3_CPU_COST_PER_SECOND", None
            ),
            "storage_cost_per_gb_month": getattr(
                self.config, "PLAN_OUTPUTS_V3_STORAGE_COST_PER_GB_MONTH", None
            ),
            "cdn_egress_cost_per_gb": getattr(
                self.config, "PLAN_OUTPUTS_V3_CDN_EGRESS_COST_PER_GB", None
            ),
            "accelerator_price_card": card,
        }

    @staticmethod
    def _require_scope(principal, scope):
        try:
            require_scope(principal, scope)
        except AuthorizationError as exc:
            raise PlanOutputsV3ServiceError(
                "PERMISSION_DENIED",
                "caller is not authorized for PlanOutputs v3",
            ) from exc

    @staticmethod
    def _scoped_request_key(principal, request_key):
        identity = [
            getattr(principal, "tenant_id", ""),
            getattr(principal, "issuer", ""),
            getattr(principal, "subject", ""),
            request_key,
        ]
        return "plan-v3:" + _sha256(_canonical_json(identity))

    @staticmethod
    def _request_hash(project_id, asset_id, source_digest, preferences):
        payload = {
            "contract": "plan-outputs-v3",
            "project_id": project_id,
            "source_asset_id": asset_id,
            "source_ref_sha256": source_digest,
            "preferences": preferences,
        }
        return _sha256(_canonical_json(payload))

    def _authorize_source_namespace(self, principal, source):
        uri = source.get("artifact_uri")
        parsed = urlsplit(uri or "")
        if (
            parsed.scheme != "s3" or not parsed.netloc
            or not parsed.path or parsed.path == "/"
            or parsed.query or parsed.fragment
        ):
            raise PlanOutputsV3ServiceError(
                "NOT_FOUND", "source asset is not available"
            )
        try:
            authorize_tenant_storage_reference(
                principal, parsed.netloc, parsed.path.lstrip("/"),
                access="input", settings=self.config,
            )
        except Exception as exc:
            raise PlanOutputsV3ServiceError(
                "NOT_FOUND", "source asset is not available"
            ) from exc

    def plan(
        self,
        principal,
        project_id,
        source_asset_id,
        request_key,
        preferences=None,
        trace_id=None,
    ):
        self._require_scope(principal, "video.plans:read")
        self._require_scope(principal, "video.projects:read")
        tenant_id = getattr(principal, "tenant_id", None)
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise PlanOutputsV3ServiceError(
                "PERMISSION_DENIED", "authenticated tenant context is required"
            )
        if (
            not isinstance(project_id, str) or not project_id.strip()
            or not isinstance(source_asset_id, str) or not source_asset_id.strip()
        ):
            raise PlanOutputsV3ServiceError(
                "INVALID_INPUT", "project_id and source_asset_id are required"
            )
        if not isinstance(request_key, str) or not _REQUEST_KEY_RE.fullmatch(request_key):
            raise PlanOutputsV3ServiceError(
                "INVALID_INPUT", "idempotency_key has an invalid format"
            )
        try:
            normalized_preferences = normalize_plan_preferences(preferences)
            source = self.repository.get_plan_outputs_v3_source_asset(
                project_id, source_asset_id, principal
            )
        except ValueError as exc:
            raise PlanOutputsV3ServiceError("INVALID_INPUT", str(exc)) from exc
        except PlanOutputsV3ServiceError:
            raise
        except Exception as exc:
            from video_streaming.security import AuthorizationError
            if isinstance(exc, AuthorizationError):
                raise PlanOutputsV3ServiceError(
                    "NOT_FOUND", "source asset is not available"
                ) from exc
            raise

        source_digest = source["source_ref_sha256"]
        if not _SOURCE_DIGEST_RE.fullmatch(source_digest):
            raise PlanOutputsV3ServiceError(
                "NOT_FOUND", "source asset is not available"
            )
        # Re-authorize the current source namespace even for idempotent replay.
        # Asset ownership alone is not sufficient if its storage reference or
        # tenant namespace policy changed after the original plan was persisted.
        self._authorize_source_namespace(principal, source)
        request_hash = self._request_hash(
            project_id, source_asset_id, source_digest, normalized_preferences
        )
        scoped_key = self._scoped_request_key(principal, request_key)
        existing = self.repository.get_plan_outputs_v3_by_request(
            tenant_id, source_digest, scoped_key
        )
        if existing is not None:
            if existing["request_hash"] != request_hash:
                raise PlanOutputsV3ServiceError(
                    "IDEMPOTENCY_CONFLICT",
                    "idempotency_key was already used with different planning inputs",
                )
            existing.update({
                "created": False,
                "request_key": request_key,
                "project_id": project_id,
                "source_asset_id": source_asset_id,
            })
            return existing

        image_identity = getattr(self.config, "VIDEO_SERVICE_IMAGE_IDENTITY", None)
        if not isinstance(image_identity, str) or not _IMAGE_DIGEST_RE.fullmatch(image_identity):
            raise PlanOutputsV3ServiceError(
                "PROVIDER_UNAVAILABLE", "provider image identity is not configured"
            )
        try:
            analysis_record = self.repository.get_plan_outputs_v3_scene_analysis(
                project_id, source_asset_id, principal
            )
            scene = validate_scene_analysis_result(
                analysis_record["scene_analysis"],
                expected_source_sha256=source_digest,
                expected_image_identity=image_identity,
            )
            if scene.source_size_bytes != source["size_bytes"]:
                raise SceneDetectionError(
                    "scene analysis source size does not match the authorized Asset"
                )
        except PlanOutputsV3ServiceError:
            raise
        except Exception as exc:
            from video_streaming.security import AuthorizationError
            if isinstance(exc, AuthorizationError):
                raise PlanOutputsV3ServiceError(
                    "PROVIDER_UNAVAILABLE",
                    "a qualified scene-analysis artifact is not available",
                ) from exc
            if isinstance(exc, SceneDetectionError):
                raise PlanOutputsV3ServiceError(
                    "PROVIDER_UNAVAILABLE",
                    "the stored scene-analysis artifact failed qualification",
                ) from exc
            raise

        now_unix = int(self.clock())
        try:
            profiles = self.profile_provider(now_unix)
            if not isinstance(profiles, list) or len(profiles) < 2:
                raise PlanOutputsV3ServiceError(
                    "PROVIDER_UNAVAILABLE",
                    "fewer than two fresh qualified PlanOutputs v3 profiles are available",
                )
            profiles = _filter_profiles(profiles, normalized_preferences)
            if len(profiles) < 2:
                raise PlanOutputsV3ServiceError(
                    "INVALID_INPUT",
                    "planning preferences leave fewer than two verified profiles",
                )
            cost_model = self.cost_model_provider()
            document = build_plan_outputs_v3(
                scene.to_planner_shots(),
                scene.source_duration_ms,
                profiles,
                image_identity,
                cost_model,
                now_unix=now_unix,
            )
            record = self.repository.persist_plan_outputs_v3(
                tenant_id,
                source_digest,
                scoped_key,
                request_hash,
                document,
                enforce_rate_limit=True,
            )
        except PlanOutputsV3ServiceError:
            raise
        except TenantQuotaPolicyMissing as exc:
            raise PlanOutputsV3ServiceError(
                "PROVIDER_UNAVAILABLE", "tenant planning quota policy is not configured"
            ) from exc
        except TenantSubmissionRateExceeded as exc:
            raise PlanOutputsV3ServiceError(
                "RESOURCE_EXCEEDED", "tenant planning rate limit has been reached", True
            ) from exc
        except IdempotencyConflict as exc:
            raise PlanOutputsV3ServiceError(
                "IDEMPOTENCY_CONFLICT", str(exc)
            ) from exc
        except PlanOutputsError as exc:
            raise PlanOutputsV3ServiceError(
                "PROVIDER_UNAVAILABLE", "verified profiles cannot produce a valid Pareto plan"
            ) from exc
        except Exception as exc:
            raise PlanOutputsV3ServiceError(
                "PROVIDER_UNAVAILABLE", "PlanOutputs v3 provider inputs are unavailable"
            ) from exc

        actor_subject = getattr(principal, "subject", "") or ""
        self.logger.info(
            "plan_outputs_v3.persisted",
            extra={
                "tenant_id": tenant_id,
                "actor_subject_sha256": _sha256(actor_subject.encode("utf-8")),
                "source_ref_sha256": source_digest,
                "request_key_sha256": _sha256(request_key.encode("utf-8")),
                "request_hash": request_hash,
                "plan_outputs_v3_id": record["id"],
                "plan_digest": record["plan_digest"],
                "record_created": record.get("created", False),
                "trace_id": trace_id or "",
            },
        )
        record.update({
            "request_key": request_key,
            "project_id": project_id,
            "source_asset_id": source_asset_id,
        })
        return record


_default_service = None


def get_plan_outputs_v3_service():
    """Return the shared service instance used by gRPC and MCP adapters."""
    global _default_service
    if _default_service is None:
        _default_service = PlanOutputsV3ApplicationService()
    return _default_service
