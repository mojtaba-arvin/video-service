# Attempt termination receipts

## Purpose

A cgroup being empty is not, by itself, durable evidence that a specific worker
lease and Attempt scope were terminated. Before the first media subprocess is
admitted, the worker persists an `AttemptScopeOwnershipRecord` containing the
Attempt/Job/Workflow/Stage identity, stable worker identity, lease-token digest,
scope ID, device/inode, boot ID and lifecycle state. This record is independent
of mutable Attempt lease fields and capacity reservations, so recovery cannot
erase the supervisor's only lookup key. The raw lease token is never serialized.

A supervisor receipt binds the kernel scope observation to that durable owner
and the exact Attempt, Job, Stage, worker, and SHA-256 digest of the lease token.

## Receipt trust boundary

The supervisor signs a canonical JSON payload with Ed25519. The payload
contains:

- schema version and exact Attempt/Job/Workflow/Stage identifiers
- worker identity and lease-token SHA-256 digest
- deterministic cgroup scope name, device and inode
- Linux boot ID and monotonic observation timestamp
- UTC observation time, termination outcome, and bounded process exit codes

The repository accepts only a valid signature from the configured public-key
ring and verifies the payload against the durable scope owner, reservation, and
any still-present Attempt lease identity. Receipt replay remains idempotent;
conflicting receipts are rejected. Receipt rows and their database trigger are
append-only.

## Worker configuration

For a cgroup-enabled worker, configure:

- `ATTEMPT_TERMINATION_RECEIPT_KEY_ID`: active signing key identifier
- `ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64`: base64-encoded 32-byte
  Ed25519 private seed, delivered through the worker's secret manager
- `ATTEMPT_TERMINATION_RECEIPT_PUBLIC_KEYS_JSON`: JSON object mapping trusted
  key IDs to base64-encoded 32-byte Ed25519 public keys

Keep private signing material out of repository files, workflow arguments,
logs, metrics, and receipt payloads. Rotate by adding the new public key to the
trusted ring before deploying workers that sign with the new key; remove the
old public key only after its workers and outstanding receipts are retired.

If signing or receipt-persistence configuration is missing or invalid,
the worker does not remove the cgroup directory. The directory (which may be
empty after process termination) remains available for the per-host supervisor
to inspect. No receipt is recorded and no capacity is automatically released;
the reservation remains `RECONCILE_REQUIRED` until evidence-backed or explicit
operator reconciliation.

## Worker-loss and supervisor-restart recovery

Host-local cgroup inspection runs in the standalone
`video_streaming.execution.supervisor_daemon` process on each worker host,
using that host's delegated cgroup root and stable worker identity. It scans
durable Attempt-scope ownership records for that host independently of mutable
Attempt lease fields and capacity reservations, while retaining a legacy scan
for pre-migration reservation/Attempt records. It can reconcile RUNNING as well
as terminal Attempts. For an existing Attempt cgroup it checks the kernel population
counter, writes `cgroup.kill` when descendants remain, and waits for an empty
scope before recording a receipt. The outcome is `CGROUP_KILL` when the daemon
sent the kill and `SUPERVISOR_RESTART` when it found the scope already empty.
The receipt is bound to the Attempt lease hash, worker, Job, Workflow, Stage,
boot ID and cgroup device/inode. Previously stored, authenticated receipts are
re-applied before new receipts are considered.

The worker seals its own scope by setting `pids.max=0` before signing a
receipt. The standalone supervisor does the same while holding Stage, Attempt,
Job and Reservation row locks, immediately after revalidating the expired lease.
The kernel then rejects new process admission into that Attempt cgroup before
the supervisor sends `cgroup.kill` or accepts an empty-scope receipt.

The periodic `recover_expired_workflow_attempts` Celery task is database-only:
it quarantines expired capacity and runs the independent Attempt recovery path.
It does not inspect or wait for host-local cgroups, so a slow supervisor cannot
delay cancellation or database recovery.

## Durable scope lifecycle

