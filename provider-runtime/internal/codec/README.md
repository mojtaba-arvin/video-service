# Evidence-gated codec profile catalog

This package implements profile validation and deterministic selection policy.
It intentionally ships no enabled production profile: callers must supply a
catalog tied to an immutable worker image and real smoke/corpus evidence.

## Status and admission

- candidate: not selectable and must not be enabled;
- verified: exact-image smoke evidence exists; eligible only when provider policy
  explicitly enables the profile in a non-production environment;
- qualified: representative corpus evidence exists; still requires an explicit
  enabled flag and is not production-selectable until status becomes enabled;
- enabled: verified/qualified evidence and provider policy enablement are both
  present; this is the only production-selectable status;
- unsupported: never selectable.

Every verified, qualified, or enabled profile must include an immutable
image digest and smoke evidence digest. Qualified/enabled profiles also require
a corpus evidence digest. Hardware profiles must identify their hardware class.

## Selection order

- live: AV1 NVENC, HEVC NVENC, H.264 NVENC;
- VOD quality: SVT-AV1, x265, x264;
- legacy device: HEVC NVENC, x265, H.264 NVENC, x264;
- maximum compatibility: H.264 NVENC, x264;
- HDR 4K: at least 10-bit 4K HEVC first, then eligible AV1 profiles with at least 10-bit precision.

Automatic fallback is deterministic and returned with a visible reason.
Explicit codec requests never silently downgrade. If an explicit AV1 request
has no eligible AV1 profile, selection fails closed.

This package does not execute FFmpeg or mutate a Job. Integration with the
provider capability registry, PlanOutputs v3 planner and Temporal Activities
remains tracked by #691/#699. Corpus/hardware qualification and production
enablement remain separately evidenced gates (#625/#628).
