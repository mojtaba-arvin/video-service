# FFmpeg runtime qualification

## Production baseline

The production image uses Python 3.12.11 on Alpine 3.22, pinned to the OCI base manifest `python:3.12.11-alpine3.22@sha256:efcdfa6a6b2fd2afb9c7dfa9a5b288a6f68338b5cfdebe6b637d986067d85757`. CI verifies that the versioned tag still resolves to this digest, and the release workflow passes the digest explicitly. The FFmpeg package is pinned to Alpine's `ffmpeg=6.1.2-r2` package for the current baseline. The package is installed from the matching Alpine 3.22 repositories; the build fails closed if that exact package version is no longer available.

The package pin is intentionally separate from the FFmpeg source version reported by `ffmpeg -version`. Qualification evidence records both, plus FFprobe, Python, Alpine, architecture, build configuration, encoder/decoder inventory, image size, and image build duration. The before/after comparison records full 40-character source commit SHAs: the pre-pin baseline must differ from the candidate, and the cached candidate build and no-cache rebuild must use the same SHA.

## Hardware capability boundary

The inventory is a list of encoders compiled into the image. It is not proof that a host has an NVIDIA, Intel, AMD, VAAPI, or other hardware device available, that its driver ABI is compatible, or that a hardware encode succeeds. Hardware runtime qualification must be run on an explicitly provisioned and identified worker host; CI must not turn a CPU runner into GPU acceptance evidence.

## Upgrade procedure

1. Select an Alpine base and FFmpeg APK package version that are available for the supported target architecture(s), and resolve the immutable OCI manifest digest for the base image.
2. Update `PYTHON_BASE_IMAGE` and `FFMPEG_PACKAGE_VERSION` together in the production Dockerfile, CI qualification, and product-release workflow. Keep the CI tag-to-digest assertion aligned with the Dockerfile and release build.
3. Build the production image and retain the generated `ffmpeg-runtime-qualification` artifact.
4. Compare FFmpeg/FFprobe versions, build configuration, encoder/decoder inventory, image size, and build duration against the previous accepted artifact.
5. Run the existing HLS/DASH/CMAF, gRPC/Celery, S3 readback, and cgroup-v2 acceptance lanes on the exact image.
6. Run hardware-specific probes only on hosts with declared devices and drivers. Record device, driver, runtime, and successful encode evidence separately.

## Rollback

Restore the previous known-good Alpine base and FFmpeg APK version together, rebuild the image from the same source revision, and verify the resulting image digest and full runtime acceptance. Do not copy FFmpeg binaries or shared libraries across Alpine/musl versions. Do not change production codec defaults as part of a runtime package update.

## Current qualification status

**Accepted on protected `main` — 2026-12-23.** Source commit `edbec55c1d7a7d9555320511cc404e063ae8aa16`; exact-main CI [run #51390991519](https://github.com/mojtaba-arvin/video-service/actions/runs/51390991519) completed with Quality Gates success. This is repository/CI runtime acceptance, not proof of a deployed GPU host.

- Runtime: Python `3.12.11`, Alpine `3.22.2`, FFmpeg/FFprobe `6.1.2` (`ffmpeg-6.1.2-r2`), x86_64.
- Base OCI manifest: `python:3.12.11-alpine3.22@sha256:efcdfa6a6b2fd2afb9c7dfa9a5b288a6f68338b5cfdebe6b637d986067d85757`.
- Reproducibility comparison: baseline/current/no-cache rebuild image sizes `1,072,837,795` / `1,072,837,804` / `1,072,837,805` bytes; maximum delta 10 bytes (0.0%, within 1.0% tolerance). Baseline and no-cache rebuild durations were 74s and 75s (1s delta). Runtime manifests and base-image digest match.
- Separate production container build artifact records image size `1,072,837,804` bytes and build duration 109s.
- Exact-main acceptance passed: Python 3.9/3.12 gRPC-Celery-FFmpeg-storage; Redis/Celery durable recovery and worker process restart; PostgreSQL durable workflow/outbox; S3/KMS; cgroup-v2; production container build and OCI source identity; AWS-free durable dispatch; Local Docker Compose OIDC/TLS; synthetic JIT CMAF; regression and documentation links.
- Artifacts: [production runtime qualification](https://github.com/mojtaba-arvin/video-service/actions/runs/51390991519/artifacts/17688282025), [runtime reproducibility comparison](https://github.com/mojtaba-arvin/video-service/actions/runs/51390991519/artifacts/17685714812), and [JIT CMAF benchmark](https://github.com/mojtaba-arvin/video-service/actions/runs/51390991519/artifacts/17687194392).

**Hardware boundary:** the artifact explicitly records hardware runtime validation as not performed because it requires an explicitly provisioned host. Compiled encoder inventory is not proof of available devices, compatible drivers, or successful hardware encoding. That capability-probe and host-evidence work remains in #623. No production codec default, durable-dispatch flag, or hardware claim was changed by this qualification.
