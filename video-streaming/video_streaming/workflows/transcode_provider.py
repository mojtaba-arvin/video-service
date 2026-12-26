"""Application service for the versioned external Transcode Provider contract.

The public gRPC adapter calls this service; it reuses the repository's durable
VOD plan compiler, tenant storage policy, job quotas, idempotency and encrypted
job-secret persistence. It does not expose Celery, Redis or database details.
"""

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sqlalchemy.exc import SQLAlchemyError
from urllib.parse import unquote, urlsplit

from video_streaming import settings
from video_streaming.core.constants import CacheKeysTemplates
from video_streaming.ffmpeg.constants import VideoEncodingFormats
from video_streaming.ffmpeg.constants.resolutions import Resolutions
from video_streaming.ffmpeg.webhook_transport import (
    WebhookDestinationError,
    WebhookTransportError,
    resolve_webhook_target,
)
from video_streaming.security import AuthorizationError
from video_streaming.security.secret_store import SecretContext, prepare_secret
from video_streaming.workflows.application import (
    CancelJobService,
    GetJobStatusService,
    SubmitJobCommand,
    SubmitJobResult,
    SubmitJobService,
    _tenant_storage_entries,
    _safe_storage_prefix,
    authorize_tenant_storage_reference,
)
from video_streaming.workflows.domain import (
    CapacityUnavailable,
    IdempotencyConflict,
    ProviderAdmissionCapacityExceeded,
    TenantQuotaExceeded,
    TenantQuotaPolicyMissing,
    TenantSubmissionRateExceeded,
)
from video_streaming.workflows.secret_runtime import get_workflow_secret_key_provider
from video_streaming.workflows.tracing import validate_trace_context
from video_streaming.workflows.service import get_workflow_repository
from video_streaming.workflows.vod_plan import (
    build_provider_plan_outputs_v2,
    build_vod_execution_plan,
)


IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
DEFAULT_REFERENCE_ID = "transcode-provider:v1"
CONTRACT_VERSION = "v1"
COMPATIBILITY_WINDOW_DAYS = 365
DEPRECATION_NOTICE_DAYS = 90
OUTPUT_ID = CacheKeysTemplates.PLAYLIST_OUTPUT_ID.format(number=0)


def _is_valid_output_namespace(entry):
    """Match the storage destination constraints used by authorization."""
    if not isinstance(entry, dict):
        return False
    bucket = entry.get("bucket")
    prefix = entry.get("prefix")
    return (
        isinstance(bucket, str)
        and bool(bucket.strip())
        and len(bucket) <= 255
        and not any(ord(char) < 32 for char in bucket)
        and _safe_storage_prefix(prefix)
    )

RESOURCE_BUDGET_POLICY = (
    "Caller-specific CPU and memory ceilings are not enforceable in provider "
    "v1. A supplied resource_budget is rejected with RESOURCE_EXCEEDED rather "
    "than silently ignored. Jobs use the provider's tenant-scoped resource policy."
)
CALLBACK_DELIVERY_POLICY = (
    "Callbacks are optional HTTPS wake-up notifications. Public destinations "
    "are DNS-validated at submission and revalidated with SSRF-resistant "
    "DNS-pinned delivery; redirects are not followed. An optional caller-owned "
    "HMAC-SHA256 secret signs delivery. The callback contains the provider "
    "request/reference identifiers; callers retrieve final state and output "
    "URIs through GetTranscodeStatus. Delivery is retried by the durable "
    "workflow according to the provider's webhook retry policy."
)


class TranscodeProviderError(Exception):
    """A safe, machine-classifiable provider contract error."""

    def __init__(self, code, message, retryable=False):
        self.code = code
        self.message = message
        self.retryable = bool(retryable)
        super().__init__(message)


@dataclass(frozen=True)
class OutputProfileSpec:
    profile_id: str
    codec: str
    packaging: str
    quality_name: str
    width: int
    height: int
    video_bitrate_bps: int
    audio_bitrate_bps: int
    encode_format: str
    video_codec: str
    audio_codec: str

    def to_contract_dict(self):
        return {
            "profile_id": self.profile_id,
            "codec": self.codec,
            "packaging": self.packaging,
            "quality_name": self.quality_name,
            "width": self.width,
            "height": self.height,
            "video_bitrate_bps": self.video_bitrate_bps,
            "audio_bitrate_bps": self.audio_bitrate_bps,
        }


