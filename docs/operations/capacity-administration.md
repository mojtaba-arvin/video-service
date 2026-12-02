# Capacity administration runbook

## Safety defaults

- Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` until the staging acceptance gates in #212/#215 are signed off.
- Configure CPU pools only. GPU and Spot pool activation is rejected by the repository.
- Do not reduce or disable a pool below RESERVED or RECONCILE_REQUIRED CPU usage.
- Keep quarantined reservations charged until exact-Attempt termination evidence has been verified and reconciled.
- Never put raw lease tokens, supervisor receipts, or termination evidence in logs or tickets. The API returns only a SHA-256 digest for audit correlation.

## Authorization

All capacity administration RPCs require the authenticated principal scope `video.capacity.admin`. Each mutation requires a non-empty operator reason and writes an append-only audit event with operator issuer/subject and policy version.

## Provision a CPU pool

Before enabling a CPU pool, stop new workflow submissions and pause durable dispatch/worker claims. Drain all running Attempts that do not already hold an active `RESERVED` or `RECONCILE_REQUIRED` reservation. The repository independently rejects pool activation while any such unreserved Attempt is still running; do not bypass that guard or resume dispatch until the pool and tenant policies are configured.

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
