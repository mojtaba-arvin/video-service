# Changelog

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
