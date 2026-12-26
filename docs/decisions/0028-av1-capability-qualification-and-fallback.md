# ADR 0028 — AV1 capability states, qualification and fallback

- **Status:** Accepted capability and rollout policy; AV1 provider profile integration and production qualification remain pending
- **Date:** 2026-12-26
- **Scope:** This repository's Transcode Provider only
- **Related:** ADRs [0001](0001-vod-package-validation-and-publication.md), [0005](0005-modular-core-and-replaceable-adapters.md), [0017](0017-celery-attempt-lease-worker-integration.md), Issue [#625](https://github.com/mojtaba-arvin/video-service/issues/625), Issue [#687](https://github.com/mojtaba-arvin/video-service/issues/687)
- **Implementation sequence:** [Provider Runtime Migration Plan](../architecture/provider-runtime-migration.md)

## Context

The provider's current static profile catalog includes H.264, HEVC and VP9. The provider's runtime capability registry admits only fresh profiles with a matching smoke-test digest and exact encoder, dimensions, pixel format, packaging and execution path. AV1 is a migration target, but it is not currently a provider-advertised profile merely because a benchmark tool or FFmpeg build contains an AV1 encoder.

The existing software pilot is single-source CPU/software evidence. Issue #625 requires rights-approved representative media, repeated matched-quality comparisons, qualified CPU/GPU hardware and resource/cost accounting. A successful synthetic CI encode or one source file cannot establish production economics, hardware support or a default-selection policy.

The Analysis Engine has its own AV1-first architecture policy. That policy does not prove that this provider supports or has qualified the requested AV1 profiles.

## Decision

### 1. Capability state model

Every provider codec/profile/path combination is classified independently:

| State | Meaning | May be advertised? | May be selected by production default? |
|---|---|---|---|
| `candidate` | Static configuration or encoder binary is present; no exact-image smoke evidence | No | No |
| `verified` | Exact immutable worker image, FFmpeg/encoder version, profile and packaging smoke test passed; evidence digest is fresh | Yes, as an explicitly verified capability | No, not by this state alone |
| `qualified` | Repeated matched-quality tests passed on rights-approved representative media and the target qualified hardware/host; compatibility and resource/cost evidence are attached | Yes, with qualification metadata | Only after a separate rollout decision and staging/host gates |
| `enabled` | A qualified profile is explicitly enabled for a defined rollout/tenant policy | Yes | Only within that explicit policy |
| `unsupported` | The exact profile/path is unavailable or failed qualification | No | No |

A profile's status is bound to the exact image digest, FFmpeg build, encoder/library version, pixel format, bit depth, packaging path and hardware/runtime identity. Expired or mismatched evidence returns the profile to candidate/unavailable; it must not remain verified by stale metadata.

### 2. Profile and evidence identity

A profile record must include at least:

- Stable `profile_id`, codec, encoder, software/hardware path, packaging and profile/bit-depth/pixel-format details.
- Exact worker image digest, FFmpeg version/build configuration, encoder/library version and (for hardware) driver/runtime/device identity.
- Smoke-test ID and manifest SHA-256, test timestamp, evidence expiry and output probe/packaging validation result.
- For qualified profiles: corpus manifest and rights/provenance reference, repeated-run IDs, matched-quality method/results, output size, encode wall time, CPU/GPU time, peak RSS and relevant power/resource measurements.
- Compatibility matrix for target players/devices and explicit fallback profile IDs.

Do not store media bytes, signed URLs, customer secrets or unrestricted input metadata in capability records. Evidence must reference immutable, access-controlled manifests.

### 3. Software AV1 and hardware AV1 are separate paths

- `libsvtav1` is the candidate software encoder for the initial AV1 implementation because it is already represented in the codec benchmarking work. Its presence in a benchmark script is not provider support.
- Hardware encoders are separate profiles with their own exact device, driver, runtime, pixel format, profile and packaging evidence. A software smoke test cannot qualify a hardware path.
- The provider must not infer hardware availability from host GPU presence or a container image label.
- AV1 bit depth, chroma, profile, level, rate-control and packaging combinations are explicit profile properties; do not advertise a broad `av1` capability that hides unsupported combinations.

### 4. Request and fallback semantics

- A request for an explicit codec/profile is exact. The provider must not silently substitute H.264/HEVC, change resolution/bitrate, or downgrade quality when AV1 is unavailable.
- An unavailable or unqualified explicit request returns the existing structured unsupported-profile/invalid-input result; clients may submit a separate request using an explicitly supported fallback profile.
- Automatic selection may choose only a profile that is both verified and enabled by provider policy. The selection reason and exact profile ID are recorded.
- Existing H.264/HEVC behavior remains the compatibility fallback. The provider's current default is unchanged by this ADR.
- AV1 may be smoke-verified and advertised as a non-default capability before the external economics gate, but production-default selection, hardware savings claims and broad enablement require #625 plus the relevant staging/host acceptance.

### 5. Acceptance and rollout gates

- CI uses synthetic media only for deterministic encoder smoke, ffprobe, package validation, manifest integrity and fallback tests. CI evidence is not a licensed-corpus economics result.
- #625 remains the external gate for representative rights-approved media, repeated matched-quality comparisons, qualified CPU/GPU hardware and transparent resource/cost accounting.
- #627 and #628 remain independent staging and deployed-host gates for production worker enablement and resource isolation.
- The Analysis Engine's AV1-first policy remains Engine-owned; this ADR defines only provider capabilities and does not change the provider gRPC contract or implement Engine planning.

## Consequences

The provider can distinguish an encoder that merely exists from a profile that is verified, qualified and explicitly enabled. AV1 implementation can proceed without making unsupported production claims. Existing H.264/HEVC defaults remain stable until exact external evidence and rollout gates pass.