The scope record moves through `REGISTERED`, `TERMINATION_PENDING`,
`CLEANUP_PENDING`, `RECEIPT_PERSISTED`, `MISSING` or `CLEANED`.
Registration is fail-closed: if the exact scope identity cannot be committed,
the worker removes the empty cgroup and does not enter the handler body. Heartbeat
renewal is allowed only while the scope remains `REGISTERED`; after the
supervisor fences it, a clock step cannot renew the Attempt lease.

Attempt recovery, retry admission and capacity release are gated by this
durable state. A scope with a pending receipt or cleanup cannot be finalized or
replaced. The worker marks it `CLEANED` only after a verified receipt is
persisted and the exact directory is removed. The supervisor independently
retries receipt persistence and directory cleanup. A locally confirmed missing
scope is marked `MISSING`; it is not represented as a signed receipt.

A missing cgroup directory (including after a host reboot), unreadable
cgroup state, missing signing keys, failed kill, or incomplete evidence is not
treated as termination. No receipt is fabricated and the reservation remains
quarantined for manual reconciliation. After worker loss, per-process exit
codes may be unavailable; the receipt records an empty exit-code list rather
than inventing process results. The outcome distinguishes a kill sent by the
daemon (`CGROUP_KILL`) from an already-empty scope (`SUPERVISOR_RESTART`).

## Capacity reconciliation

A receipt recorded while the Attempt lease is still live is evidence only; it
does not release a live reservation. When the reservation lease expires, the
capacity sweep may release it only if the receipt's worker and lease digest
match the reservation and the Attempt lease is expired or terminal. The
reservation transition and an audit event recording the receipt hash/key ID
commit together.

A missing, invalid, stale, cross-Attempt, cross-worker, or replay-conflicting
receipt never releases capacity. This mechanism is specific to the Linux cgroup-v2 supervisor and applies only
to cgroup-backed capacity reservations. Operations without a reservation
retain the established lease-recovery behavior.

## Retry and cancellation gating

When cgroup mode is enabled, an active Job with a cgroup-backed capacity
reservation cannot start a replacement Attempt on lease expiry alone. Recovery requires either a
persisted, verified supervisor receipt or explicit operator-attested
termination evidence before it clears the old lease, transitions the Stage to
retry state, or emits a retry outbox event. Without either form of evidence,
the Attempt remains RUNNING with its expired lease retained and the capacity
reservation remains `RECONCILE_REQUIRED`. Cgroup-backed Attempts without a capacity reservation still require their
durable scope to reach `CLEANED` or `MISSING` before retry/finalization;
they have no capacity reservation to release, but a replacement process must
not overlap an unresolved old cgroup. Only pre-migration or non-cgroup Attempts
without a durable scope retain legacy lease recovery behavior.

For a scope-tracked Attempt, even terminal Job cancellation waits until the
scope is `CLEANED` or locally confirmed `MISSING` before recovery clears
the Attempt lease. If a capacity reservation exists and no authenticated receipt
or operator attestation is available, the reservation remains
`RECONCILE_REQUIRED` and is not released. An identical,
previously authenticated receipt may be replayed and reconciled even if the
current signing configuration is missing or invalid. Missing configuration
blocks creation of new receipts, not replay of stored evidence.

Celery Beat runs the database-only recovery task every 15 seconds. The
cgroup-v2 supervisor is separately opt-in
(`ATTEMPT_CGROUP_V2_ENABLED` defaults to false) and runs as a per-host daemon.
When cgroup mode is enabled, unverifiable evidence leaves reserved capacity
quarantined for manual reconciliation. When cgroup mode is disabled, the
database task retains legacy lease-based recovery; that mode does not prove
process-tree termination and must not be treated as cgroup-backed evidence.
With durable dispatch disabled, ordinary Jobs are not retried; terminal
cancellation can still finalize while unresolved cgroup-managed capacity
remains quarantined.
## Operational boundary

This code does not establish that cgroup v2 is delegated on a production host,
that signing keys are provisioned, or that supervisor receipts have been
observed under real worker crashes. Keep durable dispatch disabled until the
Linux cgroup acceptance, PostgreSQL receipt/reconciliation tests, staging
rollout, monitoring, and rollback gates pass.
