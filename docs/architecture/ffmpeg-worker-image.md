# FFmpeg 7.1 candidate worker image

## Purpose and safety boundary

This is a separately built candidate image for the provider worker migration. It is not referenced by `compose.yaml`, the current production Dockerfile, or any deployment manifest. The existing runtime remains on its current FFmpeg package until the separate migration and production-admission gates are satisfied.

The image is built and smoke-tested in CI, then published to GHCR only from a successful push to `main`. Its commit-specific tag is a locator; consumers must pin the recorded OCI digest, never the tag. The publish workflow records the digest and a read-back qualification manifest as a run artifact.

## Pinned toolchain

| Component | Pin |
|---|---|
| Python base | `python:3.12-alpine3.25@sha256:fbf2c61c22a913e496b04e7cba07834d2b927f92970b5d2b68fdb1f648773474` |
| Alpine package release | `v3.25` |
| FFmpeg package | `ffmpeg7=7.1.6-r0` |
| H.264 library | `x264-libs=0.164.3108-r1` |
| HEVC library | `x265-libs=4.2-r0` |
| Software AV1 library | `libSvtAv1Enc=4.3.1-r0` |

The package lock is deliberately separate from the deployed image. The machine-readable capability manifest records FFmpeg build flags, the global pixel-format inventory, and each encoder's own advertised pixel formats and bit depths (queried from `ffmpeg -h encoder=...`, never inferred from the global list). CI encodes every advertised canonical 4:2:0 depth for `libx264`, `libx265`, and `libsvtav1`, then verifies the resulting codec and pixel format with ffprobe. It packages H.264, HEVC, and AV1 through HLS and DASH; HEVC and AV1 HLS use fragmented MP4. The media files and SHA-256 inventory are uploaded as a workflow artifact, downloaded again, hash-checked, and probed again. The existing H.264 package-validation suite also runs inside the candidate image.

## Hardware evidence

The CI image is CPU-only. Its encoder inventory is not proof of device availability, NVENC capability, throughput, or capacity. The qualification manifest always marks hardware qualification as `not_qualified`. Any hardware profile still requires exact image/runtime/device evidence and the dedicated-host acceptance gate (#628); licensed corpus qualification remains separate (#625).

## Rebuild and evidence

- PRs build the candidate image locally and run `scripts/qualify_ffmpeg_worker_image.py`.
- A successful `main` push publishes `ghcr.io/mojtaba-arvin/video-service-worker-ffmpeg7:ffmpeg-7.1.6-<commit-sha>`.
- The publish job pulls the tag back, reruns the same qualification, and records the OCI manifest digest in `image-manifest.json`.
- The artifact `ffmpeg-worker-image-<commit-sha>` is the authoritative registry build/read-back evidence. The PR qualification artifact separately contains the encoder capability manifest and media artifact read-back evidence. Pin the image as `ghcr.io/mojtaba-arvin/video-service-worker-ffmpeg7@sha256:<digest>`. The image runs as UID `10001` in the existing `video` group; writable application-source bind mounts must be writable by that identity.

No production default, deployed image, codec selection, customer media, or worker dispatch is changed by this candidate.
