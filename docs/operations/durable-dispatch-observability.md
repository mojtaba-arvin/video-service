# Durable dispatch observability and staging evidence

## Status and safety

This document separates merged repository implementation from deployment acceptance. Former Issues [#215](https://github.com/mojtaba-arvin/video-service/issues/215) and [#238](https://github.com/mojtaba-arvin/video-service/issues/238) were closed during backlog reconciliation because the remaining requirements were external operator acceptance; this document is retained as the operational reference. Their closure is not evidence that monitoring/rollback was accepted. The durable dispatch flag remains `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`. Do not deploy the relay schedule, switch CreateJob routing, or enable durable dispatch until the staging gates in the durable VOD release runbook are evidenced and operationally authorized.

PostgreSQL is authoritative for outbox state and append-only workflow events. Celery/Redis are transport and projections. Delivery is at-least-once; consumers and side-effect adapters must remain idempotent.

## Repository implementation

The repository implements a dependency-free Prometheus text exporter served at `/metrics` and `/healthz`. The exporter and durable-dispatch telemetry implementation are merged on protected `main`; the PR #463 SHA below is a historical implementation baseline, not the current branch. The deployment evidence ledger below remains NOT RUN:

- Loopback bind (`127.0.0.1:9108`) by default. Non-loopback binding requires explicit `WORKFLOW_OUTBOX_METRICS_ALLOW_REMOTE=true` and must remain behind an internal network policy.
- Fixed bounded labels only: outbox state and relay outcome, plus upload-admission state, fixed rejection reason and aggregate outcome. No Job, Workflow, Outbox, tenant, operator, URL, filename, plan fingerprint, task ID, or arbitrary exception labels.
- State counts are read from PostgreSQL; oldest-pending and oldest-upload-queue ages are omitted when their queues are empty, not coerced to zero.
- Upload-admission queue-wait and enqueue-to-upload-start p50/p95 percentile gauges use a bounded recent sample (at most 1,000 rows). Durable request rows retain tenant-scoped state and fixed rejection reason codes; these are queryable through the restricted `admission-stats` CLI command, never exposed as Prometheus tenant labels.
- Durable outcomes include publish, retry, dead-letter, cancellation, lease loss and manual replay.
- PostgreSQL statement timeout is bounded. An observation failure returns HTTP 503 with no metric samples; it never emits fabricated zeroes.
- Threshold gauges are omitted unless explicitly configured from an accepted measured staging baseline. No numeric SLO or alert threshold is invented.
- `/healthz` is also backed by the same PostgreSQL observation path; failure is not reported as healthy.

The exporter is a repository capability. It is not proof that a scrape target, dashboard, alert receiver or on-call route is deployed.

## Dashboard template

The importable Grafana dashboard template is
[`dashboards/durable-dispatch.json`](dashboards/durable-dispatch.json). It
covers outbox state counts, oldest pending age, durable outcome rates, lease
loss, retries/dead letters, telemetry freshness, cancellations, audited replay
requests, current DEAD rows, upload-admission queue depth, active reservations,
queue/admission wait samples, durable rejection reasons and aggregate outcomes.

The template has no embedded alert thresholds or staging datasource URL. Bind
it to the private Prometheus scrape target only after deployment, then export
the provisioned dashboard JSON and record its SHA alongside the staging
deployment/image digests. A committed template is not evidence that a live
dashboard or alert route exists.

## Alert rules

CI validates the rule file with `promtool check rules` and executes
`promtool test rules` using
[`alerts/durable-dispatch.test.yml`](alerts/durable-dispatch.test.yml). The
fixtures cover a healthy empty queue, oldest-pending threshold breach, lease
loss and retry pressure, dead-letter rows, stale/missing exporter samples, and
missing freshness-threshold configuration. These tests validate PromQL rule
behavior only; they do not prove an Alertmanager route, notification delivery,
acknowledgement or resolution in staging.


The Prometheus rule template at [alerts/durable-dispatch.rules.yml](alerts/durable-dispatch.rules.yml) covers oldest pending age, repeated lease loss, DEAD rows, retry pressure and missing/stale telemetry.

Threshold-driven alerts require baseline-owned series:
- `video_workflow_outbox_alert_threshold_seconds{signal="oldest_pending_age"}`
- `video_workflow_outbox_alert_threshold_seconds{signal="telemetry_stale_after"}`
- `video_workflow_outbox_alert_threshold_total{signal="lease_loss"}`
- `video_workflow_outbox_alert_threshold_total{signal="relay_retries"}`

Do not provision these series from guesses or synthetic CI timings. Derive them from representative staging samples and document the measurement window, workload, exclusions, scrape interval and owner. The DEAD-row alert is a direct condition; it does not invent an SLO.

## Baseline and alert exercise

With the feature gate off initially, deploy the exporter to the intended internal staging network and collect timestamped samples from the same API/relay/worker candidate and intended PostgreSQL/broker topology. Capture idle, normal, burst, broker-degraded, relay-restart and worker-loss periods. Record exact commit, image digests, database revision, scrape configuration, raw samples, dashboard export and operator.

After baseline approval, provision threshold gauges and exercise each alert through the real staging receiver. Retain firing/resolved timestamps, alert ID, route, acknowledgement, owner and redacted evidence. Unit tests of PromQL or HTTP handlers are not proof of alert delivery.

## Safe operator workflow

Use the restricted host/container identity and database role described by the release runbook. Do not expose the operator CLI or metrics endpoint as a public RPC.

From `video-streaming/`:

```sh
PYTHONPATH=. python -m video_streaming.workflows.outbox_admin stats
PYTHONPATH=. python -m video_streaming.workflows.outbox_admin admission-stats --limit 100
PYTHONPATH=. python -m video_streaming.workflows.outbox_admin metrics-server
PYTHONPATH=. python -m video_streaming.workflows.outbox_admin dead --limit 100
PYTHONPATH=. python -m video_streaming.workflows.outbox_admin inspect <outbox-id>
```

Manual replay is restricted to inspected DEAD rows after root cause correction and an incident/change record. The supplied `operator_id` is audit metadata, not an authenticated identity; verify the actor through the host/container access logs and change record. Never replay PENDING, PROCESSING, PUBLISHED or CANCELLED rows.

## Rollback and forward recovery

1. Stop new durable acceptance and relay scheduling first.
2. Keep the staging worker/consumer path enabled until broker queues are drained and every PUBLISHED dispatch has a corresponding durable Attempt or a documented terminal reconciliation.
3. Only then disable the staging feature gate. If draining cannot be proved, leave the staging gate enabled, stop the rehearsal and perform documented forward recovery; do not disable consumers and silently lose acknowledged tasks.
4. Preserve PostgreSQL Outbox, Workflow, Attempt, event and Artifact history. Never delete or downgrade away durable history to make rollback appear clean.
5. Roll back application images only to a version that can read every persisted plan and state transition; otherwise deploy a forward-compatible fix.
6. Verify broker redelivery and downstream idempotency before resuming the legacy path or any future cohort.
7. Record before/after image digests, migration revisions, row counts, event counts, artifact checksums and accountable operator/owner sign-off.

## Deployment-only evidence ledger

| Evidence | Required record | Status |
|---|---|---|
| Environment / region / timestamp | Exact staging identity | NOT RUN |
| API / relay / worker image digests | Immutable release candidate digests | NOT RUN |
| Git commit and migration revision | Exact SHA and Alembic head | NOT RUN |
| Exporter scrape and health check | Prometheus target and redacted output | NOT RUN |
| Dashboard and raw baseline export | Read-only links and source samples | NOT RUN |
| Alert rules and receiver | Deployed config SHA and route owner | NOT RUN |
| Alert exercises | Firing/resolution and acknowledgement evidence | NOT RUN |
| Redaction regression | Sanitized credential/customer-data test output | NOT RUN |
| Broker outage / relay crash / worker loss | Run IDs and redacted logs | NOT RUN |
| Rollback / forward recovery | Before/after inventory and compatibility evidence | NOT RUN |
| Responsible operator / service owner | Explicit operational sign-off | NOT RUN |

## Latest recorded repository evidence (2026-12-02)

The AWS-free acceptance workflow passed on
[`c1d36d404931e8c30b12a5ab66dca8ea180a8dc2`](https://github.com/mojtaba-arvin/video-service/commit/c1d36d404931e8c30b12a5ab66dca8ea180a8dc2):
[run 46963570941](https://github.com/mojtaba-arvin/video-service/actions/runs/46963570941),
artifact `durable-dispatch-acceptance-46963570941-1` (ID `15651961002`).
Its Python 3.9 and 3.12 lanes both passed the PostgreSQL repository, Redis/Celery,
relay/cancellation, operator replay and outbox metrics exporter suites. The
artifact includes the raw `outbox_metrics_exporter.log` and per-lane manifests.

This verifies the exporter and its PostgreSQL observation path inside the
ephemeral AWS-free integration topology. It does not establish a deployed
Prometheus scrape target, live dashboard datasource, Alertmanager receiver,
notification acknowledgement, baseline-derived thresholds or on-call route.
The run below is historical repository evidence on its recorded SHA, not evidence for the current `main` baseline or a deployed environment. The deployment-only evidence ledger above therefore remains NOT RUN; do not
mark Issue #215 accepted from this artifact.

## Upload admission observability

The shared `/metrics` endpoint includes these bounded-cardinality upload-admission families:

- `video_workflow_upload_admission_requests{state}` for current request rows by fixed state.
- `video_workflow_upload_admission_queue_depth` and `video_workflow_upload_admission_active_reservations` for current queue/capacity gauges.
- `video_workflow_upload_admission_queue_wait_p50_seconds`, `video_workflow_upload_admission_queue_wait_p95_seconds`, `video_workflow_upload_admission_wait_p50_seconds`, and `video_workflow_upload_admission_wait_p95_seconds` gauges from the bounded recent sample, with corresponding sample-count gauges.
- `video_workflow_upload_admission_rejection_records{reason}` for the fixed `global_queue_full`, `tenant_queue_full`, `queue_deadline_expired`, and `admission_wait_deadline_expired` reason codes.
- `video_workflow_upload_admission_outcome_records{outcome}` for aggregate durable request outcomes.

Queue-capacity rejections are committed as `CANCELLED` request rows before backpressure is returned, so their reason codes remain queryable. Use `admission-stats` to inspect per-tenant keys and durable state/reason counts. Do not add tenant keys or tenant IDs to scrape labels. The bounded sample is an operational trend signal, not a latency SLO; derive thresholds only from an accepted staging baseline.

## Related

- [Durable VOD release and rollback runbook](durable-vod-release-runbook.md)
- [Workflow outbox relay operations](workflow-outbox-relay.md)
- [Reliability and observability standard](../engineering/reliability-observability-standard.md)
- [Former Issue #215](https://github.com/mojtaba-arvin/video-service/issues/215) (closed; external monitoring/rollback acceptance not implied)
- [Former umbrella Issue #238](https://github.com/mojtaba-arvin/video-service/issues/238) (closed; retained as historical tracking)

## Supervisor termination evidence metrics

The exporter also exposes fixed-cardinality counters for authenticated cgroup-v2
supervisor receipts:

- `video_workflow_attempt_termination_receipts_total{outcome}` with only
  `NATURAL_EXIT`, `CGROUP_KILL`, and `SUPERVISOR_RESTART` outcomes.
- `video_workflow_capacity_supervisor_reconciliations_total` for reservation
  releases backed by an exact Attempt/worker/lease-matching receipt.

These are append-only database totals rendered as Prometheus counters. They
must not add Attempt, Job, tenant, worker, cgroup path, boot ID, or key ID
labels. A rising `CGROUP_KILL` count is evidence of forced process cleanup,
not by itself a failure rate; a reconciliation count is not a substitute for
the receipt audit trail. Do not configure alert thresholds until a staging
baseline establishes expected rates and operator response. If the receipt
migration is unavailable, the scrape fails closed rather than reporting a
false zero. The metrics endpoint does not validate the receipt-signing key
ring: monitor the supervisor sweep's `disabled` or
`invalid_key_configuration` result separately. Missing signing keys prevent
new receipts but do not prevent an already-authenticated, persisted receipt
from being re-applied after lease expiry.

## Upload-admission telemetry rollout boundary

The upload-admission metric families and dashboard panels are implemented by PR #581, and the repository-level fairness/worker-death integration coverage was subsequently merged in PR #593 with exact-head and post-merge checks recorded in the current-state inventory. Issues #580, #582 and #301 were later closed during backlog reconciliation; their closure is not external deployment acceptance. Keep durable upload admission disabled until a separately authorized deployment has authoritative cross-host termination/fencing evidence, approved workload baselines, and operator acceptance. The historical issue references below do not represent an active open backlog. Queue-wait p50/p95 values are bounded recent-sample trend signals, not contractual latency SLOs; set thresholds only from a reproducible staging baseline. Per-tenant diagnostics remain restricted to the administrative CLI and must never become Prometheus labels.

## Upload-admission fairness and worker-death test boundary

The PostgreSQL/S3 integration suite now includes several independent-process and failure-injection acceptance tests:

- `test_upload_admission_bounds_starvation_during_sustained_mixed_arrivals` starts three tenant-specific worker processes, queues one head per tenant, waits for an acquired global reservation, and only then enqueues the remaining arrivals while that reservation is held. With equal tenant weights and one global/per-tenant active slot, every rolling three-admission window must include all three continuously backlogged tenants. This demonstrates a maximum two-admission gap only for the stated fixture and scheduler assumptions; it is not a production latency SLO or a guarantee for weighted priorities or changing tenant populations.
- `test_upload_admission_reclaims_reservation_after_worker_process_death` expires a reservation lease while its exact local PID is still alive and verifies that the reaper does not reclaim it. After that process is terminated, the same host/boot reaper reconciles the reservation using the exact PID/namespace identity.
  After reaper terminalization, the same test also verifies that a late renewal using the former reservation token is rejected.
- `test_upload_admission_keeps_queued_request_after_worker_process_death` kills an independent worker after it observes a request remaining QUEUED behind a saturated global slot, then starts a replacement worker and verifies that the same durable request is admitted and released.
- `test_upload_admission_retains_capacity_after_session_loss_during_upload` invalidates the dedicated PostgreSQL advisory-lock connection while the object-store call is blocked. A second request remains QUEUED because the durable RESERVED row still consumes capacity; after the first upload commits and releases its row, the second request can reserve.
- `test_upload_admission_renewal_racing_with_fence_is_serialized` starts renewal and an exact worker/boot fence concurrently. The race outcome records whether renewal succeeded during the race or was rejected; it does not assert which transaction committed first. A separate post-fence assertion verifies that neither renewal nor completion can succeed after the fence is committed.

PR #593 added the following focused cases; these are merged repository tests and their exact-head CI passed:
- `test_upload_admission_reaps_worker_killed_before_object_store_put` terminates a worker after admission and immediately before the store's `put_bytes_for_ingestion` implementation runs; it verifies an expired lease does not reclaim a live worker, then reconciles the dead owner's reservation without committing a chunk. This is a pre-put failure test, not proof of termination during an in-flight S3 request.
- `test_upload_admission_reaps_worker_killed_inside_s3_put_object_call` terminates a worker after the S3 client's `put_object` method is entered and blocked at its API boundary. It verifies the reservation remains held while that exact process is alive and is reconciled after process death. The injected gate is before the underlying HTTP transport; it is not evidence for a remote response loss after object-store acceptance.
- `test_upload_admission_reaper_treats_reused_pid_as_terminal_owner` simulates the same numeric PID with a changed process start time, so the old process identity cannot retain its lease.
- `test_upload_admission_reaper_fails_closed_on_pid_namespace_mismatch` compares matching and mismatching namespace views with the same terminal-looking PID-reuse evidence: matching namespace permits reclamation, while a mismatched namespace fails closed.
- `test_upload_admission_renewal_racing_with_expiry_preserves_live_owner` instruments the reaper's actual owner-check point, asserts that it has selected the expired row before renewal starts, and then overlaps renewal with the reaper's completion. The reaper must leave the still-live owner's reservation intact, and renewal must succeed after scheduler contention clears.

The same-host pre-put and S3-client-API-boundary worker-death cases, PID-reuse and namespace-mismatch cases, deterministic reaper-first live-owner renewal/expiry ordering, and post-reaper late-renewal rejection were merged in PR #593 and passed its exact-head CI. They establish the stated test scenarios only; transport-level response loss after object-store acceptance and authoritative remote-host termination/isolation are not established by these tests. Transport-level response loss after an object store accepts bytes and authoritative remote-host termination/isolation remain unproven; broader renewal/expiry permutations also remain open, as do the separate #582/#301/#262 gates. Keep rollout disabled until those gates are accepted.
