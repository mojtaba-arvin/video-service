# Changelog

## [0.2.1] - 2026-12-26

### Added
- Completed the repository-owned Transcode Provider v1 contract implementation through T1.1–T1.6, including versioned gRPC submission/status/cancel behavior, capability discovery, verified encoder-profile admission, tenant boundaries, and compatibility coverage.
- Added provider-side tenant-load, retry/redelivery, durable recovery, resource-accounting, and trace-context regression evidence.
- Consolidated external staging and worker-host acceptance checklists so the Celery-era baseline has a clear, non-duplicated blocked backlog.

### Changed
- Reconciled the provider roadmap and execution plan to distinguish completed repository software from external T1.7, staging, worker-host, and licensed-media/hardware acceptance.
- Clarified that this release is the final pre-migration Celery-era baseline for this repository; the planned Temporal/Go/AV1/PlanOutputs/OTel v2 migration is a later architecture change, not an Analysis Engine migration.

### Compatibility and rollout
- No intentional breaking change to the existing VOD API or versioned Transcode Provider gRPC contract is introduced by this release.
- This release does not migrate orchestration to Temporal, replace the current Python/Celery runtime with Go, change codec defaults to AV1, or claim PlanOutputs/OTel v2 migration is complete.
- Durable-dispatch, cgroup-v2 enforcement, filesystem byte quotas, scratch reapers, and production codec-default changes remain disabled unless their separate owner-approved acceptance gates pass.
- All repository-level software work for this Celery-era baseline is complete; remaining items are blocked on external prerequisites. This is not a claim that all Issues are closed or that staging/production acceptance has passed.

### Outstanding external acceptance gates
- **#613 / #635 — T1.7:** a real, independently maintained Analysis Engine client must exercise the published Provider gRPC contract. A fake consumer is not sufficient. The Analysis Engine remains a separate system and is not implemented here.
- **#627 — staging:** provisioned PostgreSQL/broker/worker topology, workload identity, durable-dispatch kill/restart and redelivery, tenant-load evidence, measured SLO baselines, real alert receiver acknowledgement, and rollback/forward-recovery rehearsal.
- **#628 — worker host:** deployed delegated cgroup-v2 acceptance and hard per-Attempt filesystem byte-quota backend/limits on a real quota-capable filesystem. Keep `ATTEMPT_CGROUP_V2_ENABLED=false` and quota/reaper enforcement disabled until owner sign-off.
- **#625 — codec economics:** rights-approved representative short-form, long-form, HDR and low-light/motion-heavy corpus plus qualified CPU/GPU hardware and reproducible raw measurements.

The former tracking Issues #629, #631 and #633 were closed as not planned after their remaining external acceptance checklists were consolidated into #628 and #627. Their closure is not acceptance evidence.


All notable product changes are recorded here. The versioned section in this file is the cumulative change history; the matching file under docs/release/ is the curated body used for the GitHub Release.

## [0.2.0] - 2026-12-23

### Added
- Durable, tenant-aware incremental upload-admission foundations with bounded scheduling, reconciliation records, and host-epoch fencing. These paths remain disabled by default pending their deployment acceptance gates.
- Bounded-cardinality upload-admission telemetry, sampled wait quantiles, operational dashboard panels, and diagnostic CLI support.
- Persisted Attempt scratch-usage observations and ownership-aware accounting/recovery primitives.
- Expanded independent-process fairness, worker-death, session-loss, retry, and recovery acceptance coverage.

### Changed
- Strengthened VOD execution and artifact-publication reliability through transactional outbox, lease/fencing, worker recovery, and safer cleanup behavior.
- Expanded PostgreSQL migration and downgrade-safety coverage. The migration head advances from 0035 in v0.1.0 to 0039 in v0.2.0.
- The release workflow now publishes reviewed, version-specific release notes and supports anonymous pull verification by exact OCI digest.

### Fixed
- Corrected upload-admission fairness and recovery edge cases involving saturated tenants, worker termination, stale ownership, and durable completion.
- Hardened cleanup ordering and process/session handling around worker startup, termination, and reaping.
- Improved bounded telemetry queries and metric aggregation to avoid unbounded or misleading operational observations.

### Security
- Added audited host-epoch fencing and stronger owner identity checks for cross-host reconciliation.
- Continued hardening of OIDC tenant authorization, secret-envelope handling, webhook signing/delivery, and subprocess supervision.

### Compatibility and rollout
- No intentional breaking change was made to the existing gRPC VOD request/result contract; the streaming.proto blob is unchanged from v0.1.0.
- Durable dispatch, durable upload admission, scratch reapers, filesystem byte quotas, and production cross-host reclaim remain disabled or require independent operational acceptance.
- The published container target remains linux/amd64. No ARM64 or multi-platform support is claimed.
- See [the 0.2.0 release notes](docs/release/v0.2.0.md) for upgrade instructions and the full known-limitations statement.

## [0.1.0] - 2026-12-18

### Added
- Initial stable source and OCI release of the VOD processing service.
- gRPC job submission/results and revocation, Celery/FFmpeg processing, S3-compatible artifact storage, HLS/DASH outputs, thumbnails, and webhook delivery.
- Release manifest and OCI provenance workflow for the GHCR image.

See the [v0.1.0 GitHub Release](https://github.com/mojtaba-arvin/video-service/releases/tag/v0.1.0) for its original release history.
