# Scratch ownership and orphan recovery design

Status: implementation contract for Issue #72; no cleanup or disk-enforcement flag is enabled.

## Ownership record

Persist one row per scratch directory and purpose in a dedicated
`workflow_scratch_ownership` table. The owner is exactly one of:

- `ATTEMPT`: a composite foreign key to the durable Attempt and its Stage.
- `INGESTION`: a foreign key to the independent ingestion session.

The row records the opaque owner ID, bounded purpose, canonical configured-root identity,
relative child name, host-stable worker ID, host boot ID, filesystem device/inode once
known, state, timestamps, bounded retry metadata, and a safe error code. It does not
store payload contents, signed URLs, lease tokens, or arbitrary caller paths. A unique
(owner kind, owner ID, purpose) constraint makes registration idempotent; a retry may
reuse only the same still-owned record and must never overwrite a different inode.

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
6. On ordinary completion, wait for the existing process-tree/cgroup termination
   boundary, remove only the verified child, then mark the row `CLEANED`. If removal
   or identity verification is uncertain, retain the directory and mark it
   `CLEANUP_PENDING` or `QUARANTINED`.

Crash handling is deliberately asymmetric. An `ALLOCATING` row whose child is absent
can become `MISSING`. If the child exists but device/inode finalization never committed,
the reaper cannot prove ownership and must quarantine it; it must not guess based on
the random name and delete it.

## Worker and boot identity

Persist a stable per-host worker identity and the Linux boot ID separately from the
ephemeral process/Celery task ID. A container/process restart on the same host retains
the worker identity but changes process identity; a host reboot changes the boot ID.
A reaper may inspect only roots on its own configured scratch mount and matching
worker identity. A different worker or unknown boot identity is a quarantine condition,
not permission to delete. The configured worker identity must be explicit and stable
for the host; a random per-process lease owner is not a host identity.

## Owner terminality and fencing

- **Attempt owner:** cleanup eligibility requires a terminal/expired Attempt lease and
  the existing process-supervision boundary to prove the Attempt process group/cgroup
  is empty. A missing termination receipt, unresolved scope ownership, or active lease
  prevents deletion. Attempt state alone is insufficient.
- **Ingestion owner:** keep session ownership distinct from Attempt identity. Add a
  fenced finalization lease (worker ID, boot ID, expiry/heartbeat) before assembly
  begins. Cleanup is eligible for terminal `COMPLETE`, `CANCELLED`, or `FAILED`
  sessions only after the finalization lease is released/expired and no active
  finalizer owns the directory. An `OPEN` session is never reaped merely because its
  scratch directory is old.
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
- the Attempt/session terminality and process/finalizer conditions still hold.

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
OPEN/FINALIZING/terminal ingestion states, worker restart, host reboot, wrong worker,
device/inode mismatch, symlink and traversal attacks, concurrent reapers, deletion
retry, and audit-state idempotency. PostgreSQL concurrency tests must exercise the
actual row locks and claim lease. Filesystem tests must use real no-follow descriptors;
mocks alone do not prove deletion safety.

The design does not select or emulate a filesystem quota backend. Hard byte limits,
current/high-water accounting, privileged filesystem acceptance, and production
rollout remain separate gates. Keep `ATTEMPT_CGROUP_V2_ENABLED=false` and disk
enforcement disabled until deployed-host evidence is accepted.

## Current implementation boundary

The first host-local Attempt reaper slice is implemented behind an explicit opt-in:

- Migration `0027_host_local_scratch_reaper` generalizes the Attempt ledger to
  `workflow_scratch_ownership`, preserving existing Attempt rows and reserving the
  `INGESTION` owner shape for the session-owned follow-up.
- Attempt scratch creation and normal cleanup use no-follow directory descriptors.
  Recursive removal rejects symlinks, special files, hard links, foreign owners,
  device-boundary changes, and trees exceeding the depth/entry bounds.
- `AttemptScratchReaper` claims rows with `FOR UPDATE SKIP LOCKED`, a hashed
  expiring claim token, and bounded retry. It cleans only terminal Attempts whose
  lease is released and whose exact worker/boot/lease identity has a persisted,
  cleaned process-scope record plus matching authenticated termination receipt.
- `ALLOCATING` rows are never guessed at: an absent child becomes `MISSING`; an
  existing child without a committed inode identity is `QUARANTINED`.
- Run it on the worker host, not in Celery:
  `python -m video_streaming.execution.scratch_reaper --once`. The looping mode
  uses `--interval-seconds`.

The reaper remains disabled by default. Enabling it requires the already-accepted
cgroup-v2 supervisor boundary, a stable `ATTEMPT_CGROUP_V2_WORKER_ID`, and an
explicit pre-provisioned `WORKFLOW_ATTEMPT_SCRATCH_ROOT`. This feature flag does
not enable cgroup policy or disk enforcement.

The ingestion owner is not yet reaped by this first slice. Persisted ingestion
finalization leases, session-owned scratch registration/recovery, hard filesystem
quotas, current/high-water accounting, legacy Celery scratch migration, and
deployed-host acceptance remain open. The generic ledger does not imply those
features are complete.
