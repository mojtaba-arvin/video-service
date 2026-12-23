# FFmpeg runtime capability discovery

## Purpose

The worker-local probe in `video_streaming.ffmpeg.capability_probe` records
what the current FFmpeg binary contains and what the current host exposes.
Compiled encoder presence is candidate evidence only. The profile matrix in
`video_streaming.ffmpeg.capability_matrix` runs an actual synthetic encode and
packaging operation before a software profile can be marked verified.

This data feeds the versioned provider capability registry in Issue #613; it
does not create a second public API.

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
discovery. Evidence expires after one hour by default; a different image,
FFmpeg version, architecture, future timestamp or expired record is rejected.

## Matrix and hardware boundary

The matrix is explicit over codec, encoder, width, height, pixel format,
packaging and execution path. Software profiles are verified by a bounded
FFmpeg synthetic-source encode into HLS or DASH, followed by manifest and
segment existence checks. Hardware profiles remain `unprobed` until a
hardware-specific device initialization and execution adapter exists. A
compiled NVENC/QSV/VAAPI encoder or a visible device node alone is not proof
that the host driver can encode.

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

Issue #623 supplies provider-side discovery data to the existing versioned
registry in #613. Only `verified` and fresh profile records may populate
`GetCapabilities.supported_profiles`; submission must reject any profile
outside that same registry. If discovery is absent, stale or fails, advertise
no newly verified profile and return an explicit unavailable/unsupported
result. Keep production codec defaults and feature flags unchanged.

Rollback by removing the worker registration hook or registry projection while
retaining the probe and tests for diagnostics.
