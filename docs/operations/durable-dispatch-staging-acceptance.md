# Durable dispatch staging acceptance record

- **Issue:** [#212 — verify durable dispatch rollout in staging](https://github.com/mojtaba-arvin/video-service/issues/212)
- **AWS-free acceptance implementation:** [#239 — complete AWS-free durable dispatch acceptance and local fault harness](https://github.com/mojtaba-arvin/video-service/issues/239)
- **Parent:** [#71 — durable Job-to-Celery dispatch](https://github.com/mojtaba-arvin/video-service/issues/71)
- **Implementation:** [PR #151](https://github.com/mojtaba-arvin/video-service/pull/151)
- **Cancellation hardening:** merged into `develop` as commit `c60ef43ac03d3ec80c07597f59aae1130e9e4b7c`; this candidate must include the additive `CANCELLED` outbox state and relay-side suppression.
- **Status:** **AWS-FREE HARNESS IMPLEMENTED; EXACT-HEAD CI PENDING. DEPLOYED STAGING: BLOCKED — NOT RUN**
- **Preparation baseline:** `develop` at `362146c521a1e14f0c587fc7e02dec213aa9a7b7`
- **Acceptance candidate SHA:** not supplied / not established
- **Staging deployment and image digest:** not supplied / not established
- **Operator identity and execution timestamps:** not supplied / not established
- **Feature gate:** keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` in production throughout this rehearsal and until separate release approval. For dispatch-dependent staging scenarios only, the accountable operator may enable it for an isolated staging cohort during the approved change window. Scenarios limited to read-only durable-state inspection can run with the gate disabled; relay publication, broker redelivery, worker dispatch, poison-to-DEAD and replay scenarios require the staging gate to be enabled. Before disabling the staging gate, stop new durable submissions and stop new relay scheduling, then keep the staging worker/consumer path enabled until broker queues are drained and every `PUBLISHED` dispatch has a corresponding durable Attempt or a documented terminal reconciliation. Only then disable the staging gate. If draining cannot be proved, leave the staging gate enabled, stop the rehearsal, and perform a documented forward-recovery; never disable consumers and silently lose acknowledged dispatch tasks.

This record is an execution/evidence plan, not a claim that staging tests ran. Repository CI, test doubles, and local integration tests are not substitutes for the deployed broker/worker topology. Do not mark any gate PASS until the exact deployed image, timestamped output, and operator evidence are attached.

## 1. Verified implementation contract

The current implementation and operational docs establish:

- PostgreSQL is the authoritative workflow and dispatch state store. Broker messages carry stable Job/Workflow/plan references, not the plan body or secret material.
- The outbox relay claims bounded batches with PostgreSQL row locks / `SKIP LOCKED`, expiring leases, one-time lease tokens, and fenced acknowledgement/retry operations.
- Relay publication is **at-least-once**. If the broker accepts a message and the PostgreSQL `PUBLISHED` acknowledgement is lost, the same logical dispatch may be published again. Celery task IDs are correlation metadata, not deduplication.
- Consumers must re-read authoritative Job/plan state and claim each node through the PostgreSQL Attempt lease before side effects. Side-effect adapters must be idempotent.
- Celery dispatch and node tasks use late acknowledgement and `reject_on_worker_lost=True`; the actual broker's requeue/visibility behavior still requires deployment verification.
- Outbox retry is bounded (relay defaults: 20 attempts, exponential delay starting at 2 seconds and capped at 300 seconds); exhausted rows become `DEAD`.
- Manual replay accepts only a `DEAD` row and records operator identity and reason in a durable event.
- Cancellation and publication cannot share one atomic transaction across PostgreSQL and the broker. The consumer must re-check Job state. The merged cancellation hardening in `develop` commit `c60ef43ac03d3ec80c07597f59aae1130e9e4b7c` adds the `CANCELLED` outbox state, relay-side suppression, and a durable cancellation event; the pinned staging candidate must include this commit.
- The deployed workflow feature gate defaults to false. The release runbook explicitly says green CI does not authorize activation.

Relevant implementation references:
- `docs/operations/workflow-outbox-relay.md`
- `docs/operations/durable-vod-release-runbook.md`
- `docs/operations/transactional-outbox-foundation.md`
- `docs/decisions/0010-celery-attempt-lease-worker-integration.md`
- `video-streaming/video_streaming/workflows/relay.py`
- `video-streaming/video_streaming/workflows/tasks.py`
- `video-streaming/video_streaming/workflows/outbox_admin.py`

## 2. Preconditions — no test execution before these are recorded

| Required evidence | Value |
|---|---|
| Staging environment / account / region | NOT PROVIDED |
| Change / maintenance ticket and approval | NOT PROVIDED |
| Candidate source commit (full SHA) | NOT ESTABLISHED |
| API image digest (immutable) | NOT PROVIDED |
| Relay/scheduler image digest (immutable) | NOT PROVIDED |
| Worker image digest (immutable) | NOT PROVIDED |
| Migration image digest (immutable) | NOT PROVIDED |
| PostgreSQL engine/version and Alembic revision | NOT PROVIDED |
| Broker product/version/cluster and queue or exchange topology | NOT PROVIDED |
| Broker durability, message persistence, acknowledgement and redelivery policy | NOT PROVIDED |
| Celery version, transport, queue names, worker concurrency/prefetch/acks settings | NOT PROVIDED |
| Relay replica count and lease TTL / batch / retry configuration | NOT PROVIDED |
| Attempt lease TTL and reconciliation schedule | NOT PROVIDED |
| Handler factory identity and 13-operation registry validation | NOT PROVIDED |
| S3 bucket/prefix policy and KMS/STS workload identity evidence | NOT PROVIDED |
| Non-secret configuration snapshot (redacted) | NOT PROVIDED |
| Operator identity, reviewer, start/end timestamps | NOT PROVIDED |

Do not paste connection strings, credentials, tokens, signed URLs, plaintext callback URLs, secret envelopes, or customer media identifiers into this record. Record safe identifiers and secret-manager reference names only.

The exact same immutable candidate must be deployed to the API, relay/scheduler, migration job, and workers, with compatible schema and plan handlers. Do not use moving tags.

## 3. Execution matrix

Each test must use isolated synthetic Jobs and unique correlation IDs. Record the Job, Workflow, Stage, Attempt and outbox IDs in the secured evidence attachment (not as metric labels). Before every destructive fault injection, verify the target is staging-only and that unrelated Jobs are protected.

| Gate | Procedure against deployed topology | Required pass evidence | Status |
|---|---|---|---|
| Broker outage and recovery | Isolate the staging relay's broker connectivity while preserving PostgreSQL. Create accepted canary dispatch intent through the approved staging test path. Observe bounded retry scheduling and oldest-pending age. Restore broker connectivity and observe recovery. Exhaust a separate canary's retry budget to DEAD. | Timestamped broker fault/restore, relay logs, outbox state transitions, retry count/next-available times, pending-age graph, DEAD row, and proof unrelated Jobs continue. Accepted Job remains durable and is eventually dispatched or explicitly DEAD. | NOT RUN |
| Relay crash after broker acceptance, before PostgreSQL ack | Instrument a one-shot fault after broker publisher confirmation and before `mark_outbox_published`. Kill only that relay process. Allow real broker redelivery/retry and observe the duplicate logical dispatch. | Broker confirmation and process-exit timestamps; outbox lease expiry/reclaim; two or more broker deliveries where expected; same stable Job/Workflow/plan identity; one logical node Attempt owner; no duplicate Artifact/publication. Prove behavior from broker and PostgreSQL evidence, not mocked publisher calls. | NOT RUN |
| Worker crash after Attempt claim | Start a canary node and terminate its worker process after PostgreSQL Attempt claim but before completion. Do not acknowledge the delivery. Observe the actual broker's worker-loss behavior and Attempt lease expiry/reconciliation. | Worker termination timestamp, broker unacked/requeued/redelivered evidence, Attempt lease and owner transitions, recovery dispatch, exactly one active logical Attempt, and one validated/published Artifact. If broker does not redeliver automatically, document that fact and demonstrate the explicitly designed recovery mechanism. | NOT RUN |
| Multiple relays and lease fencing | Run at least two relay replicas against the same staging PostgreSQL and broker. Make both poll concurrently for a batch containing canary rows. Pause one relay past lease expiry, let the other reclaim, then resume the stale relay. | Replica identities, overlapping poll timestamps, database lease-owner/expiry snapshots, broker publish records, stale-owner fenced update result, and proof no stale acknowledgement overwrites the current lease owner. | NOT RUN |
| Cancellation before dispatch | Cancel a canary Job before its outbox row is eligible for publication. Exercise the relay on the deployed candidate including PR #210. | Job cancellation event, outbox CANCELLED state/event, no broker publication for that intent, and no Attempt or Artifact created. | NOT RUN |
| Cancellation racing broker publication | Pause a canary relay after its authoritative cancellation check but before broker publish; cancel the Job, then release the relay. Allow the message to reach the deployed worker. | Timestamped interleaving, broker message evidence (if publication won the race), consumer authoritative Job re-check, no new Attempt/side effect for cancelled Job, durable cancellation outcome, and no false success. A broker message may exist in this race; consumer suppression is the safety boundary. | NOT RUN |
| Poison isolation and audited replay | Inject a permanently invalid canary dispatch (for example unsupported event/plan identity) and a healthy unrelated canary. Let bounded retries exhaust. Inspect with `dead`, `inspect`, and `stats`. Replay only after recording an incident/change reason and operator identity. | Poison row reaches DEAD with safe error code and bounded attempts; healthy Job progresses; only an operator principal with approved host/container access and staging database credentials can invoke the CLI (a principal lacking those controls is denied). The CLI's `--operator-id` is operator-supplied audit metadata, not an authenticated identity; independently verify the operator through the change record and access logs. Replay creates `OUTBOX_MANUAL_REPLAY_REQUESTED` and only the selected DEAD row is requeued; final outcome is inspected. | NOT RUN |
| Rollback / forward recovery | Rehearse application rollback with pre-existing PENDING, LEASED, PUBLISHED and DEAD outbox history. Retain schema, rows, immutable plans, Attempts and Artifact identities. Verify old compatible workers/API do not misinterpret in-flight plans. | Before/after image digests, migration revisions, row counts/state snapshots, rollback/forward-recovery commands and outputs, no deleted outbox history, no lost accepted Job, and explicit operator sign-off. | NOT RUN |

### Required assertions for every scenario

1. PostgreSQL remains the source of truth for Job/Workflow/Stage/Attempt/Artifact and outbox state.
2. Delivery is at-least-once; duplicate messages are expected and safe. **Never claim exactly-once delivery.**
3. A redundant delivery of an already-handled or concurrently owned message creates no duplicate logical Attempt owner or non-idempotent side effect. No second published Artifact with the same logical output name is created for the same Stage. A recovery redelivery after a worker crash may create the first published Artifact for each logical output.
4. A stale relay/worker lease holder cannot mutate current state or publish an authoritative completion.
5. Every retry is bounded and observable; poison work cannot starve unrelated Jobs.
6. Secret values and customer data are absent from broker payloads, logs, metrics, and evidence attachments.
7. No test changes production configuration or production data.

## 4. Operator commands

Run only from the approved staging worker/relay container, using the candidate image and staging-only credentials. These commands are read/inspection operations except the explicitly audited replay and relay-once commands.

From `video-streaming/`:

```sh
PYTHONPATH=. python -m video_streaming.workflows.outbox_admin stats
PYTHONPATH=. python -m video_streaming.workflows.outbox_admin dead --limit 100
PYTHONPATH=. python -m video_streaming.workflows.outbox_admin inspect <outbox-id>
```

Replay is permitted only for an inspected `DEAD` row after incident/change approval:

```sh
PYTHONPATH=. python -m video_streaming.workflows.outbox_admin replay <outbox-id> \
  --operator-id '<operator-supplied audit label; verify identity through access logs and the change record>' \
  --reason '<incident/change ticket and reason>'
```

Do not use `relay-once` as an ad-hoc production recovery action. It publishes work and must remain subject to the feature gate, complete handler registry validation, and approved staging change procedure.

## 5. Evidence bundle format

Attach one immutable evidence bundle per candidate run. Include:

- Candidate source SHA and all component image digests.
- Staging account/environment/region and topology diagram or sanitized deployment manifest.
- Redacted non-secret configuration: broker product/version, exchange/queue names, durability, ack/requeue policy, Celery ack/prefetch/concurrency, relay replicas, lease TTLs, retry limits, schedule intervals, DB version/revision, handler factory identifier, storage bucket/prefix identifiers, KMS key alias and role names.
- Operator and reviewer identities; change ticket; UTC start/end timestamps for each injected fault and recovery.
- Raw, redacted broker management events, relay/worker logs, PostgreSQL state snapshots, metrics/alert screenshots, and command outputs.
- Per-scenario PASS/FAIL/BLOCKED decision and explicit evidence pointers.
- Rollback/forward-recovery rehearsal and sign-off.

Hash the evidence bundle and record its SHA-256 in the Issue. Preserve original evidence; corrections should be additive and timestamped.

## 6. Stop conditions

Stop the rehearsal and keep production dispatch disabled if any of the following occurs:

- staging/production boundary is ambiguous;
- candidate images are not pinned to immutable digests or are built from incompatible SHAs;
- a broker acknowledgement/redelivery policy cannot be established;
- duplicate logical Attempts, external side effects, or published Artifacts appear;
- stale lease holders can update authoritative state;
- accepted Jobs disappear or pending age/retry growth is unexplained;
- poison dispatches block healthy work or replay lacks an audit record;
- cancellation allows a new Attempt or side effect after the consumer's authoritative state check;
- secrets/customer data leak into logs, broker messages, metrics or evidence;
- rollback requires deleting outbox/workflow history or changing immutable identities.


## 7. AWS-free acceptance path

A paid AWS account, static AWS credentials, OIDC role, paid managed database, or externally hosted broker is **not required** for the repository-level durable-dispatch fault/recovery rehearsal.

### One-command local execution

Prerequisites: Docker Engine (or Docker Desktop), Docker Compose v2, and Git. The command must be run from a clean committed worktree:

```sh
bash scripts/run_durable_dispatch_acceptance.sh
```

The runner:
- Pulls PostgreSQL 17 and Redis 7 service images and records their local image IDs and registry digests.
- Builds a Python 3.9 acceptance image from the repository's pinned `requirements-integration-py39.txt`.
- Starts isolated, ephemeral PostgreSQL and Redis containers on an internal Docker network. PostgreSQL uses tmpfs; Redis persistence is disabled. No host database/broker ports are published.
- Keeps `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` in the container environment. Tests that need to exercise dispatch explicitly patch the setting only inside their isolated test process.
- Applies the complete Alembic chain, rehearses upgrade → downgrade-to-base → forward-upgrade on a separate empty PostgreSQL database, and checks the final revision.
- Executes the PostgreSQL repository/outbox/relay/admin suites, real Redis/Celery acceptance, independent concurrent PostgreSQL relay claims, and real OS-process worker crash/restart.
- Writes a redacted manifest, per-suite logs, and SHA-256 checksums under `artifacts/durable-dispatch/<run-id>/`.
- Tears down only the uniquely named Compose project and its ephemeral containers/volumes on success, failure, interrupt, or termination. Evidence remains on the host.

The build context explicitly excludes `.env`, `.env.*` except the tracked `.env.example`, Git metadata, local artifacts, and Python caches. Do not remove these exclusions.

### GitHub Actions

- Manual workflow: [Durable dispatch AWS-free acceptance](../../.github/workflows/durable-dispatch-acceptance.yml). Start it from `Actions → Durable dispatch AWS-free acceptance → Run workflow`.
- Relevant pull requests run the same `bash scripts/run_durable_dispatch_acceptance.sh` command as a required member of the `Quality gates` aggregate.
- The CI and local runners use the same Compose definition and Python acceptance runner; this avoids separate test implementations drifting.
- The uploaded artifact contains the exact source SHA, PR head SHA when applicable, tested checkout/merge SHA, run/attempt, Postgres/Redis image IDs and registry digests, acceptance image ID, executed test counts, migration results, timestamps, logs, and explicit non-claims. GitHub artifacts are retained for 14 days; local evidence is retained until the operator removes it.

### Covered AWS-free matrix

The required runner executes each suite in a separate Python process with a 240-second per-suite timeout. It fails if a suite is missing, discovers fewer tests than its configured minimum, skips a test, fails a test, times out, or does not execute every discovered test.

- PostgreSQL repository, outbox, lease expiry/fencing, concurrent independent relay OS processes, and the bounded private Prometheus exporter contract.
- Relay publication after a broker connection outage and recovery to the real Redis broker.
- Relay OS-process termination immediately after real Redis broker acceptance and before PostgreSQL acknowledgement; the recovery relay republishes the same deterministic task ID, both deliveries are consumed, and the Job retains one logical Attempt and one Artifact. A separate lost-ack integration test also covers duplicate publication.
- Real Celery duplicate delivery and idempotent Attempt ownership.
- Cancellation before broker publication, plus cancellation racing immediately after the relay's authoritative check; the broker may receive the raced message, but the consumer must refuse to create an Attempt or Artifact for the cancelled Job.
- Poison dispatch isolation, bounded DEAD state, healthy Job progress, and a durable manual replay event with operator-supplied identity/reason metadata.
- Actual OS worker-process SIGKILL while an Attempt is owned, followed by recovery of the original unacknowledged Redis message after the configured visibility timeout. The test does not publish a replacement message itself.
- Full PostgreSQL migration upgrade/downgrade/forward-upgrade, plus a data-bearing rollback-guard rehearsal proving a CANCELLED outbox row, cancellation event and immutable plan fingerprint survive a refused schema downgrade and subsequent forward upgrade; and the existing durable workflow task/admin contracts.

### Evidence classification and limitations

Every manifest is classified `AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING`. This is real PostgreSQL and Redis/Celery integration evidence on ephemeral containers, not a deployed staging acceptance.

It does **not** prove:
- A separately deployed API/relay/worker topology or immutable deployment component image digests.
- S3 publication, cloud IAM/STS/KMS, workload identity, cloud network policy, or secret-manager access.
- External operator access control, change approval, or operator sign-off.
- Production readiness or exactly-once delivery.

Do not mark any deployed-staging row in the matrix above PASS from CI or local Docker evidence alone. A free-tier hosted PostgreSQL/Redis pair is optional for a persistent synthetic preview, not required for this workflow and not a substitute for the deployed topology evidence.

## 8. Current execution result

**AWS-FREE HARNESS: IMPLEMENTED; FINAL-HEAD EXECUTION PENDING. DEPLOYED STAGING ACCEPTANCE: BLOCKED — NOT RUN.**

The current implementation is tracked by [Issue #239](https://github.com/mojtaba-arvin/video-service/issues/239) and is proposed in [PR #245](https://github.com/mojtaba-arvin/video-service/pull/245), based on the latest `develop` baseline including the current cancellation and outbox-observability changes. It includes a single Compose-backed runner shared by local Docker, a manual GitHub Actions workflow, and a required PR CI job for durable-dispatch-related changes. The earlier draft PR #222 was closed as superseded.

The harness adds real Redis connection-refusal/recovery, relay-process termination after broker acceptance and before DB acknowledgement with stable duplicate task identity, cancellation-before-publish and cancellation-race consumer suppression, poison isolation/audited replay, two independent PostgreSQL relay OS processes, and a stronger worker-loss test that waits for the original unacknowledged Redis message to be redelivered after the visibility timeout. It rehearses both the empty-database migration rollback/forward chain and a data-bearing cancellation-history rollback guard that verifies the outbox state, event and plan fingerprint survive the refused downgrade and forward recovery. The runner is configured to reject skipped or undiscovered tests and refuses to run unless the feature-gate environment is the literal string `false`.

No result for the new final-head harness is claimed until its exact PR-head GitHub Actions run completes. The earlier successful run 46140868840 remains historical CI integration evidence for its own commit only; it is not evidence for the new implementation or deployed staging.

Cancellation hardening is present in the current `develop` source tree, including migration `0016_outbox_cancelled_state`, relay-side cancellation suppression and PostgreSQL state support. PR #210 itself was closed without merge; the behavior is verified by the current source, not by claiming that PR #210 merged.

No separately deployed staging endpoint, deployment/process control plane, external broker administration access, staging database, immutable deployment image evidence, secret-manager access, or named staging operator evidence is available to this execution. Therefore no deployed-topology broker outage, relay/worker kill, multi-replica deployment rehearsal, poison replay on staging, or rollback/forward rehearsal has been performed.

No deployment/image SHA, staging timestamps, non-secret staging configuration, operator identity, or pass result has been invented. Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`. Do not enable production dispatch or close Issue #212 until all deployed-staging gates have immutable evidence and authorized operational approval.