_CODEC_CONFIG = {
    "h264": (
        VideoEncodingFormats.H264,
        "libx264",
        "aac",
    ),
    "hevc": (
        VideoEncodingFormats.HEVC,
        "libx265",
        "aac",
    ),
    "vp9": (
        VideoEncodingFormats.VP9,
        "libvpx-vp9",
        "aac",
    ),
}
_SUPPORTED_PACKAGING = ("hls", "dash")
_BITRATE_PATTERN = re.compile(r"^([0-9]+(?:\.[0-9]+)?)([kKmMgG]?)$")
_BITRATE_MULTIPLIERS = {
    "": Decimal(1),
    "k": Decimal(1024),
    "m": Decimal(1024 ** 2),
    "g": Decimal(1024 ** 3),
}


def _bitrate_to_bps(value):
    """Convert ffmpeg-streaming's human-readable bitrate (for example 95k) to bps."""
    if isinstance(value, bool):
        raise ValueError("bitrate must be a positive numeric value")
    if isinstance(value, int):
        result = value
    else:
        match = _BITRATE_PATTERN.fullmatch(str(value).strip())
        if not match:
            raise ValueError("unsupported bitrate value")
        try:
            result = int(
                Decimal(match.group(1))
                * _BITRATE_MULTIPLIERS[match.group(2).lower()]
            )
        except (InvalidOperation, KeyError):
            raise ValueError("unsupported bitrate value") from None
    if result <= 0:
        raise ValueError("bitrate must be positive")
    return result


def _build_supported_profiles():
    profiles = []
    for codec, codec_config in _CODEC_CONFIG.items():
        encode_format, video_codec, audio_codec = codec_config
        for packaging in _SUPPORTED_PACKAGING:
            for quality_name, quality in Resolutions.QUALITIES.items():
                profiles.append(OutputProfileSpec(
                    profile_id="{}-{}-{}".format(
                        codec, packaging, quality_name
                    ),
                    codec=codec,
                    packaging=packaging,
                    quality_name=str(quality_name),
                    width=int(quality.size.width),
                    height=int(quality.size.height),
                    video_bitrate_bps=_bitrate_to_bps(quality.bitrate.video),
                    audio_bitrate_bps=_bitrate_to_bps(quality.bitrate.audio),
                    encode_format=encode_format,
                    video_codec=video_codec,
                    audio_codec=audio_codec,
                ))
    return tuple(profiles)


SUPPORTED_OUTPUT_PROFILES = _build_supported_profiles()


def get_supported_output_profiles():
    """Return the source-backed candidate catalog used by worker qualification."""
    return SUPPORTED_OUTPUT_PROFILES


def get_verified_output_profiles(config=settings, now_unix=None):
    """Return only fresh runtime profiles verified on the live worker image."""
    try:
        from video_streaming.workflows.worker_capability_registry import (
            load_verified_runtime_capabilities,
        )
        records = load_verified_runtime_capabilities(
            config=config,
            now_unix=now_unix,
        )
    except Exception:
        return ()

    verified_by_id = {
        record.get("profile_id"): record
        for record in records
        if isinstance(record, dict)
    }
    verified = []
    for profile in SUPPORTED_OUTPUT_PROFILES:
        record = verified_by_id.get(profile.profile_id)
        if not record:
            continue
        if record.get("status") != "verified":
            continue
        smoke_test_id = record.get("smoke_test_id")
        if (
            not isinstance(smoke_test_id, str)
            or not re.fullmatch(r"[0-9a-f]{64}", smoke_test_id)
        ):
            continue
        if (
            record.get("codec") != profile.codec
            or record.get("encoder") != profile.video_codec
            or record.get("width") != profile.width
            or record.get("height") != profile.height
            or record.get("pixel_format") != "yuv420p"
            or record.get("packaging") != profile.packaging
            or record.get("path") != "software"
        ):
            continue
        verified.append(profile)
    return tuple(verified)


