# Attempt termination receipts and per-host supervisor

## Safety invariant

An expired worker lease is not proof that its FFmpeg/FFprobe process tree stopped. A capacity reservation remains `RECONCILE_REQUIRED` until one of these is present:

1. An authenticated, append-only Ed25519 Attempt termination receipt whose lease identity matches the reservation; or
2. Explicit operator-attested termination evidence recorded through the existing capacity reconciliation API.

When `ATTEMPT_CGROUP_V2_ENABLED=true`, every registered cgroup-backed Attempt
is gated by its durable scope owner, whether or not a capacity reservation
exists. A replacement Attempt cannot start and the old Attempt cannot finalize
until the scope is `CLEANED` or locally confirmed `MISSING`. A reserved
Attempt still requires an authenticated receipt or operator attestation before
capacity can be released; an unresolved reservation remains
`RECONCILE_REQUIRED`. Non-cgroup and pre-migration Attempts without a durable
scope retain legacy lease-recovery behavior. When cgroup mode is disabled, all
Attempts retain the legacy lease-recovery behavior.

## Worker-side receipt

When `ATTEMPT_CGROUP_V2_ENABLED=true`, the worker creates one cgroup per Attempt and tracks each launched child. After the kernel reports the cgroup empty and child processes are reaped, the worker seals further admission by setting `pids.max=0`, verifies the scope remains empty, and then signs a receipt containing only:
- Attempt/Job/Workflow/Stage identifiers;
- SHA-256 of the lease token (never the token);
- stable per-host worker identity;
- cgroup scope id, device and inode;
- kernel boot id and monotonic timestamp;
- UTC observation time, termination outcome and bounded process exit codes.

Before entering the handler body, the worker commits an `AttemptScopeOwnershipRecord`
with the exact scope ID, device/inode, boot ID, worker identity and lease-token
digest. Registration failure prevents subprocess admission. The record survives
Attempt lease-field clearing and capacity-reservation transitions; the raw lease
token and signing key are never stored in it.

The receipt is verified against the trusted public-key ring before the append-only database insert. The database row has one-receipt-per-Attempt and receipt-hash uniqueness constraints plus UPDATE/DELETE rejection. If signing or persistence fails, the worker preserves the cgroup directory for the host supervisor; it does not silently clean up evidence.

## Per-host supervisor

The supervisor is a separate process, not a Celery task dispatched to an arbitrary worker. Run one instance on each Linux worker host, with access to the same delegated cgroup-v2 root and database as that host's worker:

```bash
python -m video_streaming.execution.supervisor_daemon --once
python -m video_streaming.execution.supervisor_daemon --interval-seconds 15 --limit 100
```

Required host configuration:
- `ATTEMPT_CGROUP_V2_ENABLED=true`
- `ATTEMPT_CGROUP_V2_ROOT`: the delegated cgroup root local to this host.
- `ATTEMPT_CGROUP_V2_WORKER_ID`: a stable, safe identity unique to this host. It must be identical in the worker and supervisor environments and remain stable across restarts.
- `ATTEMPT_TERMINATION_RECEIPT_KEY_ID`
- `ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64`
- `ATTEMPT_TERMINATION_RECEIPT_PUBLIC_KEYS_JSON`

The worker uses the stable host identity as the Attempt lease owner when cgroup mode is enabled. The supervisor query filters durable scope owners and legacy reservations by that identity before inspecting local cgroup paths. A supervisor on host A therefore cannot mark host B's cgroup as missing. Do not reuse a host identity across machines or point the supervisor at a shared/non-local cgroup root.

The supervisor first re-applies already-verified stored receipts (which do not require the current signing key or a live cgroup path). For new receipts it revalidates the durable owner and expired lease while holding Stage → Attempt → Job → Reservation → Scope row locks. While those locks are held it seals the exact Attempt cgroup by writing `pids.max=0`, preventing late process admission; it then writes `cgroup.kill` if populated, waits for `populated 0`, signs the observed scope identity, and persists the receipt. Transient scan failures persist a last-attempt timestamp on the scope owner (or the legacy Attempt/reservation row) and become eligible again after a 60-second cooldown. Never-scanned scopes are selected first, and the merged scan batch is bounded and fairly ordered so a failed oldest scope cannot monopolize it. A missing cgroup directory is marked `MISSING`; this is not a fabricated receipt. A capacity reservation remains quarantined for operator reconciliation without authenticated evidence. Missing scopes, missing keys, invalid signatures, timeout, or database failure leave reserved capacity quarantined.

## Key rotation

The trusted public-key JSON maps key id to base64 raw Ed25519 public key. Keep old public keys available while receipts signed by them remain in use. The current private key must match its public entry. Rotation changes the active key id/private seed; it does not rewrite existing receipt rows. Stored receipts are re-applied from their immutable verified database record.

## External acceptance and defaults

Both `ATTEMPT_CGROUP_V2_ENABLED` and durable dispatch remain default-off. This repository provides unit/PostgreSQL tests and a per-host CLI; it does not grant Linux cgroup delegation, mount the host cgroup tree, provision signing keys, or prove that the supervisor runs on every production worker host.

Before enabling the flag, #369 still requires real delegated cgroup-v2 Linux acceptance on each worker topology, process-tree termination evidence, supervisor/worker host identity parity, signing-key provisioning/rotation, and restart/recovery rehearsal. A host reboot that destroys the cgroup tree without a receipt leaves the reservation quarantined for operator reconciliation; the system never infers termination from a missing directory alone.
