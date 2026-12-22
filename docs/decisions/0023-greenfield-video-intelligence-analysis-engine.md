# ADR 0023: Greenfield Video Intelligence Analysis Engine and Transcode Provider boundary

- **Status:** Accepted architecture and execution decision; external performance claims require qualification
- **Date:** 2026-12-23
- **Decision owner:** Project maintainer
- **Scope:** Product boundary between the greenfield Video Intelligence Analysis Engine and this repository's existing VOD/transcoding service
- **Source of truth:** [Video Intelligence Infrastructure — Build-from-Scratch Architecture](../architecture/video-intelligence-infrastructure.md) (maintainer-supplied, 2026-12-22)
- **Authority:** This ADR is subordinate to the complete source document. It records only the boundary between the greenfield Analysis Engine and this repository; it must not summarize away or modify the source document's seven commitments, 13-consumer target, five consumption patterns, mandatory data model, or P0–P5 sequence.

## 1. Decision

Build the Video Intelligence Analysis Engine as a **greenfield, independently deployable system**. It accepts raw video and produces schema-validated, evidence-backed structured data. It is not a migration or rewrite of this repository.

This repository, `mojtaba-arvin/video-service`, remains an independently operated **VOD and Transcode Provider**. When the Analysis Engine needs preprocessing, packaging, or a supported media transformation, it integrates through a narrow, versioned **Transcode Provider Adapter** over the public gRPC boundary. The Analysis Engine must not depend on this repository's Celery tasks, PostgreSQL schema, Redis keys, internal Python packages, FFmpeg command construction, or deployment topology.

The Analysis Engine does not make transcoding a Phase 1 responsibility. Its core path is analysis. Preprocessing is optional and delegated to a provider adapter, including this service where its declared capabilities fit.

This ADR governs the architectural boundary and the target Analysis Engine design. It does **not** assert that the Analysis Engine, its infrastructure, or its performance targets have been implemented or production-qualified in this repository.

## 2. Architectural commitments for the greenfield Analysis Engine

The following seven choices are the accepted target architecture. Their implementation belongs to the Analysis Engine project, not to this repository's existing runtime.

| # | Commitment | Decision |
|---|---|---|
| 1 | Durable execution | Temporal with PostgreSQL persistence; separate control, CPU-analysis, and GPU-analysis task queues; Child Workflows for runtime-sized event windows. |
| 2 | GPU economics | Initial target pool: RTX 4090 for batch ASR and RTX 3060 as cost-floor capacity; interruptible Spot capacity is mandatory for resumable batch work. |
| 3 | Resource isolation | cgroup v2 hard boundaries, applied to each FFmpeg/model process group through a scoped systemd unit; remove `cpulimit` and `nice` as resource-isolation mechanisms. |
| 4 | Multimodal embeddings | EmbeddingGemma 2 is the selected unified text/image/video/audio embedding candidate and shared-space design. |
| 5 | Vector retrieval | Qdrant with tiered multitenancy and on-disk scalar INT8 quantization from the initial retrieval slice. |
| 6 | Codec policy | AV1-first target policy; select software `libsvtav1` or hardware `av1_nvenc` by profile constraints, with HEVC/H.264 compatibility fallbacks. |
| 7 | Observability | OpenTelemetry tracing, server-computable quality proxies, SLO alerts, cost attribution per Artifact, and end-to-end Workflow correlation from day one. |

### 2.1 Execution topology

Use one self-hosted Temporal cluster with PostgreSQL persistence and three distinct queues:

- `analysis-control-queue`: Go Workflow Worker; orchestration only; no FFmpeg or model execution.
- `analysis-cpu-queue`: CPU Activities for ASR fallback, OCR and text-side processing/embedding.
- `analysis-gpu-queue`: GPU Activities for visual detection, tracking and batched multimodal/VLM work.

GPU Activity concurrency is computed at worker startup from a VRAM probe and model residency, not hardcoded from CPU core count. Use Child Workflows for operations requiring independent timeout, retry, or failure boundaries, including pre/post event windows.

The selected execution design intentionally differs from a Celery task queue used as the durable workflow state machine. This is a new system boundary; it is not authorization to replace this repository's existing Celery runtime.

### 2.2 Resource and failure contract

Use cgroup v2 hard resource controls for each external process group. The source proposal's initial profile is:

- CPU quota: 80% per scoped process group.
- Memory: 4 GiB on first attempt; allow one controlled retry at 8 GiB after a resource-exceeded outcome.
- Swap: disabled for the scope.
- Tasks/PIDs: maximum 256.
- Hard process timeout: 120 seconds.

Interpret exit outcomes explicitly: success advances the workflow; cgroup OOM records `RESOURCE_EXCEEDED`; timeout records `TIMEOUT`; engine/encoding errors record `ENGINE_ERROR` and are not blindly retried. These values are an initial engineering profile, not universal host-independent constants: qualify them against the actual worker shape and representative workload before production activation.

### 2.3 GPU and model placement

