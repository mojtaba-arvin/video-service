# Legacy Celery task scratch reaper

## Scope and current status

The `LegacyTaskScratchReaper` removes only scratch directories registered as
`LEGACY_TASK` owners in PostgreSQL and attached to a terminal
`LegacyTaskExecutionRecord`. It is independent of cgroup-v2 Attempt
supervision and uses the same host-local process, root and child inode checks
as the Ingestion reaper.

The reaper is **disabled by default**. PR #526 has merged the complete
output-consumer fan-out, worker-owned input handoff, prepared-result recovery,
and backend-`SUCCESS`-ordered consumer finalization. Its exact-head CI and the
post-merge full validation passed; Issue #506 is closed after its repository
acceptance matrix. This completes the output-consumer integration slice, not
Issue #469 as a whole. Owning-host reaper acceptance, path-safety/quarantine,
secure source-reference resolution, and compatibility/migration rollback
remain open. After those non-retirement prerequisites pass and no live call
site depends on the legacy roots, retire `TMP_DOWNLOADED_DIR`/`TMP_PROCESSED_DIR`
and their Compose mounts as the final retirement gate. This ordering avoids
making root retirement depend on its own completion. Keep both
`WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` and
`WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED` disabled until every #469 parent
gate, including root retirement, is complete. Do not enable either path or
cleanup before then.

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
`PROCESSING_COMPLETE` outcome while the parent consumer remains pending; Celery then persists backend `SUCCESS`.
The success-return hook verifies that backend state, finalizes the exact
consumer binding, and deletes the prepared record. The record bridges both the
worker-loss window before the child transition and the gap between child
completion and backend success; it does not replace the Celery result backend.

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
in that bounded pass. Do not manually delete
unexpired records: they may be the only durable result available to a
redelivered task.


## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `WORKFLOW_LEGACY_TASK_SCRATCH_ROOT` | unset | Absolute, pre-provisioned host-local scratch root |
| `WORKFLOW_HOST_WORKER_ID` | empty | Stable host identity shared with the Celery worker |
| `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` | `false` | Task-path opt-in; keep disabled until every #469 parent gate passes, including owning-host, path-safety/quarantine, secure source-reference, compatibility/rollback and final root-retirement acceptance |
| `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED` | `false` | Cleanup opt-in; keep disabled until every #469 parent gate passes, including owning-host, path-safety/quarantine, secure source-reference, compatibility/rollback and final root-retirement acceptance |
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

## Manual verification

Only after every Issue #469 parent gate is closed with evidence. Legacy-root and Compose-mount retirement is the final gate and must follow completion of runtime integration, owning-host acceptance, path-safety/quarantine, secure source-reference resolution, and compatibility/migration rollback:

1. Verify the root mount, owner, mode, worker ID, boot ID and PID namespace on
   the actual Celery worker host.
2. Keep the reaper flag false while running repository, migration, filesystem
   boundary, PID reuse, live-process, symlink, root replacement, child
   replacement and retry-exhaustion tests.
3. Enable the reaper flag only after all parent gates pass on the accepted host, and run one bounded pass:

   ```sh
   WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED=true \
   python -m video_streaming.execution.legacy_task_scratch_reaper --once
   ```

4. Review the structured counters and PostgreSQL state. Quarantined rows
   require investigation; do not clear them manually or broaden deletion.
5. For continuous operation, run the same module without `--once` under the
   host's service supervisor. Keep it on the same host, mount and PID namespace
   as the worker.

## Rollback

Disable `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED` and stop the reaper
process. Do not delete the root or ownership rows as a rollback shortcut.
The reaper does not enable task path migration or disk quota enforcement.
Legacy paths and Compose mounts remain until the separate #469 compatibility
and rollback acceptance is complete.
