# Durable dispatch staging acceptance record

- **Historical Issue:** [#212 — verify durable dispatch rollout in staging](https://github.com/mojtaba-arvin/video-service/issues/212) (closed during backlog reconciliation because deployed staging acceptance is an external operator task; this record remains the evidence template, not an open implementation task)
- **AWS-free harness implementation:** [#239 — complete AWS-free durable dispatch acceptance and local fault harness](https://github.com/mojtaba-arvin/video-service/issues/239)
- **Parent:** [#71 — durable Job-to-Celery dispatch](https://github.com/mojtaba-arvin/video-service/issues/71)
- **Initial implementation:** [PR #151](https://github.com/mojtaba-arvin/video-service/pull/151)
- **Merged follow-up implementation:** durable cancellation and typed operations in [PR #316](https://github.com/mojtaba-arvin/video-service/pull/316), correctness fixes in [PR #334](https://github.com/mojtaba-arvin/video-service/pull/334) and [PR #335](https://github.com/mojtaba-arvin/video-service/pull/335), capacity/fair-dispatch implementation in [PR #339](https://github.com/mojtaba-arvin/video-service/pull/339), and authenticated Attempt termination receipts in [PR #422](https://github.com/mojtaba-arvin/video-service/pull/422).
- **Status:** **NOT RUN — no deployed staging acceptance evidence is recorded in this repository**
- **Historical preparation baseline:** `develop` at `41b30f06ca6f716621dbe97c26bf0c2ce4451e4d` ([PR #463](https://github.com/mojtaba-arvin/video-service/pull/463)); the active integration branch is now protected `main`.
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
- Cancellation and publication cannot share one atomic transaction across PostgreSQL and the broker. The consumer must re-check Job state. The merged cancellation implementation in [PR #316](https://github.com/mojtaba-arvin/video-service/pull/316), [PR #334](https://github.com/mojtaba-arvin/video-service/pull/334), and [PR #335](https://github.com/mojtaba-arvin/video-service/pull/335) adds the `CANCELLED` outbox state, relay-side suppression, and a durable cancellation event; the pinned staging candidate must include these changes.
- The deployed workflow feature gate defaults to false. The release runbook explicitly says green CI does not authorize activation.

Relevant implementation references:
- `docs/operations/workflow-outbox-relay.md`
- `docs/operations/durable-vod-release-runbook.md`
- `docs/operations/transactional-outbox-foundation.md`
- `docs/decisions/0017-celery-attempt-lease-worker-integration.md`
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
| Cancellation before dispatch | Cancel a canary Job before its outbox row is eligible for publication. Exercise the relay on the deployed candidate including the merged cancellation implementation from PRs #316, #334, and #335. | Job cancellation event, outbox CANCELLED state/event, no broker publication for that intent, and no Attempt or Artifact created. | NOT RUN |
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

A paid AWS account is **not a prerequisite** for the repository-level durable-dispatch integration rehearsal. Use the dedicated manual workflow:

- Workflow: [Durable dispatch AWS-free acceptance](../../.github/workflows/durable-dispatch-acceptance.yml)
- Relevant pull requests also run the `AWS-free durable dispatch acceptance (PostgreSQL + Redis/Celery)` job in the existing required CI workflow. The dedicated workflow can be started manually from `Actions → Durable dispatch AWS-free acceptance → Run workflow`.
- Before merge, select the PR's candidate branch and verify the workflow run's `head_sha` equals the current PR head SHA. After merge, use the target branch only while its head is still the merge commit; if it has advanced, select a branch or tag pinned to the exact merge commit. In every case, verify the workflow run's `head_sha` equals the commit being accepted.
- The runner provisions ephemeral PostgreSQL 17 and Redis 7 service containers. It installs the repository's pinned Python 3.9 integration requirements, applies Alembic migrations, and runs the existing repository/outbox/relay/admin tests, real Redis/Celery duplicate/retry tests, and real OS-process worker-kill/recovery test.
- The workflow uses no AWS account, AWS credentials, OIDC role, paid hosted database, Neon, Upstash, or Render service. Its environment explicitly keeps `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`; test-only code may explicitly patch the in-process setting inside an isolated test fixture. It cannot change a production or separately deployed staging flag.
- A redacted evidence artifact includes the exact commit, workflow run/attempt, ephemeral service versions, executed scope and explicit non-claims. Retain the artifact with the Issue's acceptance record.

### What this path proves — and what it does not

This is **AWS-free, PostgreSQL-backed and real-broker integration evidence**, not a deployed staging acceptance. It can verify database-backed outbox behavior, lease/fencing, bounded retry/dead-letter behavior, Redis broker acceptance/duplicate delivery, Celery consumer idempotency, and process-kill recovery within the ephemeral runner.

It does **not** prove a separately deployed API/relay/worker topology, immutable production image digests, real S3 publication, AWS IAM/STS/KMS/workload identity, cloud network policy, external operator access controls, or operator sign-off. The artifact manifest records these exclusions explicitly. Do not mark the staging matrix above PASS from this workflow alone.

### Shared Docker Compose runner (local, PR CI and manual workflow)

The manual `workflow_dispatch` workflow and the required PR acceptance job now execute the same command as a local operator:

```sh
bash scripts/run_durable_dispatch_acceptance.sh
```

Prerequisites are Docker Engine (or Docker Desktop), Docker Compose v2, and Git. The command requires a clean committed worktree. It does not require an AWS account, static AWS credentials, OIDC, a paid managed database, or an externally hosted broker.

The runner:
- Pulls immutable PostgreSQL and Redis service images by digest: `postgres@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73` and `redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe`.
- Builds a Python 3.9 acceptance image from `requirements-integration-py39.txt`. Its resulting image ID is captured; `python:3.9-slim-bookworm` remains a mutable build-base tag and is explicitly distinguishable from the immutable Postgres/Redis service digests.
- Starts PostgreSQL and Redis with an internal-only Compose network, no published host ports, PostgreSQL tmpfs, and Redis persistence disabled. The uniquely named Compose project is removed on success, failure, interrupt, or termination.
- Excludes local `.env` and `.env.*` files, Git metadata, Python caches, and local evidence from the Docker build context; only the tracked safe `.env.example` is allowed.
- Keeps `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` in the Compose environment. Test-only overrides are process-local and do not change the environment or production configuration.
- Applies migrations, rehearses an empty-database upgrade → downgrade-to-base → forward-upgrade, and separately creates a real CANCELLED outbox row to prove a destructive downgrade is refused while the cancellation event, outbox state, and immutable plan fingerprint survive a forward upgrade.
- Runs PostgreSQL repository/outbox/relay/admin/metrics tests, two independent relay OS processes, real Redis/Celery fault tests, and worker-process kill/redelivery tests.
- Executes every test suite in its own Python process with a 240-second timeout. Missing suites, insufficient discovery, skipped tests, test failures, timeouts, and migration failures fail the runner.
- Writes a redacted manifest, per-suite logs, and SHA-256 checksums under `artifacts/durable-dispatch/<run-id>/`. The manifest records source/checkout/PR SHAs, run/attempt, timestamps, image IDs/digests, migration and test counts, and non-claims. GitHub's uploaded-artifact digest is separate repository metadata; `SHA256SUMS` covers the manifest and evidence files without a self-referential artifact hash.

The required PR job and manual workflow both call this script; they do not maintain a second test implementation or start duplicate pull-request triggers. GitHub artifacts are retained for 14 days.

#### AWS-free fault matrix

- Real TCP connection refusal to an unavailable broker endpoint, bounded outbox retry, and successful publication after switching back to the real Redis broker.
- Relay OS-process exit immediately after Redis accepts a dispatch and before PostgreSQL acknowledgement; recovery republishes the same deterministic task ID. Both deliveries are consumed and the Job retains one logical Attempt and one Artifact.
- Cancellation before broker publication, plus cancellation racing immediately after the relay's authoritative check; the consumer must suppress Attempt and Artifact creation.
- Poison dispatch reaches DEAD without blocking a healthy Job; operator-attributed manual replay records its reason and is published.
- Two independent PostgreSQL relay OS processes claim disjoint outbox rows; lease fencing prevents a stale owner from acknowledging a reclaimed row.
- Worker OS-process termination after Attempt claim; the original unacknowledged Redis message is redelivered after the visibility timeout without the test injecting a replacement task.
- Bounded private outbox metrics exporter, pending/dead/lease observations, and full migration rollback/forward safety checks.

Every resulting artifact is classified `AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING`. These tests provide real SQL and Redis/Celery integration evidence, not proof of a separately deployed API/relay/worker topology, cloud IAM/STS/KMS/S3/workload identity, external operator access controls, or production readiness. Do not mark the deployed staging matrix above PASS from CI or local Docker evidence alone.

### Optional persistent staging without AWS

If a persistent externally reachable preview is later required, evaluate a free PostgreSQL/Redis provider only for non-sensitive synthetic data and verify its current terms and limits before use. Neon currently advertises 1 GB storage and 100 CU-hours per project/month on its Free plan; Upstash Redis currently advertises 250 MB, 500K commands and 10 GB monthly bandwidth. These quotas and provider policies can change. They are optional and are not dependencies of the acceptance workflow.

Do not use Render Free Postgres or Key Value as the durability evidence source: its free Postgres expires after 30 days and free Key Value is in-memory and may lose data on restart. A free-tier hosted Redis/Postgres pair also does not replace the real deployment topology or operator evidence required by the staging matrix.

For reproducible local execution, the same integration tests can be run with Docker Engine and local PostgreSQL/Redis containers using the environment variables and commands in `.github/workflows/durable-dispatch-acceptance.yml`. Do not expose local databases/brokers publicly; use synthetic data and isolated networks.


## 8. Latest recorded AWS-free execution result (2026-12-02)

**AWS-FREE EPHEMERAL INTEGRATION: PASSED. DEPLOYED STAGING ACCEPTANCE: BLOCKED — NOT RUN.**

The dedicated [Durable dispatch AWS-free acceptance workflow](../../.github/workflows/durable-dispatch-acceptance.yml)
completed on `develop` commit
[`c1d36d404931e8c30b12a5ab66dca8ea180a8dc2`](https://github.com/mojtaba-arvin/video-service/commit/c1d36d404931e8c30b12a5ab66dca8ea180a8dc2):

- Workflow run: [46963570941](https://github.com/mojtaba-arvin/video-service/actions/runs/46963570941)
- Job: Docker Compose PostgreSQL + Redis/Celery fault-recovery integration — **success**
- Evidence artifact: `durable-dispatch-acceptance-46963570941-1` (artifact ID `15651961002`)
- Artifact manifest SHA/source commit: `c1d36d404931e8c30b12a5ab66dca8ea180a8dc2`
- Python lanes: 3.9 and 3.12; 10 test suites per lane; 0 failed commands, 0 failed suites, 0 test errors.
- Both lanes passed migration upgrade/current, empty-database upgrade → downgrade → forward-upgrade, and the expected refusal to downgrade away a persisted CANCELLED outbox state.
- The real PostgreSQL repository, Redis/Celery duplicate/retry, relay/cancellation, outbox metrics exporter, operator replay, and OS-process worker-recovery suites passed.
- Manifest classification: `AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING`
- `aws_account_required=false`, `aws_credentials_used=false`, `feature_gate_environment=false`.

This is stronger repository integration evidence than a test-double-only run, but it is not deployed staging. The manifest explicitly does not prove a deployed staging/production topology, AWS IAM/STS/KMS/S3 or workload identity, external operator approval, exactly-once delivery, or production readiness.

No separately deployed staging endpoint, deployment/process control plane, external broker administration access, staging database, immutable deployment component image evidence, secret-manager access, or named staging operator evidence is available. Therefore no deployed-topology broker outage, relay/worker kill, multi-replica deployment rehearsal, poison replay on staging, or deployment rollback/forward rehearsal has been performed.

No deployment/image SHA, staging timestamps, non-secret staging configuration, operator identity, or pass result has been invented. Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`. Issue #212 is already closed as non-repository deployment acceptance; that closure is not a PASS and does not authorize activation. Do not enable production dispatch until all deployed-staging gates have immutable evidence and authorized operational approval.


## 9. Latest recorded AWS-free execution result (2026-12-25)

**AWS-FREE EPHEMERAL INTEGRATION: PASSED. DEPLOYED STAGING ACCEPTANCE: BLOCKED — NOT RUN.**

The dedicated [Durable dispatch AWS-free acceptance workflow](../../.github/workflows/durable-dispatch-acceptance.yml) was dispatched through Gateway and completed successfully on exact source and checkout SHA
[`be9fd5cedeeee6d57df2b450526f2c5f5ebae777`](https://github.com/mojtaba-arvin/video-service/commit/be9fd5cedeeee6d57df2b450526f2c5f5ebae777):

- Workflow run: [51789084717](https://github.com/mojtaba-arvin/video-service/actions/runs/51789084717)
- Exact-head PR CI: [run 51788990938](https://github.com/mojtaba-arvin/video-service/actions/runs/51788990938) — all required checks passed.
- Job: Docker Compose PostgreSQL + Redis/Celery fault-recovery — **success**
- Evidence artifact: `durable-dispatch-acceptance-51789084717-1` (artifact ID `17850476245`)
- Artifact `SHA256SUMS` verification: every listed evidence-file checksum matched.
- Python lanes: 3.9 and 3.12; 10 suites per lane; 0 failed commands, 0 failed suites, 0 test errors and 0 skipped tests in the acceptance suites.
- The real worker-process recovery suite ran 2 tests in each lane. The added case launched a real FFmpeg child process, waited until FFmpeg reported processing a frame, killed the Celery worker, terminated the child process, recorded an Attempt-bound supervisor receipt, and verified the original broker delivery completed through a replacement worker.
- Recorded FFmpeg binary: `ffmpeg version 5.1.9-0+deb12u1`.
- Both lanes passed migration upgrade/current, empty-database upgrade → downgrade → forward-upgrade, and the expected refusal to downgrade away persisted CANCELLED outbox history.
- The real PostgreSQL repository, outbox lease/fencing, relay/cancellation, operator replay, bounded metrics exporter, Redis/Celery duplicate/retry, durable task contract, and OS-process worker-recovery suites passed.
- Manifest classification: `AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING`
- `aws_account_required=false`, `aws_credentials_used=false`, `feature_gate_environment=false`.

The FFmpeg child-process case uses an acceptance-only test handler that launches the real FFmpeg binary; it does not claim that the production transcode handler, kernel cgroup-v2 supervisor, or a deployed FFmpeg worker topology has been accepted. The evidence also does not prove a separately deployed staging topology, cloud IAM/STS/KMS/S3 workload identity, external operator access controls, callback receiver behavior in a deployed environment, exactly-once delivery, or production readiness.

Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`. The deployed staging matrix above remains NOT RUN until a real non-production topology, immutable component image digests, workload identity/storage configuration, operator access, alert receiver and signed evidence bundle are available.


Historical umbrella readiness tracking: [Issue #238](https://github.com/mojtaba-arvin/video-service/issues/238) (closed during backlog reconciliation; closure does not satisfy deployed acceptance).


## 10. Repository-level timeout/completion boundary regression (2026-12-26)

PR [#676](https://github.com/mojtaba-arvin/video-service/pull/676) adds a deterministic process-supervisor boundary test for the timeout/completion race tracked by [Issue #630](https://github.com/mojtaba-arvin/video-service/issues/630):

- A deterministic fake process models child completion immediately before its configured deadline (100.999 against a 101.0 deadline).
- The fake `communicate()` returns the successful result after the caller's observed clock has crossed the deadline (101.001).
- A completed process result remains successful; it is not retroactively converted into `TimeoutExpired` merely because the caller resumed late.
- The existing process-tree deadline test continues to verify the opposite case: a child that has not completed by the deadline is terminated with its descendants and raises `TimeoutExpired`.

This is deterministic repository-level process-supervisor coverage, not deployed-host or staging acceptance. Exact-head PR checks [#51842060062](https://github.com/mojtaba-arvin/video-service/actions/runs/51842060062) passed Python 3.9/3.12 regression, PostgreSQL durable-workflow/outbox/executor/artifact tests, synthetic JIT CMAF benchmark, documentation links, branch/commit policy and Quality gates. PR #676 merged at `a23b33bc54b25e8527cf84a68a213791e0d62883`; post-merge `main` run [#51842488168](https://github.com/mojtaba-arvin/video-service/actions/runs/51842488168) passed Python 3.9/3.12 regression and gRPC→Celery→FFmpeg→storage, PostgreSQL durable workflow, real Redis/Celery recovery, OS-process worker restart, S3/KMS contracts, cgroup-v2, production container build, synthetic benchmark and documentation checks. Full AWS-free fault-injection acceptance passed separately in [#51835209557](https://github.com/mojtaba-arvin/video-service/actions/runs/51835209557) and [#51835514778](https://github.com/mojtaba-arvin/video-service/actions/runs/51835514778); the AWS-free lane was path-skipped on PR #676 because it changed only tests and documentation. The deployed staging matrix above remains NOT RUN, and `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` remains required.