The initial capacity plan is one RTX 4090 plus one RTX 3060. The proposed residency is:

- faster-whisper large-v3-turbo on the 4090 for batch ASR.
- TensorRT detection on the 4090 for visual detection.
- EmbeddingGemma 2 and OCR on the 3060.
- VLM multi-view understanding as offline batch work, not an always-on Phase 1 path.

A100/H100 capacity is deferred until measured VLM throughput justifies its cost. Spot reclamation must be recoverable through durable workflow state and idempotent Activities.

### 2.4 Codec policy

AV1 is the default target, not a universal output guarantee. Select the encoder by explicit profile policy:

1. Compatibility-critical or legacy-device profiles use HEVC or H.264 hardware encoding as appropriate.
2. Strict-latency/live profiles use hardware AV1 when the target hardware supports it.
3. Storage/CDN-cost-sensitive or quality-critical VOD profiles use software AV1.
4. HDR at 4K uses the qualified 10-bit HEVC path until the chosen AV1 hardware path is proven for the target devices.

The Analysis Engine itself does not transcode in Phase 1. Preview/thumbnail encoding and any required preprocessing are delegated to a provider adapter. This repository may serve that role only for capabilities it explicitly advertises and passes the adapter contract tests.

### 2.5 Embedding and retrieval

Use one shared multimodal embedding space as the target design, with EmbeddingGemma 2 selected as the candidate model. Use Qdrant for vector retrieval and PostgreSQL as the authoritative store for Jobs, Outputs, Artifacts and Evidence. Enable tiered tenant placement and on-disk INT8 quantization from the start. Preserve the proposed Matryoshka dimensions (128/256/512/768) as an explicit evaluation/configuration capability, not an assumption that truncation is quality-neutral for every task.

## 3. Artifact and evidence model

The Analysis Engine data model is polymorphic from its first implementation slice. An AnalysisRun may produce:

- `TranscriptSegment`: language, speaker and word-level timing.
- `VisualEntity`: object identity, attributes, tracking identity and multi-view references.
- `TemporalEvent`: event type, confidence and explicit pre/post windows.
- `AudioEvent`: music, silence or sound-effect event with time bounds.
- `ClassificationLabel`: category, safety flag and uncertainty/review state.
- `SpatialCue`: room identity, camera motion and approximate spatial relation.
- `Evidence`: source reference, frame/time, model version and review status.

**Evidence is mandatory.** Every extracted field must carry evidence references or be explicitly represented as `unknown` / `not_observable`. Guessed values are prohibited. Every completed Artifact must also carry a cost record that attributes measured resource consumption and estimated cost to the operation, engine/model and input duration. Missing measurements remain missing; they must never be reported as zero.

## 4. Tenancy, observability and SLOs

- One Temporal cluster serves all consumer products; tenant isolation is enforced at API authorization and the data/retrieval boundary.
- Each consumer product is represented as a tenant in the Qdrant tenancy model; small tenants may share shards and large tenants may be promoted to dedicated shards without a collection migration.
- Correlate Workflow, Activity, worker, GPU, Artifact, Evidence and cost records.
- Record Activity duration, GPU seconds, token usage where applicable, evidence coverage, schema validity and relevant confidence/quality proxies.
- Establish active SLOs for Workflow completion, Activity schedule-to-start latency and GPU queue wait. The source proposal's initial targets are >99% completion, p99 schedule-to-start <10 seconds and p95 GPU queue wait <60 seconds.
- Alert thresholds and numeric targets must be validated against representative production-like load and operational baselines. At least one real alert must be exercised and handled before the Analysis Engine claims its observability exit gate.

## 5. Delivery sequence

The target plan is 12 weeks in three vertical capability slices plus retrieval/operations/integration gates:

| Phase | Weeks | Deliverable | Exit evidence |
|---|---:|---|---|
| P0 — Runtime skeleton | 1–2 | Temporal + PostgreSQL; three queues; cgroup-v2 wrapper; standalone faster-whisper Activity | Five-minute audio transcribes; killing a worker leads to durable recovery; VRAM stays within the qualified safe envelope. |
| P1 — ASR + OCR | 3–4 | ASR, diarization, OCR, TranscriptSegment/TextArtifact and frame Evidence | End-to-end five-minute video; queryable word timestamps; each OCR extraction traces to a frame. |
| P2 — Visual detection + schema extraction | 5–6 | TensorRT detection, typed extraction API, schema validation and explicit unknown semantics | Catalog-style video passes schema validation; every field has Evidence or explicit unknown; invalid schemas return structured errors. |
| P3 — Retrieval | 7–8 | Qdrant, multimodal embeddings, hybrid text/vector/time search and collection management | Search returns timestamp, evidence frame, match type and score. |
| P4 — Cost + observability | 9–10 | Per-Artifact cost records, OTel metrics, SLO alerts and dashboard | AnalysisRun cost is queryable; SLO alerts are triggered and handled in a controlled environment. |
| P5 — First integrations | 11–12 | Learning Mentor, Catalog Builder and Persian Short Video; webhook plus polling fallback | Each consumer completes a real analysis; outputs validate against its schema; evidence is traceable. |

