# Transcode Provider gRPC Contract v1

**Status:** The provider-side v1 contract implementation is merged in [PR #647](https://github.com/mojtaba-arvin/video-service/pull/647). This document describes the v1 source proto and the provider's actual advertised capability boundary. Issue #613 remains open only until the separate Analysis Engine interoperability gate (T1.7) passes.

**Proto source:** `video-streaming/video_streaming/grpc/protos/transcode_provider.proto`

**Package:** `video_service.provider.v1`

**Service:** `TranscodeProvider`

## 1. Boundary and ownership

`video-service` owns the provider contract and its implementation. The separate Video Intelligence Analysis Engine generates its own client from the published proto and calls this service only. It must not import provider Python internals or access Celery, Redis, PostgreSQL, storage SDKs, FFmpeg commands, or provider tables directly.

The provider delegates to the existing durable VOD workflow and Celery/FFmpeg execution path. It does not host Temporal, ASR, OCR, VLM inference, embeddings, vector retrieval, or Analysis Engine artifacts.

## 2. RPC surface

| RPC | Purpose | Scope |
|---|---|---|
| `GetCapabilities` | Discover exact supported profiles, contract policy, readiness, tenant limits, and artifact-accounting support | `video.jobs:read` |
| `SubmitTranscode` | Submit one asynchronous transcode job with an optional advisory artifact lifecycle hint | `video.jobs:create` |
| `GetTranscodeStatus` | Read tenant-scoped state, finalized output artifact accounting and per-output resource measurements | `video.jobs:read` |
| `CancelTranscode` | Request idempotent cancellation | `video.jobs:cancel` |

`WatchTranscode` is optional and is not implemented in v1. `GetCapabilities.watch_supported` is false. Consumers poll `GetTranscodeStatus`; they must not assume a streaming RPC exists.

All RPCs require OIDC authentication. The `tenant_id` must match the authenticated principal's tenant. Status and cancellation requests for a different tenant are returned as `NOT_FOUND` to avoid cross-tenant job enumeration.

## 3. Input and output contract

### Input

- `input_uri` is a canonical `s3://bucket/key` object reference.
- Raw media bytes, HTTP URLs, bucket-only references, URI query strings, and URI fragments are not accepted.
- The input bucket/key must be authorized by the authenticated tenant's input storage namespace.
- The provider never accepts a caller-supplied output bucket or key. It selects a destination from the tenant's configured output namespace.

### Output profile

V1 accepts exactly one output profile per job. A request must exactly match an entry returned by `GetCapabilities.supported_profiles`; the response is a live projection of the worker capability registry, not a static codec promise.

A profile is advertised only when a Celery worker has completed the bounded synthetic encode and packaging smoke test for the exact codec, encoder, resolution, pixel format and packaging combination. The record must match the current immutable OCI image digest, FFmpeg version and worker architecture, and its worker heartbeat and evidence must be fresh. Missing, stale, mismatched or unverified records are excluded. If no verified records are available, the provider reports `provider_ready=false`, advertises no profiles and fails new submissions closed.

The default worker qualification allowlist contains four 144p software profiles: H.264 and HEVC across HLS and DASH. VP9 remains an optional internal candidate and is excluded from the default allowlist; it is advertised only when explicitly added to `FFMPEG_CAPABILITY_PROFILE_IDS` and backed by fresh, exact-image worker smoke evidence. The public list is always a live projection of verified records. Other resolutions remain candidates until explicitly allowlisted and independently smoke-tested. Hardware paths remain unprobed until a hardware-specific execution adapter exists. AV1 and standalone CMAF are not in the v1 candidate catalog. Consumers must use the exact dimensions and bitrates returned by `GetCapabilities`, not hardcode a bitrate table. An `audio_bitrate_bps` value of zero selects the advertised default for the selected profile.

The provider never silently substitutes another codec or packaging format. When at least one verified profile exists, a request outside that allowlist fails with `INVALID_INPUT`; when no fresh verified profiles exist, new submissions fail closed with retryable `PROVIDER_UNAVAILABLE`.

The provider chooses a deterministic manifest key under the tenant output prefix using the tenant, authenticated OIDC issuer/subject, and idempotency key. A completed job returns provider-owned manifest URI(s), currently `s3://` references. The provider does not expose internal staging paths.

## 4. Durable asynchronous lifecycle

- `SubmitTranscode` returns a stable `job_id` without waiting for FFmpeg completion.
- Jobs are persisted through the existing durable workflow repository/outbox. Callers may restart and continue polling by `job_id`.
- States exposed by the contract are `QUEUED`, `RUNNING`, `COMPLETED`, `FAILED`, `CANCEL_REQUESTED`, and `CANCELLED`.
- Provider-internal terminal state `FINISHED` maps to contract state `COMPLETED`.
- `CancelTranscode` is idempotent. It records durable cancellation and best-effort signals the existing worker path. A cancellation request does not promise that already completed work can be undone.
- `GetTranscodeStatus` returns only available/published manifest artifacts, not internal stage artifacts or local paths.

## 5. Idempotency, quotas, and rate limits

- `idempotency_key` is required and must contain 1–128 ASCII letters, digits, dot, underscore, colon, or hyphen.
- Idempotency is scoped to the authenticated tenant/principal. Repeating the same key and same request returns the original job. Reusing the key with a different request returns `IDEMPOTENCY_CONFLICT`.
- Idempotent replays do not consume another submission-rate slot.
- `GetCapabilities` returns `tenant_max_active_jobs`, `tenant_max_submissions_per_minute`, and `submission_rate_window_seconds` for the authenticated tenant.
- Active-job quota and submission-rate policy are separate controls. Terminal jobs release active-job capacity but remain in the rolling submission window.
- Submission rate is enforced per tenant over a rolling 60-second window using durable job admission in PostgreSQL. The tenant policy row is locked during admission, so concurrent submissions for one tenant cannot race past the limit. The existing tenant/created-at index supports the count. No process-local counter or Redis-only limiter is used.
- Existing tenant quota policies receive a migration default of 60 submissions/minute. Operators can set an explicit per-tenant limit through the quota administration RPC. The policy change is versioned and audited.
- Quota audit events expose `max_submissions_per_minute_available`. New events set it to true. Historical audit rows created before this field existed remain unknown (`NULL` in storage); the RPC returns numeric sentinel 0 with availability false rather than inventing the migration default for past events.
- Missing tenant quota policy, disabled durable dispatch, disabled quota enforcement, or missing tenant output storage makes the provider report `provider_ready=false`.

## 6. Callbacks and resource budgets

Callbacks are optional. If supplied, `callback_url` must be an allowed public HTTPS destination and is validated with the provider's SSRF-resistant DNS-pinned webhook transport. Redirects are not followed. An optional caller-owned HMAC-SHA256 signing secret is encrypted in the provider's job-secret store. Callback delivery is a wake-up notification; consumers retrieve final state and output references using `GetTranscodeStatus`. Callback capability is reported only when provider secret encryption is configured.

The v1 request schema contains `resource_budget` for forward compatibility, but v1 cannot enforce caller-declared CPU or memory ceilings. Therefore any present `resource_budget` is rejected with `RESOURCE_EXCEEDED`; it is never silently ignored. `GetCapabilities.resource_budget_supported` is false.

## 7. Per-output resource usage

V1 accepts one logical output profile per job, so `GetTranscodeStatus.resource_usage` describes that output. `GetCapabilities.resource_usage_supported` is true. The message carries immutable attempt and artifact IDs so consumers can trace every measurement to the provider's durable records.

- `cpu_seconds` is the sum of measured process CPU samples across durable attempts for the output, including failed retries. If some attempts lack a sample, the measured subtotal is accompanied by `cpu_seconds_attempt_coverage` in `unavailable_fields` and `coverage=PARTIAL`; missing attempts are never treated as zero.
- `peak_rss_bytes` is the maximum measured resident set size across those attempts; incomplete attempt coverage is reported explicitly.
- `output_bytes` is the sum of object sizes verified by object-store HEAD readback for the latest artifact-producing attempt of each output stage. It is not inferred from a manifest or an unverified local file size, and earlier retry artifacts are not added again.
- `input_duration_seconds` comes from the durable FFprobe input-analysis attempt. `encoder` comes from the exact verified worker profile used by the provider.
- `gpu_seconds` is optional and is omitted when no trusted device-level meter exists. The provider never reports zero as a placeholder for unknown GPU usage.
- `measurement_source` identifies the process attempt meter, FFprobe and object-store HEAD sources. `measured_fields` and `unavailable_fields` make partial coverage explicit; `coverage` is `PARTIAL` whenever any field is unavailable.
- Failed jobs retain measured CPU/RSS and input-duration evidence from their attempts. `output_bytes` remains absent unless the published output objects pass readback verification.

## 8. Artifact accounting and lifecycle hints

V1 advertises `artifact_accounting_supported` and `artifact_lifecycle_hints_supported`. `GetTranscodeStatus.outputs` contains every finalized output artifact from the latest artifact-producing attempt of each output stage, not only the manifest. Each record includes immutable `artifact_id` and `attempt_id` values.

`size_bytes`, `checksum_sha256` and `measurement_source` are returned only when the object-store HEAD readback verified the uploaded size, checksum and attempt metadata. `readback_verified` is optional so older or unverified records are not misrepresented. Earlier retry artifacts are not returned again as current output artifacts.

Callers may optionally supply `lifecycle_hint` as `HOT`, `WARM` or `COLD`. The hint is persisted in job metadata and echoed on each output artifact with source `CALLER`. It is advisory metadata only: it does not change object-store storage class, retention, deletion or lifecycle policy. An omitted hint stays omitted; `UNSPECIFIED` or unknown values are rejected rather than silently defaulted. Provider policy may be represented as a source in a future version, but v1 does not invent a policy hint.

## 9. Error taxonomy

Every response error has a stable enum code, safe message, and `retryable` flag.

| Code | Meaning | Retry guidance |
|---|---|---|
| `INVALID_INPUT` | Malformed URI, unsupported profile, missing field, or invalid callback | Correct the request; do not retry unchanged |
| `RESOURCE_EXCEEDED` | Tenant quota/rate limit reached or unsupported resource budget supplied | Retry after capacity/quota recovery only when `retryable=true`; otherwise correct the request or submit a new Job |
| `PROVIDER_UNAVAILABLE` | Durable repository, dispatch capacity, quota policy, callback validation dependency, or provider capacity unavailable | Retry with bounded backoff when `retryable=true` |
| `NOT_FOUND` | Job is not visible to this tenant | Do not retry an unchanged cross-tenant request |
| `CANCELLED` | Job reached the cancelled terminal state | Terminal |
| `IDEMPOTENCY_CONFLICT` | Same idempotency key used for a different request | Use a new key or restore the original request |
| `PERMISSION_DENIED` | Authenticated principal lacks the required scope or tenant context | Correct authorization |
| `INTERNAL` | Unexpected provider failure | Retry only according to caller policy; report persistent failures |

Internal exception messages, database identifiers, queue names, and storage implementation details are not returned.

### Client retry and saturation policy

V1 does not return a numeric `Retry-After` value. When an error has
`retryable=true`, clients should use full-jitter exponential backoff: start
with a 1-second ceiling, double the ceiling after each retry, and cap it at
30 seconds. A client may stop earlier according to its own request deadline.

For `SubmitTranscode`, every retry of the same logical request must reuse the
same tenant/principal-scoped `idempotency_key` and identical request fields.
This recovers the original stable Job ID if the response was lost after the
provider committed the Job. Never generate a new key merely because an RPC
timed out. Once a Job ID is returned, stop resubmitting and use
`GetTranscodeStatus` to observe that Job.

A broker outage after Job acceptance does not make the Job unaccepted: the
PostgreSQL Job and transactional outbox are authoritative. The relay retries
publication from the durable outbox; callers must continue polling the same
Job rather than creating replacement work. An outbox row that exhausts its
bounded retry budget requires operator reconciliation and must not be hidden
by client resubmission.

Do not retry unchanged requests for `INVALID_INPUT`, `PERMISSION_DENIED`,
`NOT_FOUND`, or non-retryable `RESOURCE_EXCEEDED`/`PROVIDER_UNAVAILABLE`.
A quota/rate-limit response marked retryable may be retried after the relevant
window or capacity condition recovers. The `retryable` bit is authoritative;
error text is not a machine-readable retry signal.

## 10. Version and compatibility policy

- Contract package version: `video_service.provider.v1`.
- Breaking changes require a new package version (for example `v2`); fields and enum values in v1 are not repurposed.
- A previous major contract version remains callable for at least **365 days** after a successor is generally available.
- Deprecation notice is at least **90 days** before removal.
- These values are returned by `GetCapabilities` and must match the published compatibility statement.

## 11. Code generation and verification

From `video-streaming/`:

```sh
bash scripts/generate_grpc_codes.sh
python -m unittest discover -s tests -p 'test_transcode_provider_*.py'
```

The generation script processes every `.proto` source in `video_streaming/grpc/protos`, produces package-local stubs, and copies standalone example stubs. The dedicated gRPC integration job must set `VIDEO_STREAMING_REQUIRE_GRPC_TESTS=1`, so missing generated modules cannot silently skip the contract tests.

Provider-side tests cover profile discovery, URI validation, durable plan delegation, idempotency, encrypted callbacks, quota/rate admission, tenant isolation, status mapping, cancellation and error semantics. The gRPC suite also starts an ephemeral loopback server and exercises `GetCapabilities`, `SubmitTranscode`, and `GetTranscodeStatus` through the generated client stub, acting as a fake Engine-compatible consumer without cloud credentials or customer infrastructure.

This loopback fake consumer is provider-side interoperability evidence but does **not** satisfy T1.7. T1.7 requires a minimal caller in the separate Analysis Engine repository to submit through the published gRPC contract and receive a completed output reference. Until that cross-repository smoke test and exact-head CI pass, Issue #613 remains open.
