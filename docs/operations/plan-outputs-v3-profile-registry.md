# PlanOutputs v3 qualified profile registry

PlanOutputs v3 does not consume the generic worker capability matrix. That
matrix is intentionally limited to profiles smoke-tested by the ordinary
Celery worker and does not qualify hardware encoders. The planner requires a
paired set of profiles:

- one verified hardware speed profile using `av1_nvenc` or `hevc_nvenc`;
- one verified software storage profile using `libsvtav1`.

The gRPC/MCP planning service reads the dedicated registry configured by
`PLAN_OUTPUTS_V3_PROFILE_REGISTRY_PATH`. The path must be absolute and point
to a regular, non-symlink file that is not group/world writable. The registry
must be no larger than 1 MiB. Missing, stale, mismatched, expired, malformed,
or incomplete evidence fails closed and the service returns
`PROVIDER_UNAVAILABLE`; it never synthesizes or upgrades a candidate profile
into a qualified one.

## Registry envelope

The JSON document uses schema version 1 and contains:

- `image_identity`: exact immutable OCI image digest used by the provider;
- `ffmpeg_version`: exact FFmpeg version string from that image;
- `worker_architecture`: target worker architecture (defaults to the current
  process architecture unless `PLAN_OUTPUTS_V3_WORKER_ARCHITECTURE` is set);
- `generated_at_unix` and `expires_at_unix`: a bounded one-hour registry
  validity window;
- `profiles`: at most 64 individually qualified profiles.

Every profile must be enabled, have status `verified`, and match the envelope
image, FFmpeg version and architecture. It must include a stable profile ID,
codec family, encoder, path, dimensions, base bitrate, preset, packaging,
pixel format/bit depth/chroma, encoder version, CPU measurement, smoke-test
identity, evidence SHA-256, and evidence creation/expiry timestamps. Hardware
profiles additionally require a hardware evidence SHA-256, hardware class,
device identity, driver version and runtime version. Software profiles must
not claim hardware identity.

The planner independently revalidates the profile records, including the
one-hour smoke-evidence lifetime, exact image identity, codec/encoder pairing,
and hardware/software path compatibility. A registry containing multiple
otherwise-valid records for the same required encoder is rejected as
ambiguous by the planner.

## Production qualification

The registry must be produced only by the dedicated-host qualification
workflow after the exact immutable candidate image has passed end-to-end
probe/encode/package/read-back checks and the hardware identity and driver
evidence have been captured. CI synthetic evidence is not a substitute for
dedicated-host capacity or hardware evidence.

Issue #625 tracks the outstanding licensed-corpus and qualified-hardware
evidence. Until that work publishes a current registry for the deployed image,
PlanOutputs v3 remains fail-closed and unavailable for production planning.
No placeholder profile, assumed GPU, or manually fabricated evidence is
permitted.
