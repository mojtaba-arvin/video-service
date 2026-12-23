# FFmpeg runtime capability discovery

## Purpose

The worker-local probe in `video_streaming.ffmpeg.capability_probe` records
what the current FFmpeg binary contains and what the current host exposes.
Compiled encoder presence is candidate evidence only. The profile matrix in
`video_streaming.ffmpeg.capability_matrix` runs an actual synthetic encode and
packaging operation before a software profile can be marked verified.

This data feeds the versioned provider capability registry in Issue #613; it
does not create a second public API. The Celery worker writes the verified
matrix and encoder/device candidate inventory to a short-lived JSON registry
file shared with the gRPC process in the same service container.

## Trust levels

- `unavailable`: FFmpeg inventory failed, a required device is absent, device
  permissions are insufficient, or the exact smoke test failed.
- `unprobed`: an encoder is compiled in, but this exact worker image/host has
  not passed a matching execution smoke test.
- `verified`: the exact codec, encoder, resolution, pixel format, packaging
  and software/hardware path passed a synthetic encode and packaging readback.
  The record includes a deterministic smoke-test ID and immutable provenance.

Only fresh `verified` records matching the exact OCI image digest, FFmpeg
version and worker architecture may be exposed by provider capability
discovery. The registry also requires a live worker heartbeat (120-second
default maximum age); a worker shutdown removes it and a crash makes it
unusable shortly after heartbeats stop. Smoke evidence expires after one hour
by default; a different image, FFmpeg version, architecture, future timestamp
or expired record is rejected.

## Matrix and hardware boundary

The matrix is explicit over codec, encoder, width, height, pixel format,
packaging and execution path. Software profiles are verified by a bounded
FFmpeg synthetic-source encode into HLS or DASH, followed by manifest and
segment existence checks. Hardware profiles remain `unprobed` until a
hardware-specific device initialization and execution adapter exists. A
compiled NVENC/QSV/VAAPI encoder or a visible device node alone is not proof
that the host driver can encode.

## Worker lifecycle and configuration

Celery `worker_ready` performs the candidate inventory and the configured
software-profile smoke tests, then atomically writes the registry. The
`heartbeat_sent` signal refreshes only the liveness timestamp; it does not
extend the smoke-test evidence lifetime. `worker_shutdown` removes the
registry. The gRPC process reads the same file on each capability/submission
decision and fails closed if it is missing, stale or mismatched.

Set `VIDEO_SERVICE_IMAGE_IDENTITY` to the exact OCI image digest at deploy
time. The default profile allowlist qualifies four 144p HLS/DASH software
profiles for H.264 and HEVC. VP9 remains an optional internal candidate but is
excluded from the default allowlist; it is advertised only when explicitly
added to `FFMPEG_CAPABILITY_PROFILE_IDS` and backed by fresh smoke evidence.
AV1 and standalone CMAF are not in the provider-v1 candidate catalog. Higher
resolutions are not advertised unless they are added to
`FFMPEG_CAPABILITY_PROFILE_IDS` and pass their own smoke tests. If the image
digest or profile allowlist is missing, no profiles are registered.

## Safety and boundedness

FFmpeg commands have a short timeout (default 10 seconds, hard maximum
30 seconds), one encoder thread and a synthetic source. No customer media,
cloud credentials, storage writes or external network access are used. Missing
executables and timeouts produce unavailable evidence rather than crashing
worker registration. Device-node checks are observational and do not open
devices or execute a transcode.

## Provenance

Every record carries the FFmpeg version, immutable worker image identity and
worker architecture. The image identity must be an OCI digest in the form
`sha256:<64 lowercase hex characters>`; a mutable tag is not sufficient.
Do not include tenant identifiers, hostnames, raw command output, or secrets
in the public capability response.

## Integration and rollback

Issue #623 supplies provider-side discovery data to the versioned registry
consumed by #613. The worker lifecycle writer and live gRPC capability
projection/submission allowlist are implemented together in PR #647. Only
`verified` and fresh profile records may populate
`GetCapabilities.supported_profiles`; submission rejects any profile outside
that same registry. The default allowlist is four 144p HLS/DASH software
profiles (H.264 and HEVC); VP9 remains opt-in and requires its own fresh smoke
evidence. If discovery is absent, stale or fails, advertise no newly verified
profile and return an explicit unavailable/unsupported result. The separate
Analysis Engine interoperability gate remains tracked in #635. Keep production
codec defaults and feature flags unchanged.

Rollback by removing the worker registration hook or registry projection while
retaining the probe and tests for diagnostics.
