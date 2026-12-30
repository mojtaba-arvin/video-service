# Deterministic scene analysis

Issue: [#708](https://github.com/mojtaba-arvin/video-service/issues/708)

The provider scene-analysis adapter uses FFmpeg's `scdet` filter at a fixed threshold and the `entropy` filter in both normal and frame-difference modes. It decodes every frame; there is no time-based sampling that could silently skip a short scene.

## Evidence and algorithm

- Scene boundary detector: `scdet=threshold=10.0`.
- Spatial complexity input: normalized luma entropy for each decoded frame.
- Temporal complexity input: normalized luma frame-difference entropy.
- Per-shot score: mean of the two per-frame means, rounded to six decimal places and constrained to the finite interval [0, 1].
- Model versions: `scdet-entropy-v1` and `luma-spatiotemporal-entropy-v1`.
- Sampling policy: `all-decoded-frames-v1`.
- Shot boundaries are derived from frame presentation timestamps normalized to zero. The result must cover the complete source duration with contiguous, non-empty intervals.
- Cuts closer than the configured minimum shot duration are suppressed. A final short tail is merged into the preceding shot; this is recorded in the analysis result.

The complexity score is an encoding-work proxy only. It is not a perceptual quality metric, codec benchmark, bitrate prediction, or hardware-capacity claim.

## Resource bounds

The adapter enforces input-byte, staged-scratch-byte, duration, decoded-frame, shot-count and wall-clock limits. It writes no analysis scratch files; peak scratch accounting is the already-staged source file size. FFmpeg and ffprobe commands run with a shared deadline, one decoder thread and one filter thread. Any probe, decode, metadata, timestamp or limit failure raises `SceneDetectionError`; no partial or fabricated score is returned.

## Runtime identity and planner gate

Every result records the input SHA-256, source dimensions and duration, FFmpeg and ffprobe version strings, FFmpeg build-configuration SHA-256, filter threshold, sampling policy, model versions and analysis fingerprint. The caller may also supply the immutable OCI image digest.

A result remains `unqualified` by default. `to_planner_shots()` refuses to export PlanOutputs inputs unless the caller supplies an immutable image digest and explicitly marks image qualification as externally verified. That flag must only be set after the digest has been pulled back and qualified by the worker-image pipeline in [#725](https://github.com/mojtaba-arvin/video-service/issues/725).

## CI fixtures

The integration suite creates synthetic FFV1 media with lavfi: hard cuts, fades, low-motion content and high-motion test patterns. It verifies deterministic output, complete timeline coverage, bounded finite scores, and fail-closed behavior for frame, shot, input, scratch and timeout limits. Final image-specific acceptance remains dependent on the immutable worker image delivered by #725.
