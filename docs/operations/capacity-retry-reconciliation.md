# Capacity-deferred wake-up reconciliation

## Source of truth

A temporary CPU-capacity refusal is persisted in the same PostgreSQL transaction as:
- the incremented Stage deferral count;
- the Stage-version fence;
- the next eligibility timestamp and normalized reason codes;
- a transactional `WORKFLOW_PLAN_DISPATCH` Outbox row with a deterministic wake-up identity;
- an `ATTEMPT_CAPACITY_DEFERRED` event.

The Celery countdown is not the source of truth. The Outbox row is delivered at least once. If a broker accepts a message and it is subsequently lost, the reconciler can create a new wake-up after the last published row exceeds the configured loss grace period.

## Admission-window idempotency

The claim path captures `stage.version:capacity_deferral_count` while the Stage row is locked and attaches it to `CapacityUnavailable`. The delayed refusal task carries that marker into `record_capacity_admission_outcome`.

- A marker count lower than the current persisted deferral count is a duplicate or delayed delivery from an already-consumed admission window. It is acknowledged without incrementing budget or creating another wake-up, even if the previous retry deadline has elapsed.
- A marker count equal to the current count is a fresh admission observation. It may consume the next deferral only after the current retry deadline.
- A marker for another Stage version is stale and cannot change the Stage or Job.

The retry deadline is calculated after Outbox, Stage, Job and Workflow locks are acquired. The explicit `now` override remains available for deterministic tests.

## Bounded, fair reconciliation

The reconciler selects only due, current-generation Stages belonging to non-terminal Jobs and Workflows. Terminal records are filtered before the batch limit.

Rows blocked by a live Attempt, incomplete input/dependencies, a PENDING/PROCESSING wake-up, or a recently published wake-up receive a persisted `capacity_retry_scan_after` cooldown. This moves them out of the next batch so later due Stages can be scanned. Outbox PENDING and PROCESSING rows for the Job are locked in id order before Stage, Job and Workflow. PUBLISHED/DEAD rows for the exact wake-up are also locked before Stage; the subsequent matching-row read does not acquire another Outbox lock.

A new Outbox wake-up is created only when no live wake-up exists and the latest PUBLISHED wake-up is older than the loss grace period.

## DEAD is not a lost PUBLISHED message

A `DEAD` Outbox row means the relay exhausted its configured retry budget. The reconciler does not replace it with a fresh row or reset relay attempts. It records `CAPACITY_RETRY_WAKEUP_DEAD`, sets `capacity_wakeup_dead_at`, and excludes the Stage from automatic dispatch and reconciliation.

Only the permission-checked, audited `replay_dead_outbox` operation may re-arm the same Outbox row. It clears the Stage dead/cooldown markers only when the row's encoded Stage version and deferral count still match the current Stage generation. A stale-generation DEAD row cannot be replayed into a newer Stage generation.

## Stage generation changes

Retry timestamps, scan cooldowns and DEAD markers apply only while `capacity_deferral_stage_version == stage.version`. A new Stage generation clears stale retry/wakeup metadata; old Outbox rows remain historical and are not allowed to re-arm the new generation. The migration backfill preserves historical deferral counts and reason codes but only re-arms a Stage when the latest deferral event's `stage_version` matches the current Stage version.

## Evidence and limits

PostgreSQL tests cover:
- duplicate refusal deliveries across an exhausted budget and a fresh admission window;
- retry delay beginning after lock acquisition;
- terminal Job/Workflow filtering before the candidate limit;
- scan cooldown fairness;
- PROCESSING Outbox lock ordering;
- lost PUBLISHED wake-up recreation;
- DEAD wake-up quarantine and audited manual replay;
- stale Stage-generation fencing.

This is repository/CI evidence, not deployed staging acceptance. Durable dispatch remains default-off until the separate worker/broker, secrets/KMS, monitoring/rollback and Linux cgroup-v2 gates have real deployed evidence.
