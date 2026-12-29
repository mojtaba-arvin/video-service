# Go provider runtime

This module is the Go-owned consumer boundary for the Temporal provider runtime.
It validates the persisted ExecutionPlan and PlanOutputs v2 snapshots before a
workflow can be admitted to the Go worker. It never reconstructs output
destinations from request metadata.

## Current implementation boundary

- `internal/contract` validates the shared PlanOutputs v2 JSON Schema,
  cross-output invariants, output-to-upload-node identity, and canonical SHA-256.
- `internal/store` loads the accepted immutable snapshots from
  PostgreSQL and rejects non-Temporal backends, disabled dispatch, identity
  drift, and either plan digest mismatch.
- `internal/temporal` defines the versioned, identifier-only workflow
  envelope and deterministic Temporal Workflow/Activity IDs.
- `internal/config` keeps the Temporal dispatch gate disabled unless
  `WORKFLOW_TEMPORAL_DISPATCH_ENABLED=true` and every connection setting is
  present. It requires separate
  `WORKFLOW_TEMPORAL_CONTROL_TASK_QUEUE`,
  `WORKFLOW_TEMPORAL_HIGH_ACTIVITY_TASK_QUEUE` and
  `WORKFLOW_TEMPORAL_STANDARD_ACTIVITY_TASK_QUEUE` values and rejects missing or
  duplicate queue names.

The control queue is reserved for Workflow Tasks. Probe, thumbnail, callback
and cleanup Activities run on `video-transcode-high-queue`; PlanOutputs,
transcode, package and publish run on `video-transcode-standard-queue`. The two
Activity queues use independent Worker fleets and reserved concurrency. This
prevents saturation in one Activity class from consuming the other class's
capacity. The queue names are explicit deployment configuration, not implicit
defaults.

The initial 16-core reference profile is 50 concurrent Workflow Tasks on the
control queue and 12 concurrent transcode Activities on the media queue. The
transcode profile budgets 0.8 CPU core per Activity and reserves four cores for
the OS, Temporal and I/O. Both concurrency values are configurable through
`WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY` and
`WORKFLOW_TEMPORAL_TRANSCODE_ACTIVITY_CONCURRENCY`; these are host-sizing
starting points, not universal capacity claims.

The dispatch gate remains default-off. The Go worker, state-transition
activities, and cgroup-v2 process runner are separate implementation steps.
Do not enable the Temporal gate until the worker, attempt fencing, cgroup-v2
runner, recovery tests, and required acceptance gates are complete.

## Verification

From this directory:

```sh
go test -race ./...
go vet ./...
```

The Go tests consume the same PlanOutputs v2 fixtures as the Python producer and
pin the cross-language canonical digests. The packaged schema and fixture
copies are checked against the repository's canonical copies.