def resolve_output_profile(
        codec, packaging, width, height, video_bitrate_bps,
        audio_bitrate_bps=0, profiles=None):
    """Match a request to an advertised preset; arbitrary profiles fail closed."""
    if codec not in _CODEC_CONFIG:
        raise TranscodeProviderError(
            "INVALID_INPUT",
            "The requested codec is not supported by provider v1.",
        )
    if packaging not in _SUPPORTED_PACKAGING:
        raise TranscodeProviderError(
            "INVALID_INPUT",
            "The requested packaging format is not supported by provider v1.",
        )
    try:
        width = int(width)
        height = int(height)
        video_bitrate_bps = int(video_bitrate_bps)
        audio_bitrate_bps = int(audio_bitrate_bps or 0)
    except (TypeError, ValueError):
        raise TranscodeProviderError(
            "INVALID_INPUT", "Output profile dimensions and bitrates must be integers."
        ) from None

    for profile in (profiles if profiles is not None else SUPPORTED_OUTPUT_PROFILES):
        if (
            profile.codec == codec
            and profile.packaging == packaging
            and profile.width == width
            and profile.height == height
            and profile.video_bitrate_bps == video_bitrate_bps
            and audio_bitrate_bps in (0, profile.audio_bitrate_bps)
        ):
            return profile
    raise TranscodeProviderError(
        "INVALID_INPUT",
        "The requested resolution/bitrate combination is not an advertised provider profile.",
    )


def parse_s3_uri(value):
    """Parse only canonical s3://bucket/key object references."""
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise TranscodeProviderError(
            "INVALID_INPUT", "input_uri must be a non-empty s3://bucket/key reference."
        )
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise TranscodeProviderError(
            "INVALID_INPUT", "input_uri is not a valid S3 object reference."
        ) from None
    if (
        parsed.scheme.lower() != "s3"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or "@" in parsed.netloc
        or ":" in parsed.netloc
        or "%" in parsed.netloc
        or parsed.query
        or parsed.fragment
        or not parsed.path.startswith("/")
        or parsed.path.startswith("//")
    ):
        raise TranscodeProviderError(
            "INVALID_INPUT", "input_uri must be a canonical s3://bucket/key reference."
        )
    bucket = parsed.netloc
    key = unquote(parsed.path[1:])
    if not key:
        raise TranscodeProviderError(
            "INVALID_INPUT", "input_uri must identify an S3 object, not a bucket."
        )
    return bucket, key


def _hash_secret(value):
    if not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _validate_idempotency_key(value):
    if not isinstance(value, str) or not IDEMPOTENCY_KEY_PATTERN.fullmatch(value):
        raise TranscodeProviderError(
            "INVALID_INPUT",
            "idempotency_key must contain 1-128 ASCII letters, digits, dot, underscore, colon or hyphen.",
        )
    return value


def _validate_reference_id(value):
    if value in (None, ""):
        return DEFAULT_REFERENCE_ID
    if (
        not isinstance(value, str)
        or len(value) > 128
        or not value.strip()
        or any(ord(char) < 32 for char in value)
    ):
        raise TranscodeProviderError(
            "INVALID_INPUT", "client_reference_id must be at most 128 printable characters."
        )
    return value


def _resolve_output_location(principal, idempotency_key, packaging):
    """Choose a server-owned tenant output namespace and deterministic object key."""
    try:
        entries = _tenant_storage_entries(principal, "output")
    except AuthorizationError:
        raise TranscodeProviderError(
            "PROVIDER_UNAVAILABLE",
            "No tenant-scoped output storage namespace is configured.",
        ) from None
    except RuntimeError:
        raise TranscodeProviderError(
            "PROVIDER_UNAVAILABLE",
            "Tenant output storage policy is unavailable.",
        ) from None

    digest = hashlib.sha256(
        "{}\0{}".format(principal.tenant_id, idempotency_key).encode("utf-8")
    ).hexdigest()[:32]
    manifest_name = "master.m3u8" if packaging == "hls" else "manifest.mpd"
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        bucket = entry.get("bucket")
        prefix = entry.get("prefix")
        if not isinstance(prefix, str) or not prefix.endswith("/"):
            continue
        key = "{}transcode-provider/v1/{}/{}".format(
            prefix, digest, manifest_name
        )
        if len(key) > 1024:
            continue
        try:
            authorize_tenant_storage_reference(
                principal, bucket, key, "output"
            )
        except AuthorizationError:
            continue
        return bucket, key
    raise TranscodeProviderError(
        "PROVIDER_UNAVAILABLE",
        "No valid tenant-scoped output destination is available.",
    )


