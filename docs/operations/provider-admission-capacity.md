# Transcode Provider admission and saturation

The public v1 Transcode Provider has a provider-wide bound on accepted active
Jobs. Configure `WORKFLOW_PROVIDER_MAX_ACTIVE_JOBS` as a positive integer in
the service environment before enabling the provider. Its default is `0`;
with that default, `GetCapabilities.provider_ready` is false and new provider
submissions fail closed. Do not select the value by guesswork: size it from
measured staging throughput, worker capacity, queue-wait objectives and the
tenant policy inventory.

## Admission boundary

- The bound counts provider-v1 Jobs in `QUEUED`, `RUNNING`, or
  `CANCEL_REQUESTED`. Terminal Jobs release a slot.
- A PostgreSQL transaction-scoped advisory lock serializes global admission
  across concurrent tenant submissions. The active count and new Job/outbox
  insert are in the same transaction, so concurrent tenants cannot overshoot
  the configured bound.
- Exact idempotent replays return the existing Job before consuming another
  slot. After an ambiguous submit timeout, retry with the same idempotency key.
- Per-tenant active-Job quotas and rolling submission-rate limits remain
  separate controls. The global bound does not replace either policy.
- At saturation, an unaccepted submission returns retryable
  `PROVIDER_UNAVAILABLE`. Clients use the v1 bounded full-jitter backoff
  guidance and retain the same idempotency key for the same request.

## Capacity and dependency signals

- Worker readiness is based on fresh, verified FFmpeg capability evidence;
  stale or missing worker profiles make the provider unavailable.
- PostgreSQL is authoritative for active Jobs, tenant quotas, CPU reservations
  and dispatch intent. A failed admission snapshot or transaction fails
  closed; database/broker counters are not treated as capacity truth.
- CPU pool admission remains enforced at Attempt claim by the PostgreSQL
  reservation policy. GPU and Spot pools remain disabled until their adapters
  and recovery contracts are independently verified.
- Broker unavailability after a Job has committed does not undo acceptance.
  The transactional outbox retains the dispatch intent and applies its
  bounded retry/dead-letter policy. Callers poll the same Job; they must not
  create replacement work with a new idempotency key.
- The global active-Job bound caps provider backlog while the outbox recovers.
  An exhausted outbox row requires operator reconciliation; it is not silently
  discarded or converted into a new submission.

## Rollout and rollback

1. Set a reviewed positive `WORKFLOW_PROVIDER_MAX_ACTIVE_JOBS` based on
   staging evidence and provision per-tenant Job quota/rate policies.
2. Verify fresh worker capability heartbeats and the PostgreSQL capacity
   policy. Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` until the separate
   staging, identity, broker/worker, monitoring and rollback gates pass.
3. Exercise concurrent cross-tenant admissions at the configured bound,
   idempotent replay at saturation, terminal-slot release, database outage,
   broker outage/recovery and bounded outbox retry exhaustion.
4. To stop new provider admission, set the provider limit to `0` or disable
   the durable-dispatch gate. Do not delete accepted Jobs or outbox rows.
   Existing accepted work remains governed by its durable state and the
   separately approved recovery/rollback procedure.

A configured limit is a software admission guard, not proof of deployed worker
isolation, a production SLO, or staging acceptance.
