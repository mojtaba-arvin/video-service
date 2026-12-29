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
  `WORKFLOW_TEMPORAL_CONTROL_TASK_QUEUE` and
  `WORKFLOW_TEMPORAL_TRANSCODE_TASK_QUEUE` values and rejects a shared queue.

The control queue is reserved for Workflow Tasks and the transcode queue for
media Activities. Probe, thumbnail, callback and cleanup Activities use the
`transcode-high` fairness class; PlanOutputs, transcode, package and publish use
`transcode-standard`. Both classes share the same Temporal priority key with
weights 2.0 and 1.0 respectively, so standard work retains a positive share
while high-class work receives preferential dispatch. Fairness is best-effort
and partition-local, not a hard SLA. The queue names are explicit deployment
configuration, not implicit defaults.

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
