# Scratch ownership and orphan recovery design

Status: implementation/evidence contract for former Issue [#72](https://github.com/mojtaba-arvin/video-service/issues/72), which is closed as completed in GitHub. Attempt reaping is implemented behind an opt-in; ingestion scratch registration and normal cleanup are implemented only when a non-empty explicit scratch root and known worker/boot identity are configured. Otherwise no `INGESTION` ownership row is registered. The separate Ingestion recovery/reaper implementation is merged but remains disabled pending owning-host acceptance; hard disk enforcement is not enabled. Issue closure is not evidence that filesystem-boundary quota enforcement or current/high-water byte accounting has been implemented or accepted.

## Ownership record

Persist one row per scratch directory and purpose in a dedicated
`workflow_scratch_ownership` table. The owner is exactly one of:

- `ATTEMPT`: a composite foreign key to the durable Attempt and its Stage.
- `INGESTION`: a foreign key to the independent ingestion session.

The row records the opaque owner ID, bounded purpose, canonical configured-root identity,
relative child name, host-stable worker ID, host boot ID, a one-way finalization lease
identity hash, filesystem device/inode once known, state, timestamps, bounded retry
metadata, and a safe error code. The ingestion follow-up must also persist process ID
and process start ticks (or equivalent supervisor-backed process-scope evidence) before
reaping is enabled. It does not store payload contents, signed URLs, raw lease tokens,
or arbitrary caller paths. The database enforces uniqueness for owner/purpose/child;
the ingestion service serializes same-lease registration on the owner row and reuses
only the exact still-owned record. A retry must never overwrite a different inode.

States are `ALLOCATING`, `ACTIVE`, `CLEANUP_PENDING`, `CLEANED`, `MISSING`, and
`QUARANTINED`. Missing device/inode values are valid only while `ALLOCATING`; a row
cannot become `ACTIVE` until both are durably recorded.

## Registration and creation ordering

1. Validate the pre-provisioned root, every ancestor, owner/mode, and current device.
2. In a short database transaction, verify the owner is still eligible and insert or
   idempotently retrieve an `ALLOCATING` row containing the root identity and a
   cryptographically random child name. Commit before creating the directory.
3. Create the child with mode 0700 using directory-relative, no-follow operations.
   Do not write payload bytes yet.
4. Open the new directory without following links; verify canonical containment,
   worker ownership, mode, device and inode.
5. In a second fenced transaction, persist device/inode and transition
   `ALLOCATING -> ACTIVE`. Only after this commit may the caller write payload data.
6. For ordinary Attempt cleanup, prove the Attempt process tree/cgroup boundary
   is terminal and the scope is empty before removing its verified child; a handler
   return alone is not proof that descendants have stopped writing. For ordinary
   Ingestion completion, the finalizer removes its verified child before releasing
   or completing the finalization lease, then marks the row `CLEANED`. For orphan
   recovery, the host-local reaper must prove the owner-specific process-terminal
   boundary: the Attempt cgroup/termination receipt for Attempt scratch, or verified
   Ingestion PID/start-ticks/PID-namespace identity (or supervisor-backed evidence)
   for Ingestion scratch. If removal or identity verification is uncertain, retain
   the directory and mark it `CLEANUP_PENDING` or `QUARANTINED`.

Crash handling is deliberately asymmetric. An `ALLOCATING` row whose child is absent
can become `MISSING`. If the child exists but device/inode finalization never committed,
the reaper cannot prove ownership and must quarantine it; it must not guess based on
the random name and delete it.

## Worker and boot identity

Persist a stable per-host worker identity and Linux boot ID separately from the
ephemeral process/Celery task ID. Ingestion ownership must additionally persist a
process ID plus process start ticks (or equivalent supervisor-backed evidence), so
the reaper can distinguish a live finalizer from an exited process and detect PID
reuse. A lease identity hash fences writes but is not proof that a process has exited.
A container/process restart on the same host retains worker identity but changes
process identity; a host reboot changes the boot ID. A reaper may inspect only roots
on its own configured scratch mount and matching worker identity. A different worker,
unknown boot identity, or unverifiable process is a quarantine condition, not
permission to delete. The configured worker identity must be explicit and stable
for the host; a random per-process lease owner is not a host identity.

## Owner terminality and fencing

- **Attempt owner:** cleanup eligibility requires a terminal/expired Attempt lease and
  the existing process-supervision boundary to prove the Attempt process group/cgroup
  is empty. A missing termination receipt, unresolved scope ownership, or active lease
  prevents deletion. Attempt state alone is insufficient.
- **Ingestion owner:** keep session ownership distinct from Attempt identity. A
  fenced finalization lease (worker ID, boot ID, expiry/heartbeat and token hash) is
  acquired before assembly. On normal completion, the owning finalizer removes its own
  verified scratch child before releasing the lease. For orphan reaping, cleanup is
  eligible only for terminal `COMPLETE`, `CANCELLED`, or `FAILED` sessions after
  the lease is released/expired and persisted process identity proves the prior
  finalizer has exited. The lease hash alone is not liveness evidence. An `OPEN`
  session is never reaped merely because its scratch directory is old; an expired
  `FINALIZING` lease is not sufficient for deletion or takeover without
  process-terminal evidence.
- Every register/finalize/cleanup transition locks the owner row and checks its
  current lease or finalization token. Stale workers cannot reactivate or clean a
  newer owner's path.

## Safe reaping and quarantine

The database-only Celery recovery task must not delete host-local paths. A bounded
host-local supervisor/reaper claims eligible records with row locks/leases, then
revalidates on the actual host:

- worker ID and boot ID match the local host;
- the configured root is the expected canonical directory and is on the expected
  filesystem device;
- the child name is a single bounded path component beneath that root;
- no path component is a symlink; the final directory is still mode 0700 and owned
  by the worker;
- the opened directory descriptor's device/inode match the persisted values; and
- the Attempt/session terminality and process/finalizer conditions still hold; for
  ingestion, the recorded PID/start ticks (or equivalent) prove the exact finalizer
  process is no longer alive.

Only then may the reaper remove the directory through descriptor-relative traversal.
A device/inode mismatch, symlink, path escape, unknown worker/boot identity, active
lease, unverified process tree, or failed no-follow open transitions to
`QUARANTINED` with a bounded error code. It never falls back to recursive deletion
by a reconstructed string path.

Reaping is idempotent: a completed deletion is recorded as `CLEANED`; a missing
directory becomes `MISSING`; concurrent reapers use a database claim/lease and
recheck the row state and identity before removal. Retries are bounded and delayed;
exhaustion remains quarantined for operator inspection.

## Validation plan

Tests must cover registration-before-create, crash before create, crash after create
before identity finalization, duplicate registration, stale lease/token, active Attempt,
terminal Attempt with missing termination evidence, verified empty process scope,
OPEN/FINALIZING/terminal ingestion states, live and exited finalizer processes, PID
reuse with different start ticks, unreadable process state, worker restart, host reboot,
wrong worker, device/inode mismatch, symlink and traversal attacks, concurrent reapers,
deletion retry, and audit-state idempotency. PostgreSQL concurrency tests must exercise the
actual row locks and claim lease. Filesystem tests must use real no-follow descriptors;
mocks alone do not prove deletion safety.

The design does not select or emulate a filesystem quota backend. Hard byte limits,
current/high-water accounting, privileged filesystem acceptance, and production
rollout remain separate gates. Keep `ATTEMPT_CGROUP_V2_ENABLED=false` and disk
enforcement disabled until deployed-host evidence is accepted.

## Current implementation boundary

The Attempt host-local reaper is implemented behind an explicit opt-in:

- Migration `0027_host_local_scratch_reaper` generalizes the ledger to
  `workflow_scratch_ownership`, preserving legacy Attempt rows and allowing
  independent `ATTEMPT` and `INGESTION` owners.
- Attempt scratch creation and normal cleanup use no-follow directory descriptors.
  Recursive removal rejects symlinks, special files, hard links, foreign owners,
  device-boundary changes, and trees exceeding the depth/entry bounds.
- `AttemptScratchReaper` claims only terminal Attempts whose lease is released and
  whose exact worker/boot/lease identity has a persisted cleaned process-scope record
  plus a matching authenticated termination receipt. It uses bounded claims/retries.
- PR #473 and migrations 0028/0029 add the ingestion finalization lease and persist
  worker/boot identity while the lease is active.
- PR #482 now creates `INGESTION` ownership rows before child creation only when a
  non-empty explicit `WORKFLOW_INGESTION_SCRATCH_ROOT` and known worker/boot
  identity are configured. If any prerequisite is absent, no ownership row is
  registered. It records root and child device/inode, fences activation on the
  finalization lease and root identity, and records owner-fenced normal cleanup
  outcomes. The finalizer rejects symlinked roots.
- PR #487 merged into the then-active `develop` branch at
  `c608fa49c404e0b1173b5ebbaa9054cc5877a13f`; that implementation was later
  carried to current protected `main` during the default-branch migration. It persists finalizer PID,
  process start ticks, and PID-namespace identity separately from worker/boot
  identity; expired-lease takeover now requires proof that the previous process
  is terminal. Cancellation arbitration is fenced, and an already-published
  immutable source object is read back and reconciled before Artifact completion.
  Issue #483 is closed.
- PR #488 merged at `e1a70323a5029856d3d4ca5294ea2cabcae25367`, completing the separate `IngestionScratchReaper` for Issue #485.
  It claims only terminal `COMPLETE`, `CANCELLED`, or `FAILED` sessions after
  the finalization lease is released/expired; verifies worker, boot, process,
  PID-namespace, root, and child identity; defers matching live owners without
  consuming a retry; and quarantines unknown or foreign identity. It uses
  descriptor-relative no-follow deletion, bounded retries, a dedicated CLI, and
  an operator runbook. The generic `WORKFLOW_HOST_WORKER_ID` removes the hidden
  cgroup-v2 coupling. During migration from existing cgroup-managed rows, its
  value must initially equal the previous `ATTEMPT_CGROUP_V2_WORKER_ID` so
  persisted finalization/scratch identities remain stable; changing it
  intentionally makes old rows foreign and quarantined.
- PR #488 is merged. Its distinct
  `WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED` flag defaults to `false`; no
  deployment or compose profile enables it. The existing
  `AttemptScratchReaper` continues to process **Attempt-owned rows only**.

The Attempt reaper remains disabled by default. Ingestion scratch registration does
not enable any reaper, cgroup policy, or disk enforcement. Hard filesystem quotas,
current/high-water accounting, legacy Celery scratch migration, and deployed-host
acceptance remain separate gates. The generic ledger does not imply those features
are complete.
