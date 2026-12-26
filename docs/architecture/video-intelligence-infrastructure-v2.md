# Engineering Decision Document (v2)
## Video Intelligence Infrastructure — Boundary Contract with `video-service`

**Document status:** Decision-ready. The boundary between the two systems is closed.
**Audience:** Project owner, maintainers of `video-service`, maintainers of the Analysis Engine.
**Purpose:** This document supersedes earlier ambiguous interpretations of the boundary. It identifies mandatory changes in each system and the work that belongs to each repository.

## 0. Anti-misinterpretation statement

**This decision requires changes to `mojtaba-arvin/video-service`. They are mandatory. The primary deliverable is Issue [#613 — Versioned Transcode Provider Adapter Contract](https://github.com/mojtaba-arvin/video-service/issues/613).**

**This decision also requires a separate greenfield Video Intelligence Analysis Engine in its own repository.** The Engine repository is not established by this document or by the existence of this specification; until a live repository is created, refer to it as the separate Analysis Engine and do not invent a repository URL or imply that it already exists.

These are two different systems. Neither replaces the other:

- In `video-service`, implement #613: the versioned gRPC Transcode Provider contract and provider-side adapter. Nothing else in this document is Analysis Engine implementation work for this repository.
- In the Analysis Engine repository, build the Analysis Engine and consume the contract published by `video-service`. Do not modify the provider's internals.

**Forbidden misreading:** “The Analysis Engine is separate, so no changes are needed in `video-service`.” This is false. The Engine needs a provider contract; #613 creates that integration surface. Without #613, the Engine has no `video-service` transcode provider to call.

## 1. Two systems, one contract

### 1.1 System ownership

| System | Repository | Responsibility | Phase |
|---|---|---|---|
| Transcode Provider | `mojtaba-arvin/video-service` | Performs supported transcoding/preprocessing and exposes a versioned gRPC Transcode Provider contract. | Existing system; **requires #613** |
| Video Intelligence Analysis Engine | Separate new repository (not yet established) | ASR, OCR, visual detection, embeddings, schema-based extraction, retrieval, Evidence, cost accounting and orchestration. | Greenfield build |

### 1.2 The single integration point

```
Analysis Engine ──gRPC──▶ Versioned Transcode Provider Contract ──▶ video-service
```

- The Analysis Engine calls the published contract.
- `video-service` implements the contract and maps it to its existing provider execution path.
- Nothing else crosses the boundary: no shared database, queue, codebase, internal Python package, or direct Celery/FFmpeg invocation.

### 1.3 Why this boundary is mandatory

- `video-service` has an existing VOD workload and must preserve its provider behavior.
- The Analysis Engine has a distinct GPU/ML failure and cost profile and must evolve independently.
- The versioned contract enables independent release and compatibility management.

This is not “do not touch video-service.” It is “change video-service through one controlled, versioned provider interface.”

## 2. Required changes in `mojtaba-arvin/video-service`

### 2.1 Mandatory work: Issue #613

Issue #613 is the **only provider-side execution work required by this boundary decision**. It must remain open and actionable until its acceptance criteria are met.

Required metadata:
- `priority:p1`
- `status:ready`
- API, gRPC, security and tenancy area labels
- Provider Contract and Provider Adapter scope labels
- Compatibility and Reliability quality labels
- Milestone **M2 — Transcode Provider Adapter Contract**

Do not interpret the separate Engine as a reason to defer or remove #613.

### 2.2 Minimum versioned gRPC contract

The exact protobuf shape is decided during #613 implementation, but the contract must be versioned, externally callable and provider-neutral. Its minimum operation set is:

1. **Submit** — accept an input object reference (S3 URI or equivalent, never raw bytes), output profile specification, caller-supplied idempotency key and tenant identifier; callback/webhook target and estimated resource budget are optional.
2. **Status** — return the durable job state scoped to the requesting tenant.
3. **Watch** — optional server-streaming operation for callers preferring push over polling. Status polling remains supported and is sufficient for the minimum contract.
4. **Cancel** — cancel a queued/running job; repeated cancellation is idempotent.

The service definition must declare its version (for example `video_service.provider.v1`). Breaking changes require a new version.

### 2.3 Request and response semantics

The contract must define:
- Input object reference; raw media bytes are not sent through the RPC.
- Output profile: codec (`av1`, `hevc`, `h264`), resolution, bitrate and packaging format (`hls`, `dash`, `cmaf`). The provider advertises only profiles/capabilities verified in its implementation and tests; unsupported values are rejected explicitly.
- Caller-supplied idempotency key; repeated submission with the same tenant/key must not create duplicate work.
- Tenant identifier and authenticated tenant ownership.
- Optional callback/webhook target with explicit validation and delivery semantics.
- Optional caller-declared CPU/memory resource ceiling, with explicit behavior where the provider cannot honor it.
- Stable provider job ID, timestamps, status, structured error, and output artifact references.

### 2.4 Asynchronous durable job lifecycle

- Submit returns a stable `job_id` without waiting for media processing to finish.
- Status exposes `QUEUED`, `RUNNING`, `COMPLETED`, `FAILED`, or `CANCELLED` (with documented mapping to actual provider states).
- Watch is optional in v1; if implemented, document and test event ordering, reconnect behavior and terminal-state delivery. Status polling remains the required baseline.
- Job state and published artifacts survive caller restarts. The Analysis Engine treats the provider job as a durable external operation.

### 2.5 Tenant isolation and authorization

The contract and adapter must:
- Authenticate and authorize tenant context on every operation.
- Scope job lookup, status, cancellation, outputs, and callback configuration to the owning tenant.
- Reject cross-tenant status queries and cancellation attempts without leaking job existence or artifact references.
- Enforce per-tenant rate limits and quotas. If the current provider has no adequate mechanism, implement provider-owned controls as part of #613; this is not an optional or deferred capability.
- Validate object references and callback targets against the provider's security policy.

### 2.6 Machine-classifiable errors

At minimum, expose stable error codes and retryability semantics for:
- `INVALID_INPUT` — malformed request, unsupported profile or missing required field.
- `RESOURCE_EXCEEDED` — declared or enforced resource budget exceeded.
- `PROVIDER_UNAVAILABLE` — provider capacity/dependency unavailable; retry guidance is explicit.
- `NOT_FOUND` — job does not exist for this tenant.
- `CANCELLED` — job was cancelled by caller or provider policy.

Internal exceptions must not leak implementation details. Error mapping must be deterministic and tested.

### 2.7 Compatibility policy

Publish in the repository:
- Versioning scheme and breaking-change rules.
- Backward-compatibility window for previously published versions.
- Deprecation and caller-notification policy.
- Capability-discovery behavior and the rule that unsupported codecs/profiles/packaging modes are rejected explicitly.

### 2.8 Provider Adapter implementation

The adapter is implemented inside `video-service`. It must:
- Translate contract requests into the existing Celery + FFmpeg/domain-service execution path.
- Translate provider job state and terminal outcomes into contract responses/events.
- Enforce idempotency, tenant authorization, status and cancellation semantics.
- Publish validated artifact references and support safe readback.
- Preserve existing VOD API/RPC behavior for current callers.
- Avoid duplicating business logic or introducing a parallel execution path.

The Analysis Engine knows only the published contract, never Celery, FFmpeg commands, provider database schemas, Redis keys, or internal Python packages.

### 2.9 Explicit non-goals for #613

#613 does not add Temporal, ASR, OCR, VLM inference, EmbeddingGemma 2, Qdrant, AnalysisRun/Artifact/Evidence storage, Analysis Engine GPU scheduling, or Analysis Engine cost/SLO accounting to `video-service`. It does not migrate the provider's Celery runtime or change existing VOD APIs except for the additive provider contract needed by the adapter. This is the scope boundary of #613, not a cancellation of the separate post-v0.2.1 provider-runtime migration identified by #679; that later provider-owned work is governed by [Provider Runtime Migration Plan](provider-runtime-migration.md) and must not absorb Analysis Engine responsibilities.

### 2.10 Bootstrap Issue #617

Issue #617 is a machine-generated `bootstrap:state` record. Never edit it manually and never treat it as evidence that no execution work remains. The execution work is #613.

### 2.11 Provider milestone boundary

| Milestone | State | Meaning |
|---|---|---|
| M1 — Operational VOD | Closed | Existing provider baseline; preserve its behavior. |
| M2 — Transcode Provider Adapter Contract | **Active** | #613; mandatory provider-side integration work. |
| M3 — Cost & QoE Evidence | Closed | Historical/deferred research, not a substitute for #613. |
| M4 — Delivery Extensions | Closed | Deferred Edge/JIT extensions; not a provider boundary prerequisite. |

M2 is the only active provider milestone required by this architecture. Closing M1, M3 or M4 does not complete #613.

## 3. Analysis Engine responsibilities — separate repository

Nothing in this section is implementation work for `video-service`.

### 3.1 Engine purpose

The Engine accepts raw video and produces evidence-backed, schema-validated structured data. It is a greenfield, independently deployable system.

### 3.2 Engine components

| Component | Decision |
|---|---|
| Orchestration | Temporal with PostgreSQL persistence; `analysis-control`, `analysis-cpu`, `analysis-gpu` Task Queues; Child Workflows for event windows |
| ASR | faster-whisper large-v3-turbo; vocal separation optional |
| OCR | Dedicated CPU Activity |
| Visual detection | TensorRT + Triton on GPU queue |
| Embedding | EmbeddingGemma 2, shared 768-dimensional multimodal space |
| Vector retrieval | Qdrant with tiered multitenancy and on-disk int8 quantization |
| Resource isolation | cgroup v2 via `systemd-run --scope` per process group |
| Data model | Polymorphic `Artifact`: TranscriptSegment, VisualEntity, TemporalEvent, AudioEvent, ClassificationLabel, SpatialCue and Evidence |
| Observability | OTel, server-side QoE proxies, per-Artifact cost record and three SLO alerts |
| Phase 1 GPU target | 1× RTX 4090 + 1× RTX 3060; Spot capacity mandatory |

### 3.3 Provider call path

The Engine calls `video-service` only from its TranscodeActivity, and only through the versioned gRPC contract:

```
AnalysisWorkflow (Temporal)
  └── TranscodeActivity
        ├── SubmitTranscode
        ├── GetTranscodeStatus (poll) or WatchTranscode (stream)
        ├── CancelTranscode when required
        └── consume completed output URI
  └── Probe / ASR / OCR / Visual Activities
```

The P0/P1 raw-input analysis path can proceed without transcoding. The provider contract becomes a required dependency for the preprocessing/transcoded-input work in P2 and for the cross-product integrations in P5. When the Engine invokes `video-service`, the contract is the only allowed path.

### 3.4 Engine non-responsibilities

The Engine does not implement its own transcode provider, call FFmpeg directly for provider transcoding, access the provider PostgreSQL database, share Celery queues, or modify provider internals. It owns its own Temporal state, data model, Evidence, retrieval and cost records.

## 4. Integration contract

| Question | Decision |
|---|---|
| Contract owner | `video-service`, Issue #613 |
| Contract consumer | Separate Video Intelligence Analysis Engine |
| Published artifact | Versioned gRPC service definition, schemas, capability registry and compatibility policy |
| Contract changes | New version for breaking changes; previous version remains callable for the published compatibility window |
| If #613 is incomplete | The Engine cannot call `video-service` for the transcode step; no direct FFmpeg/internal-path workaround is permitted |

The minimum contract requires Submit, Status and Cancel; Watch is optional. The contract also defines tenant-scoped job identity, idempotency, output references, structured errors, and compatibility/deprecation rules. It excludes analysis operations, embeddings, retrieval, schema extraction, Engine cost attribution and Temporal workflow identifiers.

## 5. Repository assignment matrix

| Work item | Owner | Status |
|---|---|---|
| #613 — Versioned Transcode Provider Adapter Contract | `video-service` | **Required; active M2** |
| #617 — Bootstrap pending-work state | `video-service` | Machine-generated; do not edit |
| Temporal + PostgreSQL persistence and three queues | Analysis Engine | Greenfield P0 |
| faster-whisper ASR and OCR Activities | Analysis Engine | P0–P1 |
| TensorRT visual detection and schema extraction | Analysis Engine | P2 |
| EmbeddingGemma 2 + Qdrant | Analysis Engine | P3 |
| cgroup v2 isolation and polymorphic Artifact/Evidence | Analysis Engine | P0–P1 |
| Cost records, OTel and SLO alerts | Analysis Engine | P4 |
| GPU fleet procurement | Analysis Engine owner | Owner decision |
| AV1 encoding strategy for Engine processing | Analysis Engine | P2+; not a provider capability claim |

## 6. Cross-repository execution order

### 6.1 Track 1 — `video-service` / #613

| Step | Deliverable | Gate |
|---|---|---|
| T1.1 | Versioned gRPC `TranscodeProvider` service with Submit, Status and Cancel; optional Watch | Versioned contract reviewed and merged |
| T1.2 | Request/response schemas: input URI, output profiles, idempotency key, tenant ID, optional callback/resource budget | Schema and validation tests pass |
| T1.3 | Stable error taxonomy and retryability mapping | Every required error code has deterministic tests |
| T1.4 | Tenant ownership/isolation, quotas and rate limits | Cross-tenant and quota tests pass |
| T1.5 | Provider Adapter over existing domain/Celery/FFmpeg path | Contract submission creates an existing provider job and returns a stable ID |
| T1.6 | Compatibility statement and capability matrix | Version, compatibility window and deprecation policy published |
| T1.7 | Analysis Engine smoke test | Minimal Engine caller submits a job and receives a completed output reference through the published contract |

Track 1 completes when #613 is closed after all repository-owned acceptance and the Engine smoke-test gate are evidenced. A fake consumer is useful for deterministic provider tests but is not a substitute for the T1.7 Engine caller.

### 6.2 Track 2 — separate Analysis Engine

| Phase | Weeks | Deliverable | Gate |
|---|---|---|---|
| P0 | 1–2 | Temporal + PostgreSQL; three queues; `systemd-run` wrapper; standalone faster-whisper Activity on RTX 4090 | Five-minute audio transcribed; Worker kill resumes from checkpoint |
| P1 | 3–4 | ASR + OCR vertical slice; TranscriptSegment + TextArtifact; Evidence per artifact | Five-minute video ASR + OCR complete; every text traceable to a frame |
| P2 | 5–6 | TensorRT detection Activity; structured extraction; Schema validation; `unknown`/`not_observable` semantics | Evidence or explicit unknown; invalid Schema returns structured error |
| P3 | 7–8 | Qdrant + EmbeddingGemma 2; hybrid search; Collection management | Search returns timestamp and evidence frame |
| P4 | 9–10 | Per-Artifact cost records; OTel metrics; three SLO alerts | SLOs triggered and handled in staging |
| P5 | 11–12 | #613 integration; Learning Mentor, Catalog Builder and Persian Short Video | End-to-end analysis; schema-conforming output and traceable Evidence |

### 6.3 Dependency ordering

Track 1 and Track 2 can proceed in parallel for the first four weeks. P0 and P1 process raw input and do not require the provider contract.

P2 begins to require #613 for Catalog Builder's preprocessed/transcoded visual-detection inputs. By the start of week 5, the provider adapter must at least be implemented and callable (T1.5). If #613 slips, ASR/OCR/embedding work may continue, but the affected visual preprocessing integration is blocked.

P5 requires the complete #613 contract and the T1.7 smoke test. This is a real cross-repository dependency, not an owner-approval or production-deployment assumption.

## 7. Final statement

Both systems are mandatory and independently owned.

- In `mojtaba-arvin/video-service`, implement **#613**. It is the only provider-side execution work required by this boundary decision and remains active in M2. Do not infer that separation removes provider work.
- In the separate Analysis Engine repository, build Temporal orchestration, ASR, OCR, visual detection, embeddings, Qdrant, cgroup v2 isolation, Artifact/Evidence, cost records and SLOs. Its repository is not claimed to exist until verified.
- The single integration boundary is the versioned gRPC Transcode Provider contract: `video-service` implements it; the Analysis Engine consumes it; no internal provider interface crosses the boundary.

The prohibited conclusion is: “Because the two systems are separate, no changes are needed in `video-service`.” It is incorrect. **#613 is mandatory and is the deliverable that makes the provider boundary real.**
