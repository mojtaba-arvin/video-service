# Legacy Celery task scratch reaper

## Scope and current status

The `LegacyTaskScratchReaper` removes only scratch directories registered as
`LEGACY_TASK` owners in PostgreSQL and attached to a terminal
`LegacyTaskExecutionRecord`. It is independent of cgroup-v2 Attempt
supervision and uses the same host-local process, root and child inode checks
as the Ingestion reaper.

The reaper is **disabled by default**.

- PR #526 completed the output-consumer fan-out, worker-owned input handoff,
  prepared-result recovery, and backend-`SUCCESS`-ordered consumer
  finalization. Issue #506 is closed after its repository acceptance matrix.
- PR #536 hardens legacy `BaseStreamingTask` input/output removal to direct
  children of configured roots, validates expected prefixes, and rejects
  symlinked paths.
- PR #538 adds reaper quarantine regression coverage for path-traversal child
  names, symlinked roots, and foreign worker/boot identities. Existing tests
  cover root/child inode replacement, symlink children, PID-namespace mismatch,
  and unreadable process identity.
- PR #543 validates `request_id` as a single safe path component for both
  legacy roots, rejecting traversal, absolute, drive-qualified, and nested
  paths.
- PR #540 verifies the feature-flag-off fallback for legacy input validation,
  download, and funnel stages.
- PR #552 adds a shared output-consumer handoff-mixin regression for the
  default-off legacy fallback.
