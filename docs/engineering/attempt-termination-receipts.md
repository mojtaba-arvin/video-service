# Attempt-bound worker termination receipt contract

## Status

Design contract for #338. This document does not claim that automatic receipts are implemented. Until the signed-receipt path is implemented and tested, the existing operator-attested reconciliation remains the only supported release path for RECONCILE_REQUIRED reservations.

## Trust boundary

The receipt signer must be a trusted process supervisor, not an ordinary workflow handler or a caller-provided gRPC field. Use Ed25519 signatures with a key ID and a verifier-side allowlist of public keys. Private signing material is provisioned only to the supervisor runtime; the API/repository process receives public keys only. Key rotation must allow overlapping old/new public keys and must not silently accept unknown key IDs.

## Canonical receipt payload

The signed canonical JSON payload must contain:

- schema version and unique receipt ID;
- Job, Workflow, Stage and exact Attempt IDs;
- SHA-256 of the Attempt lease token (never the raw token);
- lease expiry observed by the supervisor;
- stable worker/supervisor identity and supervisor boot ID;
- process-scope type and a stable cgroup/process-scope identity digest;
- monotonic termination timestamp in nanoseconds and wall-clock UTC timestamp;
- termination outcome (SIGTERM_EXITED, SIGKILL_EXITED, CGROUP_KILL_EMPTY, or an explicit failure outcome);
- evidence that the full process scope reached an empty state, including the observed cgroup populated=0 state where cgroup v2 is used.

Canonicalization must be deterministic and versioned. The signature covers every field above. Do not include raw command lines, environment variables, media paths, customer payloads, raw lease tokens or raw evidence in logs.

## Durable acceptance boundary

The repository must verify the signature against the configured key ID, validate all identifiers and timestamps, lock the exact reservation and Attempt in one PostgreSQL transaction, and compare the receipt lease hash to the reservation lease hash. A receipt for another Attempt, another lease, another worker scope, an unknown key, an expired/future-invalid timestamp, or an already superseded lease must be rejected.

Persist the receipt (or a strictly minimal immutable digest plus verified fields) before changing reservation state. Enforce uniqueness for receipt ID and for the accepted receipt per Attempt/lease identity. Duplicate identical receipts are idempotent; different receipts for the same accepted lease are conflicts. Only a verified receipt may transition RECONCILE_REQUIRED to EXPIRED.

## Worker loss and supervisor restart

A worker process cannot be relied on to run cleanup after SIGKILL or host restart. The supervisor must own a durable per-Attempt scope manifest and a restart-recovery scan. On recovery it must verify the scope identity, terminate any surviving descendants, wait for the scope to become empty, and then sign a receipt. A missing manifest, inaccessible cgroup, unavailable signer, or incomplete termination leaves capacity quarantined.

Monotonic timestamps are meaningful only within one boot; include the boot ID and never compare monotonic values across boots. Wall-clock time is supplementary and must not replace the exact lease identity check.

## Rollout

- Keep GPU/Spot disabled.
- Keep durable dispatch default-off.
- Keep the manual operator-attested path as a separately audited fallback.
- Do not automatically release capacity from process exit status, expired lease alone, an unverified filesystem marker, or a worker-supplied receipt.
- Add PostgreSQL concurrency, duplicate/replay, wrong-Attempt, stale-lease, supervisor-restart, SIGTERM, SIGKILL and cgroup-v2 kernel acceptance tests before enabling the automation.
