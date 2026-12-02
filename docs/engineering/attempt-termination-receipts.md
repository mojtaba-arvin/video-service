# Attempt termination receipts

## Purpose

A cgroup being empty is not, by itself, durable evidence that a specific worker
lease and Attempt scope were terminated. A supervisor receipt binds the kernel
scope observation to the exact Attempt, Job, Stage, worker, and SHA-256 digest
of the lease token. The raw lease token is never serialized.

## Receipt trust boundary

The supervisor signs a canonical JSON payload with Ed25519. The payload
contains:

- schema version and exact Attempt/Job/Workflow/Stage identifiers
- worker identity and lease-token SHA-256 digest
- deterministic cgroup scope name, device and inode
- Linux boot ID and monotonic observation timestamp
- UTC observation time, termination outcome, and bounded process exit codes

The repository accepts only a valid signature from the configured public-key
ring and verifies that the payload identifiers, worker, and lease digest match
the still-persisted Attempt lease. A unique constraint allows one receipt per
Attempt; exact replay is idempotent and a conflicting receipt is rejected.
Receipt rows and their database trigger are append-only.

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

If any signing or persistence configuration is missing or invalid, cgroup
cleanup still runs, but no receipt is recorded and no capacity is automatically
released. The reservation remains in the existing `RECONCILE_REQUIRED` path
for explicit operator reconciliation.

## Capacity reconciliation

A receipt recorded while the Attempt lease is still live is evidence only; it
does not release a live reservation. When the reservation lease expires, the
capacity sweep may release it only if the receipt's worker and lease digest
match the reservation and the Attempt lease is expired or terminal. The
reservation transition and an audit event recording the receipt hash/key ID
commit together.

A missing, invalid, stale, cross-Attempt, cross-worker, or replay-conflicting
receipt never releases capacity. This mechanism is specific to the Linux cgroup
v2 supervisor; non-cgroup process control continues to use the established
manual reconciliation path.

## Operational boundary

This code does not establish that cgroup v2 is delegated on a production host,
that signing keys are provisioned, or that supervisor receipts have been
observed under real worker crashes. Keep durable dispatch disabled until the
Linux cgroup acceptance, PostgreSQL receipt/reconciliation tests, staging
rollout, monitoring, and rollback gates pass.
