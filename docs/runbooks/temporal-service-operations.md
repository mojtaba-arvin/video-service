# Temporal Service Operations

This runbook describes the self-hosted Temporal service used by the provider
runtime. It is separate from the provider's business-state PostgreSQL database
and does not enable production dispatch.

## Pinned compatibility baseline

| Component | Pin | Purpose |
|---|---:|---|
| Temporal Server | `1.33.0` | Self-hosted Workflow/Activity service |
| Temporal admin-tools | `1.33.0` | Matching PostgreSQL schema tooling |
| PostgreSQL | `16.16-alpine3.25` | Temporal default and visibility persistence |
| Go SDK | `go.temporal.io/sdk v1.48.0` | Compatible with the repository's Go 1.25.4 toolchain |

The Temporal databases are named `temporal` and `temporal_visibility`.
They are not the provider's `workflow-db` and must not be co-located in the
same database or schema. The `postgres12` plugin is Temporal's PostgreSQL
schema plugin name; it does not mean the database server must be PostgreSQL 12.

Temporal's compatibility documentation lists PostgreSQL 16.6 as a tested baseline; the stack pins the newer 16.16 patch in that supported major line. The number of Temporal history shards is a first-start setting. The local
Compose default is 512; CI overrides it to 4 for a disposable database. Do not
change this value on an initialized database as an ordinary configuration
change.

## Local development

The stack binds Temporal gRPC and metrics only to loopback. PostgreSQL has no
published host port.

```sh
export COMPOSE_PROJECT_NAME=video-service-temporal-local
export TEMPORAL_DB_PASSWORD=local-only-change-me
export TEMPORAL_NUM_HISTORY_SHARDS=512
docker compose --project-name "$COMPOSE_PROJECT_NAME" -f compose.temporal.yaml up -d
```

The schema initializer creates the two databases and applies the versioned
Temporal schemas. Verify the service by connecting a Go SDK client to
`127.0.0.1:7233`; a listening TCP port alone is not the application health
check.

Create the local namespace with the Temporal CLI:

```sh
temporal operator namespace create --address 127.0.0.1:7233 \
  --namespace video-provider --retention 7d
```

Configure workers with `TEMPORAL_ADDRESS=127.0.0.1:7233` and
`TEMPORAL_NAMESPACE=video-provider`. Worker identity should be unique and
non-secret, for example `video-service/<hostname>/<instance-id>`.

## Security boundary

- Local Compose has no Temporal frontend authentication. This is acceptable
  only because gRPC and metrics ports bind to `127.0.0.1`, PostgreSQL is not
  published, and the stack is for development only.
- CI uses an ephemeral isolated Compose project and a throwaway database
  password. It publishes no database port and destroys its volume at job end.
- Production must use a private network, mutual TLS for worker-to-frontend
  connections, TLS for PostgreSQL connections, and the deployment's
  authentication/authorization integration for namespace access. Never expose
  port 7233 publicly or commit certificates, keys, passwords or token material.
- Production secrets and TLS files must come from the deployment secret
  manager. Do not copy the local password into any shared environment.
- Temporal history stores workflow state and media references, not media bytes.
  Apply the service's data-retention policy to payloads and visibility records.

## Queue and worker contract

The provider queue topology is defined in
[ADR 0026](../decisions/0026-temporal-go-provider-runtime-and-cgroup-v2.md):

- `video-control-queue`: Workflow Tasks only.
- `video-transcode-high-queue`: probe, thumbnail, callback and cleanup
  Activities.
- `video-transcode-standard-queue`: PlanOutputs, transcode, package and
  publish Activities.

Each queue has a separate Worker fleet and reserved concurrency. The 16-core
reference profile starts at 50 Workflow Task slots, 2 high Activity slots and
10 standard Activity slots. Unknown Activity kinds fail closed. Do not register
the same process-heavy Activity on multiple queues to bypass the resource
budget.

## Health and observability

- Verify readiness through a real SDK connection and a Workflow/Activity
  round trip; do not treat an open TCP port as sufficient.
- Scrape the server Prometheus endpoint on port 8000 only from the private
  monitoring network. The local Compose mapping is loopback-only.
- Monitor Workflow/Activity task backlog age, poller availability, persistence
  latency, service errors, database saturation, history shard health and
  worker restarts. Alert thresholds must be calibrated from measured service
  baselines; this runbook does not invent production SLOs.
- Keep Workflow and Activity queue metrics separate. Do not add Job IDs,
  tenant IDs, media URLs or user-controlled values as metric labels.

## Backup and restore

The scripts operate only on the explicit local/CI Compose project names. They
stop the Temporal server before dumping/restoring both databases, avoiding a
cross-database logical-backup race. Backups are built in a fresh staging
directory and published only after both dumps and the checksum manifest verify.
A non-empty destination is never overwritten; choose a new timestamped path.
The backup records the effective server, schema-tool and PostgreSQL images
from the resolved Compose configuration. By default the server is restarted;
set `TEMPORAL_BACKUP_LEAVE_STOPPED=1` when handing directly to a schema upgrade.

Create a consistent offline backup:

```sh
export COMPOSE_PROJECT_NAME=video-service-temporal-local
export TEMPORAL_STOP_SERVER_FOR_BACKUP=1
export TEMPORAL_BACKUP_DIR="$PWD/.local/temporal-backup-$(date -u +%Y%m%dT%H%M%SZ)"
# Set this only when the backup is immediately followed by a schema upgrade.
sh scripts/temporal/backup.sh
```

Verify the generated `SHA256SUMS`, encrypt the dumps with the deployment KMS, and restrict access before storing the backup in the approved off-host location. Keep both database dumps from the same backup
operation together. By default the script restores the server's prior running
state. For a backup that will be followed immediately by a schema upgrade, set
`TEMPORAL_BACKUP_LEAVE_STOPPED=1` before invoking the script so Temporal
remains stopped for the upgrade handoff.

Restore is destructive and guarded. The repository script permits only the
named local/CI projects and requires an explicit opt-in:

```sh
export TEMPORAL_ENVIRONMENT=local
export TEMPORAL_ALLOW_DESTRUCTIVE_RESTORE=1
sh scripts/temporal/restore.sh
```

The Go runtime integration test starts an isolated Compose project and exercises Workflow/Activity execution, worker restart, schema upgrade, backup, destructive restore and post-restore Workflow-result read-back. From the `provider-runtime` directory, first unset `TEMPORAL_USE_EXTERNAL_STACK` and `TEMPORAL_INTEGRATION_ADDRESS`, then stop any existing local Temporal stack so its loopback ports are free. Run `TEMPORAL_TEST_LOCAL_STACK=1 go test -race ./internal/temporal -run '^TestTemporalServiceRoundTrip Production restore must target
an isolated recovery environment first and follow the deployment's approved
database snapshot/PITR procedure; do not point this local script at production.

## Schema upgrades

1. Review the Temporal Server release notes and PostgreSQL compatibility.
   Upgrade one supported minor version at a time; do not skip schema
   compatibility windows.
2. Take and verify an offline backup of both `temporal` and
   `temporal_visibility`. Set `TEMPORAL_BACKUP_LEAVE_STOPPED=1` for this
   pre-upgrade backup so the service remains stopped until the matching schema
   and server images are ready.
3. Change only the `temporal-schema` image in `compose.temporal.yaml` to the
   target `temporalio/admin-tools:<version>` tag. Keep the server stopped.
4. Run the guarded schema migration:

   ```sh
   export COMPOSE_PROJECT_NAME=video-service-temporal-local
   export TEMPORAL_BACKUP_DIR="$PWD/.local/temporal-backup"
   export TEMPORAL_SCHEMA_UPGRADE_APPROVED=1
   sh scripts/temporal/upgrade-schema.sh
   ```

5. Change the Temporal Server image to the exact same target version, then
   start the service and run the SDK health/round-trip checks.
6. Retain the pre-upgrade backup until post-upgrade history, visibility,
   persistence and worker compatibility checks pass.

Never use schema overwrite/reset flags against a database containing
Workflow history. If an upgrade fails, keep the service stopped and restore
both databases together from the verified pre-upgrade backup.

## Retention and recovery

The CI namespace uses seven-day Workflow retention so the integration test can
verify history after a server restart and database restore. Local development
also defaults to seven days. Production retention is an explicit operational
policy and must be configured per environment; it is not inferred from the
local/CI value. RPO/RTO targets must come from the deployment owner and be
validated by recurring off-host backup/restore rehearsals before production
admission.
 -count=1`. The test uses a separate `video-service-temporal-local-test` project and removes its disposable volume afterward. It reads the completed Workflow results after both restart and restore, rather than relying only on execution metadata. Production restore must target
an isolated recovery environment first and follow the deployment's approved
database snapshot/PITR procedure; do not point this local script at production.

## Schema upgrades

1. Review the Temporal Server release notes and PostgreSQL compatibility.
   Upgrade one supported minor version at a time; do not skip schema
   compatibility windows.
2. Take and verify an offline backup of both `temporal` and
   `temporal_visibility`.
3. Change only the `temporal-schema` image in `compose.temporal.yaml` to the
   target `temporalio/admin-tools:<version>` tag. Keep the server stopped.
4. Run the guarded schema migration:

   ```sh
   export COMPOSE_PROJECT_NAME=video-service-temporal-local
   export TEMPORAL_BACKUP_DIR="$PWD/.local/temporal-backup"
   export TEMPORAL_SCHEMA_UPGRADE_APPROVED=1
   sh scripts/temporal/upgrade-schema.sh
   ```

5. Change the Temporal Server image to the exact same target version, then
   start the service and run the SDK health/round-trip checks.
6. Retain the pre-upgrade backup until post-upgrade history, visibility,
   persistence and worker compatibility checks pass.

Never use schema overwrite/reset flags against a database containing
Workflow history. If an upgrade fails, keep the service stopped and restore
both databases together from the verified pre-upgrade backup.

## Retention and recovery

The CI namespace uses seven-day Workflow retention so the integration test can
verify history after a server restart and database restore. Local development
also defaults to seven days. Production retention is an explicit operational
policy and must be configured per environment; it is not inferred from the
local/CI value. RPO/RTO targets must come from the deployment owner and be
validated by recurring off-host backup/restore rehearsals before production
admission.
