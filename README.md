# Video Service

> **Architecture authority:** [Engineering Decision Document v2](docs/architecture/video-intelligence-infrastructure-v2.md) closes the boundary between this repository and the separate greenfield Video Intelligence Analysis Engine. This repository is the external Transcode Provider and **must implement Issue #613**; separation does not mean “no changes here.” The Engine's technical design remains in [Video Intelligence Infrastructure](docs/architecture/video-intelligence-infrastructure.md). See the [authority and contradiction audit](docs/architecture/architecture-authority-and-contradiction-audit.md).

A self-hostable asynchronous video-on-demand (VOD) processing service. It accepts video work through gRPC, schedules processing with Celery, executes media operations with FFmpeg/FFprobe, and stores source and published artifacts in S3-compatible object storage.

The existing provider roadmap tracks provider-specific work such as durable VOD execution, cost visibility, edge preprocessing evaluation, MCP access, QoE/observability, and isolated FFmpeg execution. It does not define or replace the separate Analysis Engine architecture or its P0–P5 sequence. **Roadmap targets are not claims that those capabilities are production-ready.**

## Start locally

The supported local development environment is Docker Compose. It provisions the application and its dependencies in one project; no separate infrastructure repositories are required.

Requirements: Docker Engine/Desktop with the Docker Compose v2 plugin, Git, and OpenSSL.

```sh
git clone https://github.com/mojtaba-arvin/video-service.git
cd video-service
git switch main
sh scripts/local-dev/prepare.sh
LOCAL_GID="$(id -g)" docker compose up --build -d
docker compose ps
docker compose logs -f video-streaming
```

The TLS-protected gRPC endpoint is `localhost:8081`. The local stack includes PostgreSQL, Redis, RabbitMQ, S3Mock, and a local HTTPS Keycloak Organizations realm for development OIDC. The preparation script creates a local-only environment file and self-signed development certificates without overwriting existing configuration; the one-shot identity bootstrap updates only the generated local tenant-storage mapping.

See the complete [Local development guide](docs/local-development.md) for credentials, ports, token acquisition, data persistence, troubleshooting, and reset commands.

## What is implemented

The current repository includes:

- gRPC video operations protected by configured OIDC bearer-token validation.
- Celery-based asynchronous execution and FFmpeg/FFprobe media processing.
- HLS and MPEG-DASH packaging, including fMP4/CMAF paths, with package validation and guarded publication.
- PostgreSQL-backed Job, Workflow, Stage, Attempt, Artifact, Event, and transactional outbox foundations.
- Attempt leases/recovery, cancellation handling, artifact handoff, and incremental-ingestion foundations.
- A typed MCP adapter and workflow/cost/QoE data contracts.
- Python regression lanes, synthetic VOD fixtures, real FFmpeg integration tests, container smoke tests, and Linux cgroup-v2 CI acceptance.

Implementation does not imply production activation. In particular, durable dispatch remains disabled until its staging, identity/secret, monitoring, and broker/worker acceptance gates are satisfied. Deployed cgroup-v2 acceptance and hard filesystem-boundary scratch quotas are also incomplete.

## Product status

> **Pre-migration state:** This section reflects the Celery-era v0.2.1 baseline. The provider's post-v0.2.1 target and phased migration plan are defined in [Provider Runtime Migration Plan](docs/architecture/provider-runtime-migration.md); P1 contracts are tracked by [Issue #687](https://github.com/mojtaba-arvin/video-service/issues/687), and implementation phases by Issues #688–#693. The plan does not authorize deployment, production flag changes, or Celery removal; the current runtime remains unchanged until its independent acceptance gates pass.

The canonical [roadmap](docs/roadmap/README.md) tracks the six outcome areas and their remaining evidence. The [verified current-state architecture](docs/architecture/current-state.md) distinguishes merged implementation from disabled rollout paths and external acceptance. The [execution plan](docs/product/EXECUTION_PLAN.md) owns delivery sequencing and release gates.

Current high-level boundaries:

- **Implemented foundations:** VOD processing, validated HLS/DASH publication, durable workflow persistence and recovery primitives, cancellation, incremental ingestion, and typed MCP operations.
- **Not production-enabled:** durable dispatch activation, deployed workload identity/KMS cutover, production alert thresholds, deployed cgroup delegation, and disk-quota enforcement.
- **Not yet externally qualified:** representative codec/GPU economics, real edge hardware/network economics, player/CDN QoE integration, and receiver-side webhook replay suppression. Their former tracking Issues were closed where the remaining work requires external owners, customers, hardware, or another receiver system; closure is not acceptance evidence.

Do not infer production readiness from a green unit test, a container build, or a skipped CI job. Each evidence source proves only the checks it actually executed.

## Documentation

- [Documentation index](docs/README.md)
- [Local development with Docker Compose](docs/local-development.md)
- [Engineering Decision Document v2 — mandatory provider boundary and #613](docs/architecture/video-intelligence-infrastructure-v2.md)
- [Video Intelligence Analysis Engine technical architecture](docs/architecture/video-intelligence-infrastructure.md)
- [Architecture authority and contradiction audit](docs/architecture/architecture-authority-and-contradiction-audit.md)
- [Transcode Provider vision](docs/architecture/vision.md)
- [Verified current-state architecture](docs/architecture/current-state.md)
- [Outcome roadmap](docs/roadmap/README.md)
- [Product execution plan](docs/product/EXECUTION_PLAN.md)
- [Product release contract](docs/release/product-release-contract.md)
- [Contributing](CONTRIBUTING.md)

## License

MIT. See [LICENSE](LICENSE).


## Temporal service operations

The self-hosted Temporal/PostgreSQL stack, worker restart checks, schema-upgrade
rehearsal, and guarded backup/restore procedure are documented in
[Temporal Service Operations](docs/runbooks/temporal-service-operations.md).
The local stack is defined in `compose.temporal.yaml`; it does not enable
production dispatch.
