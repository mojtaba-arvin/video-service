# FFmpeg runtime capability discovery

## Purpose

The worker-local probe in `video_streaming.ffmpeg.capability_probe` records
what the current FFmpeg binary contains and what the current host exposes. It
is an input to the versioned provider capability registry in Issue #613, not a
second public API.

## Trust levels

- `unavailable`: FFmpeg inventory failed, a required device is absent, or
  device permissions are insufficient.
- `unprobed`: an encoder is compiled in, but this exact worker image/host has
  not passed a matching execution smoke test.
- `verified`: reserved for a future registry writer that can attach a
  successful smoke-test identity to the exact image, host class, codec,
  resolution, pixel format and packaging combination.

Only `verified` records may be returned by provider capability discovery.
The probe intentionally emits an empty `advertised_capabilities` list until
that evidence exists. A compiled encoder name is not proof of usable hardware,
driver, permissions, or successful output.

## Safety and boundedness

FFmpeg commands have a short timeout (default 3 seconds, hard maximum 10).
Missing executables and timeouts produce an unavailable result rather than
crashing worker registration. Device-node checks are observational and do not
open devices or execute a transcode. Device paths are configurable for tests
and deployment integration.

## Provenance

Every record carries the FFmpeg version, immutable worker image identity and
worker architecture. The image identity must be supplied by the deployment
runtime (prefer an OCI digest); a mutable tag is not sufficient provenance.
Do not include tenant identifiers, hostnames, raw command output, or secrets
in the public capability response.

## Integration and rollback

Issue #623 supplies provider-side discovery data to the existing versioned
registry in #613. It must not create another gRPC service or change existing
VOD RPCs. Keep existing production codec defaults and feature flags unchanged.
If discovery fails, publish no newly verified capabilities and retain the
existing explicit unsupported-profile behavior. Roll back by removing the
worker registration hook while retaining this module and its tests for
diagnostics.
