# Host-local Attempt scratch reaper

The Attempt scratch reaper is a separate host-local process. It is not a Celery
task: database-only recovery workers do not have authority to delete paths on
another worker's filesystem.

## Default posture

`WORKFLOW_SCRATCH_REAPER_ENABLED` defaults to `false`. The reaper does not
enable cgroup-v2 policy or disk enforcement. Keep both disabled until the
deployed worker's cgroup-v2 delegation and authenticated termination-receipt
acceptance is complete.

The `AttemptScratchReaper` in this runbook handles **Attempt-owned scratch
only**. PR #482 also writes durable `INGESTION` ownership rows before child
creation only when an explicit `WORKFLOW_INGESTION_SCRATCH_ROOT`, known worker/boot
identity, and readable finalizer PID, process start ticks, and PID-namespace
identity are available. If any process-identity value is unavailable, scratch may
still be created without an ownership row; operators must not assume that such
scratch is recoverable by the reaper. Registered rows persist root/child
device+inode and normal cleanup outcomes. Those ingestion rows are not processed
by the Attempt reaper.

PR #487 merged process-aware finalizer recovery, deterministic cancellation
arbitration, and immutable published-object reconciliation; Issue #483 is
closed. PR #488 implements a separate `IngestionScratchReaper` for #485, with
its own disabled-by-default flag, generic host worker identity, process
PID/start-ticks/PID-namespace checks, root/child device+inode checks, bounded
retry/quarantine, dedicated CLI, and runbook. It does not depend on
`ATTEMPT_CGROUP_V2_ENABLED`.

When migrating existing records from cgroup-managed workers, keep
`WORKFLOW_HOST_WORKER_ID` equal to the old `ATTEMPT_CGROUP_V2_WORKER_ID` value
until all persisted identities have been reconciled. A changed value is treated
as a foreign worker and quarantined.

PR #488 is merged, but actual host-local acceptance is still required. Do not
enable the ingestion reaper or infer that an ingestion row is safe to delete
because it is present in the generic ledger or because its lease expired.
Do not manually delete an ingestion scratch path based only on its recorded path.

## Preconditions

Enable the reaper only after all of the following are true on the target worker:

- The deployed cgroup-v2 supervisor and signed termination-receipt boundary has
  passed host acceptance.
- `ATTEMPT_CGROUP_V2_ENABLED=true` and `ATTEMPT_CGROUP_V2_WORKER_ID` is a
  stable, host-specific identity shared by the executor and supervisor. Do not
  use a per-process UUID or a transient Celery task name.
- `WORKFLOW_ATTEMPT_SCRATCH_ROOT` is an explicit, pre-provisioned absolute path
  mounted on this same host. Its ancestors must not contain symlinks; writable
  ancestors must be sticky directories.
- The worker has access to the workflow database and exposes a valid Linux boot
  ID at `/proc/sys/kernel/random/boot_id`.
- `WORKFLOW_SCRATCH_REAPER_ENABLED=true` is set only after those checks pass.

The settings module fails closed if the reaper flag is enabled without cgroup-v2
supervision, a stable worker ID, or an explicit Attempt scratch root.

## Run one bounded pass

Run inside the worker host/container that owns the configured scratch mount:

```bash
python -m video_streaming.execution.scratch_reaper --once
```

The command prints aggregate counts for claimed, cleaned, missing, quarantined,
retry-pending, and claim-lost records. It does not print payloads, lease tokens,
or signed receipt contents.

For a host-local supervised loop:

```bash
python -m video_streaming.execution.scratch_reaper --interval-seconds 60
```

Use a host-local service manager or timer after acceptance. Do not dispatch this
process through Celery or run it on a host that does not own the configured
scratch mount.

## Deletion contract

A row is eligible only when its Attempt is terminal and its lease fields are
released, the scratch row matches the current worker and boot IDs, and the exact
Attempt scope has a persisted `CLEANED` state plus a matching authenticated
termination receipt for the same lease identity. Active Attempts and unresolved
scope ownership are never deleted.

Before removal, the process reopens the configured root and child using
no-follow directory descriptors and verifies the recorded device/inode,
ownership, mode, and filesystem boundary. Recursive cleanup streams directory entries and is bounded to depth 32
and 10,000 total entries per scratch tree; larger or ambiguous trees are
quarantined rather than partially treated as complete. Symlinks, special files, hard links,
foreign owners, changed identities, and unrecorded `ALLOCATING` children are
quarantined. Transient cleanup errors use bounded retry; retry exhaustion is
quarantined for inspection. A missing child is recorded as `MISSING`.

Never manually delete a quarantined path based only on its recorded string path.
Investigate the owner, worker/boot identity, process-scope receipt, and actual
filesystem identity first.

This reaper does not implement filesystem byte quotas, current/high-water
allocated-byte accounting, ingestion-session scratch recovery, or legacy Celery
scratch migration.


## Legacy Celery task scratch

Legacy Celery task scratch uses a separate host-local reaper and an independent
opt-in flag. See the [Legacy Task scratch reaper runbook](../runbooks/legacy-task-scratch-reaper.md)
for its terminal-execution gate, host/boot/PID identity checks, disabled-by-default
configuration, one-shot invocation and rollback procedure.

The LegacyTask reaper does not share the Attempt or Ingestion reaper flags and
must run on the same host, mount and PID namespace as the owning Celery worker.
The task-chain integration is merged and repository-tested. Former Issue [#469](https://github.com/mojtaba-arvin/video-service/issues/469) was closed because the remaining owning-host and mixed-version acceptance requires an external operator; closure is not a PASS. The reaper remains disabled until that host acceptance is independently completed.