def _result_details(reference_id):
    return {
        "reference_id": reference_id,
        "total_checks": 1,
        "total_inputs": 1,
        "total_outputs": 1,
        "total_playlists": 1,
        "total_thumbnails": 0,
        "watermarked_outputs_ids": [],
        "watermarked_playlists_ids": [],
        "watermarked_thumbnails_ids": [],
        "no_watermarked_playlists_ids": [OUTPUT_ID],
        "no_watermarked_thumbnails_ids": [],
    }


class TranscodeProviderApplicationService:
    """Submit, inspect and cancel provider jobs using the durable VOD services."""

    def __init__(
            self, repository=None, config=settings,
            secret_key_provider_factory=get_workflow_secret_key_provider):
        self.repository = repository
        self.config = config
        self.secret_key_provider_factory = secret_key_provider_factory
        self._secret_key_provider = None

    def _repository(self, required=True):
        if self.repository is not None:
            return self.repository
        try:
            repository = get_workflow_repository(required=required)
        except Exception:
            if required:
                raise TranscodeProviderError(
                    "PROVIDER_UNAVAILABLE",
                    "The durable workflow repository is unavailable.",
                    retryable=True,
                ) from None
            return None
        if repository is not None:
            self.repository = repository
        if repository is None and required:
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "The durable workflow repository is unavailable.",
                retryable=True,
            )
        return repository

    def _get_secret_key_provider(self):
        if self._secret_key_provider is None:
            try:
                provider = self.secret_key_provider_factory()
            except Exception:
                raise TranscodeProviderError(
                    "PROVIDER_UNAVAILABLE",
                    "Callback secret encryption is temporarily unavailable.",
                    retryable=True,
                ) from None
            if provider is None:
                raise TranscodeProviderError(
                    "PROVIDER_UNAVAILABLE",
                    "Callback secret encryption is not configured.",
                    retryable=False,
                )
            self._secret_key_provider = provider
        return self._secret_key_provider

    def _require_provider_ready(self, principal, verified_profiles=None):
        if not getattr(self.config, "WORKFLOW_DURABLE_DISPATCH_ENABLED", False):
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "Durable provider dispatch is disabled.",
            )
        if not getattr(self.config, "TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED", False):
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "Tenant quota enforcement is disabled.",
            )
        global_active_job_limit = getattr(
            self.config, "WORKFLOW_PROVIDER_MAX_ACTIVE_JOBS", 0
        )
        if (
                isinstance(global_active_job_limit, bool)
                or not isinstance(global_active_job_limit, int)
                or not 1 <= global_active_job_limit <= 1000000):
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "The provider-wide active Job limit is not configured.",
            )
        repository = self._repository(required=True)
        from video_streaming.workflows.domain import TenantQuotaPolicyMissing
        try:
            repository.get_tenant_job_quota_policy(
                principal.tenant_id,
                principal,
                required_scope="video.jobs:create",
            )
        except TenantQuotaPolicyMissing:
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "The tenant admission policy is not provisioned.",
            ) from None
        except AuthorizationError:
            raise TranscodeProviderError(
                "PERMISSION_DENIED",
                "The authenticated principal is not authorized for provider admission.",
            ) from None
        except (OSError, RuntimeError, SQLAlchemyError):
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "The durable transcode provider is temporarily unavailable.",
                retryable=True,
            ) from None
        if verified_profiles is None:
            verified_profiles = get_verified_output_profiles(config=self.config)
        if not verified_profiles:
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "No fresh verified FFmpeg worker capabilities are available.",
                retryable=True,
            )
        try:
            entries = _tenant_storage_entries(principal, "output")
        except (AuthorizationError, RuntimeError):
            entries = []
        if not any(
            _is_valid_output_namespace(entry)
            for entry in entries
        ):
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "No tenant-scoped output storage namespace is configured.",
            )

    def capabilities(self, principal, tenant_id):
        if not isinstance(tenant_id, str) or not tenant_id:
            raise TranscodeProviderError(
                "INVALID_INPUT", "tenant_id is required."
            )
        if tenant_id != getattr(principal, "tenant_id", None):
            raise TranscodeProviderError(
                "PERMISSION_DENIED",
                "tenant_id does not match the authenticated tenant.",
            )

        durable_enabled = bool(getattr(
            self.config, "WORKFLOW_DURABLE_DISPATCH_ENABLED", False
        ))
        quota_enabled = bool(getattr(
            self.config, "TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED", False
        ))
        global_active_job_limit = getattr(
            self.config, "WORKFLOW_PROVIDER_MAX_ACTIVE_JOBS", 0
        )
        global_limit_available = (
            not isinstance(global_active_job_limit, bool)
            and isinstance(global_active_job_limit, int)
            and 1 <= global_active_job_limit <= 1000000
        )
        repository = self._repository(required=False)
        repository_available = repository is not None
        active_provider_jobs = None
        if repository is not None:
            try:
                active_provider_jobs = repository.count_active_provider_jobs()
            except Exception:
                repository_available = False
        verified_profiles = get_verified_output_profiles(config=self.config)
        quota_policy = None
        if repository is not None:
            try:
                quota_policy = repository.get_tenant_job_quota_policy(
                    tenant_id, principal
                )
            except Exception:
                quota_policy = None
        quota_policy_available = quota_policy is not None
        try:
            entries = _tenant_storage_entries(principal, "output")
            output_namespace_available = any(
                _is_valid_output_namespace(entry)
                for entry in entries
            )
        except Exception:
            output_namespace_available = False

        try:
            self._get_secret_key_provider()
            callback_supported = True
        except TranscodeProviderError:
            callback_supported = False

        reasons = []
        if not durable_enabled:
            reasons.append("durable dispatch is disabled")
        if not quota_enabled:
            reasons.append("tenant quota enforcement is disabled")
        if not global_limit_available:
            reasons.append("provider-wide active Job limit is not configured")
        if not repository_available:
            reasons.append("workflow repository or admission snapshot is unavailable")
        if (
                global_limit_available
                and active_provider_jobs is not None
                and active_provider_jobs >= global_active_job_limit
        ):
            reasons.append("provider-wide active Job capacity is saturated")
        if not output_namespace_available:
            reasons.append("tenant output storage is not configured")
        if not quota_policy_available:
            reasons.append("tenant admission policy is not provisioned")
        if not verified_profiles:
            reasons.append("no fresh verified FFmpeg worker capabilities")

        return {
            "provider_ready": not reasons,
            "unavailable_reason": "; ".join(reasons),
            "durable_jobs_supported": durable_enabled and repository_available,
            "callback_supported": callback_supported,
            "callback_signing_supported": callback_supported,
            "tenant_max_active_jobs": (
                quota_policy["max_active_jobs"] if quota_policy else 0
            ),
            "tenant_max_submissions_per_minute": (
                quota_policy["max_submissions_per_minute"] if quota_policy else 0
            ),
            "submission_rate_window_seconds": 60,
            "supported_profiles": verified_profiles,
        }

    def submit(
            self, principal, tenant_id, input_uri, output_profile,
            idempotency_key, callback_url="", callback_signing_secret="",
            resource_budget=None, client_reference_id="", lifecycle_hint=None,
            trace_context=None):
        if not isinstance(tenant_id, str) or not tenant_id:
            raise TranscodeProviderError(
                "INVALID_INPUT", "tenant_id is required."
            )
        if tenant_id != getattr(principal, "tenant_id", None):
            raise TranscodeProviderError(
                "PERMISSION_DENIED",
                "tenant_id does not match the authenticated tenant.",
            )
        idempotency_key = _validate_idempotency_key(idempotency_key)
        reference_id = _validate_reference_id(client_reference_id)
        if lifecycle_hint is not None and lifecycle_hint not in (
            "HOT", "WARM", "COLD"
        ):
            raise TranscodeProviderError(
                "INVALID_INPUT",
                "lifecycle_hint must be HOT, WARM, or COLD.",
            )
        if resource_budget is not None:
            raise TranscodeProviderError(
                "RESOURCE_EXCEEDED",
                RESOURCE_BUDGET_POLICY,
            )

        if not isinstance(output_profile, dict):
            raise TranscodeProviderError(
                "INVALID_INPUT", "output_profile is required."
            )
        profile = resolve_output_profile(
            output_profile.get("codec"),
            output_profile.get("packaging"),
            output_profile.get("width"),
            output_profile.get("height"),
            output_profile.get("video_bitrate_bps"),
            output_profile.get("audio_bitrate_bps", 0),
        )

        input_bucket, input_key = parse_s3_uri(input_uri)

        if callback_signing_secret and not callback_url:
            raise TranscodeProviderError(
                "INVALID_INPUT",
                "callback_signing_secret requires callback_url.",
            )
        if callback_url and (
            not isinstance(callback_url, str) or len(callback_url) > 2048
        ):
            raise TranscodeProviderError(
                "INVALID_INPUT", "callback_url exceeds the supported length."
            )
        if callback_signing_secret and (
            not isinstance(callback_signing_secret, str)
            or len(callback_signing_secret.encode("utf-8")) < 32
            or len(callback_signing_secret.encode("utf-8")) > 16 * 1024
        ):
            raise TranscodeProviderError(
                "INVALID_INPUT",
                "callback_signing_secret must contain 32-16384 UTF-8 bytes.",
            )

        # Fingerprint only normalized caller inputs. Provider-selected output
        # destinations are mutable policy and must not change replay identity.
        request_fingerprint = {
            "contract_version": CONTRACT_VERSION,
            "tenant_id": principal.tenant_id,
            "input": {"bucket": input_bucket, "key": input_key},
            "profile": profile.to_contract_dict(),
            "callback_url_sha256": _hash_secret(callback_url),
            "callback_signing_secret_sha256": _hash_secret(
                callback_signing_secret
            ),
            "reference_id": reference_id,
        }
        # Preserve the pre-hint fingerprint for callers that omit this
        # optional field, so existing idempotent replays remain compatible.
        if lifecycle_hint is not None:
            request_fingerprint["lifecycle_hint"] = lifecycle_hint
        request_hash = hashlib.sha256(json.dumps(
            request_fingerprint,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        owner_scope = json.dumps(
            [
                principal.tenant_id,
                principal.issuer,
                principal.subject,
                idempotency_key,
            ],
            separators=(",", ":"),
            ensure_ascii=True,
        )
        scoped_idempotency_key = "provider:" + hashlib.sha256(
            owner_scope.encode("utf-8")
        ).hexdigest()

        # Accepted idempotent replays must not depend on mutable worker,
        # storage, or callback state. Output destinations are deliberately
        # excluded from request_hash and resolved only for new submissions.
        repository = self._repository(required=True)
        try:
            SubmitJobService.authorize(principal)
            existing_job_id = repository.find_idempotent_job(
                scoped_idempotency_key,
                request_hash,
                owner_principal=principal,
            )
        except IdempotencyConflict:
            raise TranscodeProviderError(
                "IDEMPOTENCY_CONFLICT",
                "The idempotency_key was already used with a different request.",
            ) from None
        except AuthorizationError:
            raise TranscodeProviderError(
                "PERMISSION_DENIED",
                "The idempotency key is not available to the authenticated caller.",
            ) from None
        except (OSError, RuntimeError, SQLAlchemyError):
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "The durable transcode provider is temporarily unavailable.",
                retryable=True,
            ) from None
        if existing_job_id is not None:
            return SubmitJobResult(job_id=existing_job_id, created=False)

        verified_profiles = get_verified_output_profiles(config=self.config)
        self._require_provider_ready(principal, verified_profiles)
        profile = resolve_output_profile(
            output_profile.get("codec"),
            output_profile.get("packaging"),
            output_profile.get("width"),
            output_profile.get("height"),
            output_profile.get("video_bitrate_bps"),
            output_profile.get("audio_bitrate_bps", 0),
            profiles=verified_profiles,
        )
        output_bucket, output_key = _resolve_output_location(
            principal, scoped_idempotency_key, profile.packaging
        )

        try:
            authorize_tenant_storage_reference(
                principal, input_bucket, input_key, "input"
            )
        except AuthorizationError:
            raise TranscodeProviderError(
                "INVALID_INPUT",
                "input_uri is not authorized for the authenticated tenant.",
            ) from None

        if callback_url:
            try:
                resolve_webhook_target(
                    callback_url,
                    allow_loopback=bool(getattr(
                        self.config, "WEBHOOK_ALLOW_LOOPBACK_CALLBACKS", False
                    )),
                )
            except (WebhookDestinationError, ValueError):
                raise TranscodeProviderError(
                    "INVALID_INPUT",
                    "callback_url is not an allowed public HTTPS destination.",
                ) from None
            except WebhookTransportError:
                raise TranscodeProviderError(
                    "PROVIDER_UNAVAILABLE",
                    "The provider could not resolve the callback destination.",
                    retryable=True,
                ) from None
            except Exception:
                raise TranscodeProviderError(
                    "PROVIDER_UNAVAILABLE",
                    "The provider could not validate the callback destination.",
                    retryable=True,
                ) from None

        job_id = str(uuid.uuid4())
        secret_envelopes = []
        webhook_secret_ref = None
        webhook_signing_secret_ref = None

        if callback_url:
            try:
                key_provider = self._get_secret_key_provider()
                callback_envelope = prepare_secret(
                    callback_url,
                    SecretContext(
                        job_id=job_id,
                        tenant_id=principal.tenant_id,
                        issuer=principal.issuer,
                        subject=principal.subject,
                        purpose="webhook.callback",
                    ),
                    key_provider,
                )
                secret_envelopes.append(callback_envelope)
                webhook_secret_ref = callback_envelope.secret_id
                if callback_signing_secret:
                    signing_envelope = prepare_secret(
                        callback_signing_secret,
                        SecretContext(
                            job_id=job_id,
                            tenant_id=principal.tenant_id,
                            issuer=principal.issuer,
                            subject=principal.subject,
                            purpose="webhook.signing",
                        ),
                        key_provider,
                    )
                    secret_envelopes.append(signing_envelope)
                    webhook_signing_secret_ref = signing_envelope.secret_id
            except Exception:
                raise TranscodeProviderError(
                    "PROVIDER_UNAVAILABLE",
                    "The provider could not securely persist callback credentials.",
                    retryable=True,
                ) from None

        normalized_request = {
            "video": {"bucket": input_bucket, "key": input_key},
            "playlists": [{
                "output_id": OUTPUT_ID,
                "bucket": output_bucket,
                "key": output_key,
                "protocol": profile.packaging,
                "quality_names": [profile.quality_name],
                "encode_format": profile.encode_format,
                "video_codec": profile.video_codec,
                "audio_codec": profile.audio_codec,
                "fragmented": False,
                "custom_qualities": [],
                "use_watermark": False,
                "create_bucket": False,
                "dont_replace": True,
            }],
            "thumbnails": [],
        }
        if lifecycle_hint is not None:
            normalized_request["lifecycle_hint"] = lifecycle_hint
        try:
            execution_plan = build_vod_execution_plan(
                job_id,
                normalized_request,
                webhook_secret_ref=webhook_secret_ref,
                webhook_signing_secret_ref=webhook_signing_secret_ref,
            )
            plan_outputs = build_provider_plan_outputs_v2(
                job_id, normalized_request,
                workflow_version=execution_plan["workflow_version"],
            )
        except (TypeError, ValueError):
            raise TranscodeProviderError(
                "INVALID_INPUT",
                "The requested transcode profile could not be compiled.",
            ) from None

        metadata = {
            "provider_contract_version": CONTRACT_VERSION,
            # Keep the legacy Stage key for progress/revocation; expose the
            # provider-owned output identity separately for artifact joins.
            "output_id": OUTPUT_ID,
            "provider_output_id": plan_outputs["outputs"][0]["output_id"],
            "output_profile": {
                **profile.to_contract_dict(),
                "encoder": profile.video_codec,
            },
            "result_details": _result_details(reference_id),
        }
        if lifecycle_hint is not None:
            metadata["lifecycle_hint"] = lifecycle_hint
            metadata["lifecycle_hint_source"] = "CALLER"
        validated_trace_context = validate_trace_context(trace_context)
        if validated_trace_context:
            metadata["trace_context"] = validated_trace_context
        command = SubmitJobCommand(
            job_id=job_id,
            idempotency_key=scoped_idempotency_key,
            request_hash=request_hash,
            reference_id=reference_id,
            execution_plan=execution_plan,
            plan_outputs=plan_outputs,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
            outbox_dedupe_key="workflow.dispatch:{}".format(job_id),
            principal=principal,
            project_id=None,
            project_revision_id=None,
            secret_envelopes=tuple(secret_envelopes),
            quota_enforcement_enabled=True,
            metadata=metadata,
            global_active_job_limit=self.config.WORKFLOW_PROVIDER_MAX_ACTIVE_JOBS,
        )
        try:
            result = SubmitJobService(self._repository(required=True)).execute(
                command
            )
        except IdempotencyConflict:
            raise TranscodeProviderError(
                "IDEMPOTENCY_CONFLICT",
                "The idempotency_key was already used with a different request.",
            ) from None
        except ProviderAdmissionCapacityExceeded:
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "Provider admission is saturated; retry with bounded backoff.",
                retryable=True,
            ) from None
        except TenantSubmissionRateExceeded:
            raise TranscodeProviderError(
                "RESOURCE_EXCEEDED",
                "The tenant's rolling submission rate limit has been reached.",
                retryable=True,
            ) from None
        except TenantQuotaExceeded:
            raise TranscodeProviderError(
                "RESOURCE_EXCEEDED",
                "The tenant's active-job quota has been reached.",
                retryable=True,
            ) from None
        except TenantQuotaPolicyMissing:
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "A tenant quota policy is not configured.",
            ) from None
        except CapacityUnavailable:
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "Provider execution capacity is temporarily unavailable.",
                retryable=True,
            ) from None
        except AuthorizationError:
            raise TranscodeProviderError(
                "PERMISSION_DENIED",
                "The authenticated principal is not authorized for provider admission.",
            ) from None
        except (OSError, RuntimeError, SQLAlchemyError):
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "The durable transcode provider is temporarily unavailable.",
                retryable=True,
            ) from None
        except (TypeError, ValueError):
            raise TranscodeProviderError(
                "INVALID_INPUT", "The transcode request is invalid."
            ) from None
        except Exception:
            raise TranscodeProviderError(
                "INTERNAL", "The provider could not accept the transcode request."
            ) from None

        return result

    def get_status(self, job_id, principal):
        if not isinstance(job_id, str):
            raise TranscodeProviderError("INVALID_INPUT", "job_id is required.")
        try:
            uuid.UUID(job_id)
        except (TypeError, ValueError, AttributeError):
            raise TranscodeProviderError(
                "INVALID_INPUT", "job_id must be a provider-issued UUID."
            ) from None
        try:
            snapshots = GetJobStatusService(
                self._repository(required=True)
            ).execute([job_id], principal)
        except AuthorizationError:
            raise TranscodeProviderError(
                "NOT_FOUND", "No transcode job exists for this tenant."
            ) from None
        except Exception:
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "The provider could not read the transcode job.",
                retryable=True,
            ) from None
        snapshot = snapshots.get(job_id) if isinstance(snapshots, dict) else None
        if not isinstance(snapshot, dict):
            raise TranscodeProviderError(
                "NOT_FOUND", "No transcode job exists for this tenant."
            )
        return snapshot

    def cancel(self, job_id, principal):
        if not isinstance(job_id, str):
            raise TranscodeProviderError("INVALID_INPUT", "job_id is required.")
        try:
            uuid.UUID(job_id)
        except (TypeError, ValueError, AttributeError):
            raise TranscodeProviderError(
                "INVALID_INPUT", "job_id must be a provider-issued UUID."
            ) from None
        try:
            return CancelJobService(
                self._repository(required=True)
            ).execute(job_id, principal, "transcode-provider-v1")
        except AuthorizationError:
            raise TranscodeProviderError(
                "NOT_FOUND", "No transcode job exists for this tenant."
            ) from None
        except ValueError:
            raise TranscodeProviderError(
                "INVALID_INPUT", "The cancellation request is invalid."
            ) from None
        except Exception:
            raise TranscodeProviderError(
                "PROVIDER_UNAVAILABLE",
                "The provider could not request transcode cancellation.",
                retryable=True,
            ) from None
