# Layer 1 — GitHub Actions performance engineering

Load this reference after the target workflow graph and recent run evidence have been inspected. This is a decision procedure, not a fixed YAML recipe.

## 1. Diagnose the actual bottleneck

For representative successful and failed runs, capture:
- run creation to first job start (queue time);
- each job's start/end and duration;
- each step's duration and conclusion;
- critical-path duration from validation start to required aggregate gate;
- total runner-minutes (sum of job durations), job count, matrix fan-out, retries, and cancelled/superseded work;
- runner OS/architecture/size, cold/warm cache state, artifact transfer time, and external service wait.

Classify the bottleneck before editing:
- **Queue-bound:** jobs wait for runners; workflow changes alone may not improve wall time.
- **Critical-path-bound:** long serial dependencies or one slow job dominate completion.
- **Setup-bound:** checkout, tool installation, dependency resolution, repeated service startup, or container pulls dominate.
- **Compute-bound:** compile, test, lint, packaging, or image build dominates.
- **Coordination-bound:** repeated workflows, duplicate builds, artifact transfers, or unnecessary fan-out dominate.

Do not infer that a larger runner helps a queue-bound workflow. Do not treat lower runner-minutes as proof of lower developer wait time.

## 2. Improve the dependency graph

- Draw the `needs` DAG and identify independent work that can safely start together.
- Remove only dependencies that are not real prerequisites; preserve data/artifact dependencies and gate semantics.
- Move common setup into a reusable action only when it reduces duplication without adding a serial bottleneck.
- Avoid repeated checkout/setup/install/service startup across jobs when a safe immutable artifact or cache handoff is cheaper.
- Keep fast policy, metadata, and classifier work separate from expensive product suites, while retaining the stable required aggregate check.
- Keep the aggregate gate explicitly dependent on and evaluating every required result. A classifier success is not proof that product tests passed.

## 3. Runner selection and capacity

Choose runner size/type from measured CPU, memory, disk, architecture, and queue evidence:
- Start with the repository's existing supported runner class.
- Consider a larger runner only when CPU/memory/disk saturation is observed and the critical-path gain is expected to exceed queue/cost impact.
- Consider self-hosted runners only when the owner can operate patching, isolation, ephemeral cleanup, capacity, network boundaries, and credential hygiene.
- Treat hosted third-party runners and paid acceleration as optional alternatives; document cost, data exposure, availability, and vendor dependency.
- Preserve required OS/architecture/platform coverage. Reduce matrix duplication only when compatibility requirements are unchanged.
- Compare equivalent runner classes and cache states; record queue time separately from execution.

## 4. Duration-aware test sharding

Use sharding when one suite is a material critical-path bottleneck and can be partitioned safely.

1. Prefer test-runner-native sharding or a deterministic repository-owned planner.
2. Use recent per-test/per-file durations where available; fall back to deterministic count-based partitioning when duration history is missing or stale.
3. Balance estimated shard durations, not merely test counts. Record the source, age, and fallback used for timing data.
4. Make assignment deterministic for the same test inventory, timing snapshot, and shard count. Ensure every discovered test belongs to exactly one shard unless explicit replication is part of the test contract.
5. Preserve isolation: shards must not race on shared mutable databases, ports, files, accounts, or external resources.
6. Retry only failed shards where the runner/platform permits; do not rerun successful shards merely to recover one failure.
7. Merge coverage and test reports from all successful shards using the project's supported format. A partial report must not be presented as complete coverage.
8. Surface flaky tests separately. Retries may aid diagnosis but must not silently turn an unstable test into a reliable pass or hide the first failure.
9. Keep the aggregate gate aware of missing, cancelled, failed, and intentionally skipped shards.

If the suite cannot be isolated or its test inventory cannot be enumerated reliably, do not shard it. Keep the existing suite intact and optimize setup or critical-path scheduling instead.

## 5. Artifact and cross-workflow reuse

- Identify one producer for each expensive artifact and the complete transitive input closure that changes its bytes.
- Build once, publish/store the immutable artifact, and pass a digest or immutable artifact identity to consumers.
- Downstream jobs must validate/promote the exact artifact, not rebuild from a moving branch or resolve a mutable `latest` tag.
- Separate ordinary PR validation from protected post-merge publication/deployment.
- Do not trigger a producer for unrelated/docs/workflow-only changes unless those files affect the artifact bytes or producer contract.
- Validate the producer/consumer boundary independently; a green PR suite does not prove a published artifact is correct.

## 6. Duplicate-work controls

- Compare same-SHA `push` and `pull_request` runs and remove redundant feature-branch execution only when the remaining path provides equivalent coverage and status-check semantics.
- Scope concurrency groups to the logical PR/ref/workflow. Avoid a global key that cancels unrelated work.
- Cancel obsolete idempotent validation when a newer commit supersedes it.
- Exempt release, publish, deployment, migration, and other non-idempotent jobs unless an explicit safe cancellation/locking design exists.
- Avoid retry loops that repeat successful expensive work.

## 7. Acceptance

A layer-1 change is accepted only when:
- the expected job DAG and selection matrix are documented;
- stable required check names and aggregate result semantics are preserved;
- queue, critical-path, runner-minute, job/step, cache, and duplicate-work metrics are recorded;
- exact candidate-SHA runs prove the selected jobs and gate behavior;
- supported platform coverage and release/deploy isolation are unchanged;
- the comparable performance impact is measured or explicitly unmeasured.
