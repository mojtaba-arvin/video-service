# Capacity administration runbook

## Safety defaults

- Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` until separately authorized staging acceptance is signed off. Former Issues #212/#215 were closed as external operator acceptance; their closure is not a PASS.
- Configure CPU pools only. GPU and Spot pool activation is rejected by the repository.
- Do not reduce or disable a pool below RESERVED or RECONCILE_REQUIRED CPU usage.
- Keep quarantined reservations charged until exact-Attempt termination evidence has been verified and reconciled.
- Never put raw lease tokens, supervisor receipts, or termination evidence in logs or tickets. The API returns only a SHA-256 digest for audit correlation.

## Authorization

All capacity administration RPCs require the authenticated principal scope `video.capacity.admin`. Each mutation requires a non-empty operator reason and writes an append-only audit event with operator issuer/subject and policy version.

## Drain all nonterminal legacy Jobs before first activation

The ownership migration deliberately does not infer a tenant from request payloads, caller metadata, or reference IDs. Before pausing legacy workers, inventory **every nonterminal legacy Job, including owned Jobs**. A VALIDATED owned Job can still be waiting for its publication claim; ownership alone does not make that legacy claim compatible with an enabled CPU pool.

```sql
SELECT j.id, j.owner_tenant_id, j.state, w.execution_backend, j.updated_at
FROM workflow_jobs AS j
LEFT JOIN workflow_workflows AS w ON w.job_id = j.id
WHERE COALESCE(w.execution_backend, 'legacy_celery') <> 'durable_vod_v1'
  AND j.state NOT IN ('CANCELLED', 'FAILED', 'FINISHED')
ORDER BY j.updated_at, j.id;
```

Stop new legacy-backed submissions first, but keep existing legacy workers and dispatch running while every listed Job completes through its normal lifecycle. Re-run the inventory until it returns zero rows. Do not activate the CPU pool while any nonterminal legacy Job remains, whether owned or unowned. The repository's ownership drain guard remains an additional protection; it is not a substitute for this full legacy drain.

After the legacy inventory is empty, pause legacy workers/dispatch and verify no unreserved running Attempts remain. Keep the CPU pool disabled until the durable-dispatch cutover is approved and new submissions are confirmed to use the durable backend. Configure tenant policies and provision the pool only as part of that controlled cutover. If a legacy Job cannot complete, leave the pool disabled and escalate for a separately reviewed, audited reconciliation capability; do not infer ownership or edit Job state with direct SQL.

There is no automatic ownership backfill or supported operator reassignment for an unowned Job. If a legacy Job cannot complete and there is no existing authenticated application-level cancellation path that can safely terminate it, leave the CPU pool disabled and escalate for a separately reviewed, audited ownership-reconciliation capability. Do not assign owners or change Job state with direct SQL, and do not weaken the activation guard.

## Provision a CPU pool

After the unowned-Job inventory is empty, stop new workflow submissions and pause durable dispatch/worker claims. Drain all running Attempts that do not already hold an active `RESERVED` or `RECONCILE_REQUIRED` reservation. The repository independently rejects pool activation while any such unreserved Attempt is still running; do not bypass that guard or resume dispatch until the pool and tenant policies are configured.

Use `provision_capacity_pool` with a stable pool ID, positive CPU capacity units, `pool_kind=CPU`, an explicit enabled value, and an operator reason. Read back the persisted pool using `list_capacity_pools`. Review changes through `list_capacity_pool_audit_events`.

## Set a tenant budget

Use `provision_tenant_capacity_policy` with non-negative `max_active_attempts` and `max_cpu_units`. The repository rejects reductions below RESERVED or RECONCILE_REQUIRED usage. Read back via `list_tenant_capacity_policies` and review history with `list_tenant_capacity_policy_audit_events`.

## Reconcile a quarantined reservation

1. Query `list_capacity_reservations_requiring_reconciliation`.
2. Verify worker/process termination outside the API using the approved operator evidence source.
3. Submit `reconcile_capacity_reservation` with the exact Attempt ID, an evidence reference that is explicitly bound to that Attempt, and a reason.
4. Confirm the returned state is `EXPIRED`; retain the returned evidence hash for audit correlation.

This operator-attested path is a fallback, not an automated supervisor receipt. Issue #338 owns authenticated termination receipts. If evidence is missing, ambiguous, stale, or mismatched, do not reconcile; capacity must remain quarantined.

## Read-only inventory and audit

List APIs are bounded to 1–1000 records (default 100). Audit responses expose operator identity and reason but never lease-token hashes or raw evidence. Treat tenant IDs as operationally sensitive and restrict access to authorized operators.

## Rollback

To stop new reservations, disable the CPU pool only after all RESERVED and RECONCILE_REQUIRED reservations are released or reconciled. The repository prevents disabling/shrinking below reserved usage. Keep the durable-dispatch feature flag off during rollback; do not use database edits to bypass the audited API.

## Supervisor-confirmed process termination

On cgroup-v2 workers, a capacity reservation in `RECONCILE_REQUIRED` may be
released automatically only after an Ed25519-signed termination receipt has
been persisted for the exact Attempt lease. The receipt must match the stored
Attempt ID, Job/Workflow/Stage, worker identity, and lease-token digest; the
supervisor also records the cgroup device/inode, boot ID, monotonic timestamp,
termination outcome, and process exit codes.

Configure `ATTEMPT_TERMINATION_RECEIPT_KEY_ID`,
`ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64`, and
`ATTEMPT_TERMINATION_RECEIPT_PUBLIC_KEYS_JSON` through the worker secret
manager. Never place private key material in the repository or task payloads.
The private signing seed is removed from both cgroup-launched and fallback
media subprocess environments; only the trusted worker/supervisor process may
read it. If worker-side receipt persistence fails, the empty Attempt cgroup is
retained so the periodic supervisor can retry rather than losing termination
evidence during cleanup.

A missing/invalid receipt or public-key ring does not free capacity; use the
existing explicit operator reconciliation procedure. A receipt observed while
the lease is still live is retained as authenticated evidence but cannot
release that live reservation. The expiry sweep re-applies already-verified
stored receipts even after the worker cgroup directory has been removed, and
rechecks the exact reservation lease before releasing quarantined capacity.

The insert path verifies the Ed25519 signature against the configured public-key
ring. The append-only database row retains the canonical receipt payload,
key ID, signature digest, and receipt digest, but not the raw signature bytes.
Replaying an already-authenticated row therefore does not consult the current
key ring; removing a key prevents authentication of new receipts, not reuse of
evidence already accepted by the database. Database integrity and audit access
remain part of this trust boundary.

This is not evidence that production cgroup delegation or signing-key
provisioning is complete. Keep durable dispatch disabled until Linux cgroup
acceptance, PostgreSQL receipt/reconciliation tests, staging monitoring, and
rollback evidence pass.