Gaming HUD/event windows, Industrial anomaly evidence, Fashion temporal tracking, Kids safety classification and optional Interior spatial cues are deferred product capabilities. Their Artifact types, evidence model, Child Workflow pattern and queue topology are reserved up front so they add Activities and schemas rather than requiring a workflow/data-model redesign.

## 6. Boundary and obligations of this repository

This repository does not become the Analysis Engine. Its obligations are limited to its provider role:

1. Expose a stable, versioned, provider-neutral gRPC contract for the supported transcode/preprocessing capabilities.
2. Advertise formats, codecs, streaming/multipart, cancellation, resource classes, limits and other capability constraints explicitly; consumers must not infer capabilities.
3. Preserve tenant authorization, quota/admission, idempotency, durable Job identity, status, cancellation, validated artifact publication and readback semantics.
4. Return opaque artifact references and provenance metadata; do not expose internal database identifiers, Celery task IDs as public identity, storage credentials, raw provider secrets, or FFmpeg command lines.
5. Define retryable versus terminal failures and ensure repeated requests cannot create unsafe duplicate side effects.
6. Attribute provider-side usage/cost to the request and published artifacts where measurable, while distinguishing measured usage, estimated cost and reconciled billing.
7. Emit correlated, sanitized lifecycle and failure telemetry. Preserve provider-specific diagnostics only in bounded, redacted metadata.
8. Keep this provider independently deployable and operable. Analysis Engine unavailability must not compromise existing VOD workloads, and provider unavailability must be an explicit dependency failure to the Analysis Engine.

The adapter qualification work is tracked in [Issue #613](https://github.com/mojtaba-arvin/video-service/issues/613). The parent decision-recording issue is [#612](https://github.com/mojtaba-arvin/video-service/issues/612).

## 7. Evidence qualification and unresolved assumptions

This ADR accepts the architectural choices and sequencing as the execution baseline. It does **not** independently validate the numerical claims in the supplied proposal, including GPU throughput and hourly prices, per-audio-hour costs, codec BD-Rate/stream density, model memory footprints, embedding quality/storage savings, or the claimed performance impact of `cpulimit`.

Before capacity purchasing, production SLO commitment, or cost/quality claims, create reproducible measurements using pinned model/tool versions, exact hardware and driver/runtime details, a licensed representative corpus, fixed settings, repeated runs, raw results and current provider billing evidence. Validate cross-modal retrieval quality and the required languages/modalities against product-specific evaluation sets. Verify AV1 device compatibility and quality at matched bitrate. Recalculate cgroup profiles on the actual worker host shape.

Where a supplied numeric estimate conflicts with a measured result, the measured and reproducible result governs implementation; update the execution plan through a superseding ADR if the architecture choice itself must change.

## 8. Alternatives considered

- **Extend the existing VOD service into the Analysis Engine:** rejected. It couples a new ML-analysis workload to the legacy VOD execution and data model, expands the service's failure domain, and turns a greenfield build into a migration.
- **Run all work in one Celery queue/worker type:** rejected for the Analysis Engine because orchestration, CPU work and VRAM-bound GPU work have different durability, resource and cost characteristics. This does not invalidate Celery for the existing provider's current VOD path.
- **Use a single flat Extraction record:** rejected because event windows, tracking, classification uncertainty and spatial approximation have distinct semantics.
- **Use separate modality-specific embedding spaces as the primary design:** rejected in favor of one evaluated shared-space candidate; task-specific evaluation may still require a later superseding decision.
- **Transcode in the Analysis Engine Phase 1 path:** rejected. Transcoding is delegated to a provider adapter and invoked only when preprocessing is required.

## 9. Consequences and governance

- The Analysis Engine is a separate greenfield product/runtime with its own deployment, workflow persistence, worker fleet, vector retrieval and model lifecycle.
- This repository remains a provider; it is not silently converted into that runtime.
- The provider boundary is versioned and capability-negotiated. Internal implementation changes must not leak into consumer contracts.
- Existing VOD API behavior, Celery execution and PostgreSQL state remain governed by their existing ADRs and rollout gates.
- The seven commitments and P0–P5 sequence are authoritative planning constraints until explicitly superseded.
- Implementation status, performance qualification and production readiness must be reported separately.

## Related decisions and work

- [ADR 0005 — Modular core and replaceable infrastructure adapters](0005-modular-core-and-replaceable-adapters.md)
- [ADR 0006 — Reliability and observability constraints](0006-reliability-and-observability-as-cross-cutting-constraints.md)
- [ADR 0002 — Durable workflow state and typed operations](0002-durable-workflow-state-and-typed-operations.md)
- [Issue #612 — Record this architecture decision](https://github.com/mojtaba-arvin/video-service/issues/612)
- [Issue #613 — Transcode Provider adapter contract and qualification](https://github.com/mojtaba-arvin/video-service/issues/613)