- PR #554 keeps already-queued input and output messages on the scratch-owned
  path when opaque execution/consumer metadata is present, even after the global
  task-path flag is disabled. New job dispatch remains controlled by the flag.
  Exact-head CI [#50325052474](https://github.com/mojtaba-arvin/video-service/actions/runs/50325052474)
  passed Python 3.9/3.12 and PostgreSQL durable-workflow tests. This is
  repository-level drain compatibility, not a live mixed-version host rehearsal.
- Repository-level source-reference resolution is lease-fenced, bound to an
  immutable SHA-256 digest, private to execution rows, and excluded from
  snapshots/events/task results. PostgreSQL tests cover atomic registration,
  lease fencing, privacy, immutability, and unsafe locator rejection.

The code-level path-safety/quarantine, source-reference contracts, default-off
legacy fallback, and queued-message drain behavior are implemented and tested.
The former Issue [#469](https://github.com/mojtaba-arvin/video-service/issues/469) was closed during backlog reconciliation because its remaining gates require an actual owning-host operator and mixed-version deployment rehearsal, not further repository code. Those external gates remain unverified: actual owning-host reaper acceptance; a live
mixed-version in-flight drain/rollback rehearsal; and final retirement of
`TMP_DOWNLOADED_DIR`/`TMP_PROCESSED_DIR` plus their Compose mounts after every
live call site has migrated. Keep both
`WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` and
`WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED` false until the relevant staged
acceptance gates pass. Root retirement is the final step, not a prerequisite
for enabling the staged task path or reaper.

## Safety model

A cleanup claim is eligible only when:

- The execution record is terminal and has no active execution lease.
- The scratch row belongs to that exact `LegacyTaskExecutionRecord`.
- The configured root path and recorded root device/inode match.
- The worker ID, Linux boot ID, and PID namespace match this host.
- The exact owner PID/start-ticks identity is available.
- The scratch row is due for retry and has no live cleanup claim.

The reaper then checks the exact process identity. A live process releases the
claim and defers cleanup without spending a retry. A missing process or a PID
reused with a different start-ticks value is terminal. Unknown process identity,
foreign host/boot/PID namespace, root replacement, child replacement, symlink
children, or an unrecorded child inode are quarantined. Deletion uses the
descriptor-relative no-follow scratch-path helper; it never recursively follows
a symlink.

An `ALLOCATING` row without a child is marked missing if no child exists.
If a child exists but its inode was never committed, it is quarantined rather
than deleted. Transient filesystem errors use bounded retries; exhausted
retries are quarantined.

## Prepared task-result retention

The output-consumer path stores a bounded JSON result and exact
parent/consumer/child bindings in the separate
`workflow_legacy_task_consumer_results` table before returning from the task
body. The child execution first transitions to terminal `COMPLETE` through the
`PROCESSING_COMPLETE` outcome while the parent consumer remains pending; Celery
then persists backend `SUCCESS`. The success-return hook verifies that backend
state, finalizes the exact consumer binding, and deletes the prepared record.
The record bridges both the worker-loss window before the child transition and
the gap between child completion and backend success; it does not replace the
Celery result backend.

If a worker dies before the child transition, late acknowledgement and
reject-on-worker-loss redeliver the task. The new worker reclaims the same
child only through the lease/process-identity claim path. If it dies after
child completion but before consumer finalization, the prepared result lets
redelivery finalize the terminal child without rerunning media processing.
The host-local reaper deletes expired records after the seven-day replay TTL
only when every bound consumer is terminal. If any consumer remains pending,
it preserves the proof and extends retention by 24 hours; this prevents expiry
cleanup from destroying the only safe replay result. Its structured output
includes `result_records_expired`, the number of prepared-result rows removed
in that bounded pass. Do not manually delete unexpired records: they may be the
only durable result available to a redelivered task.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `WORKFLOW_LEGACY_TASK_SCRATCH_ROOT` | unset | Absolute, pre-provisioned host-local scratch root |
| `WORKFLOW_HOST_WORKER_ID` | empty | Stable host identity shared with the Celery worker |
| `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` | `false` | Task-path opt-in. Enable only for a staged/canary migration after code-level tests and owning-host identity acceptance pass; keep legacy roots available for rollback. |
| `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED` | `false` | Cleanup opt-in. Enable only after the task-path migration is deployed on the accepted worker host and process/boot/PID-namespace checks pass. |
| `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_INTERVAL_SECONDS` | `60` | Continuous-run interval |
| `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_BATCH_SIZE` | `25` | Maximum claims per pass |
| `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_CLAIM_TTL_SECONDS` | `600` | Fenced cleanup claim lifetime |
| `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_MAX_ATTEMPTS` | `3` | Bounded filesystem retry attempts |
| `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_RETRY_DELAY_SECONDS` | `30` | Delay between transient failures |

The scratch root must be provisioned in advance on the owning worker host, be
absolute and canonical, and be owned by the worker service account with
private permissions. It must not be a shared network path or writable by
untrusted users. The reaper and Celery worker must see the same root mount and
host PID namespace. A separate container with a different PID namespace is
not an acceptable substitute.

## Staged manual verification

Do not treat root retirement as a prerequisite for the following staged
acceptance. Keep the legacy roots and Compose mounts in place throughout
migration and rollback verification.

1. Verify the root mount, owner, mode, worker ID, boot ID and PID namespace on
   the actual Celery worker host. Confirm that the reaper and worker see the
   same canonical root and host PID namespace.
2. With both flags false, verify the code-level suites and migrations represented
   by PRs #536, #538, #540, and #543. Confirm that path traversal, symlink, root/child
   replacement, foreign worker/boot, PID reuse, live-process, and retry-exhaustion
   cases fail closed or quarantine without deleting outside data.
3. Enable `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` only in a staging/canary
   environment after the code-level and host-identity prerequisites pass.
   Validate every live input and output consumer, opaque source-reference
   resolution, prepared-result recovery, and worker-loss behavior. Keep the
   legacy roots and Compose mounts available.
4. Exercise rollback before broad rollout: disable
   `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED`, confirm the legacy input path still
   works, and verify that output consumers and in-flight tasks reconcile without
   deleting ownership evidence or shared roots. PR #540 covers input-stage
   fallback, PR #552 covers the output-consumer shared-mixin fallback, and PR #554
   covers queued durable-message continuity after flag rollback. Owning-host
   end-to-end mixed-version rollback evidence is still required.
5. After all live call sites have migrated and old in-flight tasks are drained,
   enable `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED` on the accepted host
   and run one bounded pass:

   ```sh
   WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED=true \
   python -m video_streaming.execution.legacy_task_scratch_reaper --once
   ```

6. Review the structured counters and PostgreSQL state. Quarantined rows
   require investigation; do not clear them manually or broaden deletion.
7. For continuous operation, run the same module without `--once` under the
   host's service supervisor. Keep it on the same host, mount and PID namespace
   as the worker.
8. Retire `TMP_DOWNLOADED_DIR`/`TMP_PROCESSED_DIR` and their Compose mounts
   only after every live call site is migrated, the rollback window has passed,
   all old in-flight tasks are reconciled, and the reaper has demonstrated safe
   operation on the accepted host. This is the final retirement gate.

## Rollback

Disable `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED` and stop the reaper
process. Then disable `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` to return tasks to
the legacy path. Preserve the legacy roots, Compose mounts, and ownership rows;
do not delete data or ownership evidence as a rollback shortcut. The roots must
remain available until end-to-end rollback and in-flight task reconciliation
are accepted.

The reaper does not enable task-path migration or disk quota enforcement.
