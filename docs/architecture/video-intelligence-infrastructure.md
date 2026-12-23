> **Authoritative Analysis Engine technical architecture.** This document preserves the original technical design and its seven commitments, 13-consumer target, five consumption patterns, data/evidence/cost model and P0–P5 sequence. Its cross-repository boundary and provider obligations are superseded and governed by [Engineering Decision Document v2](video-intelligence-infrastructure-v2.md). The Engine remains greenfield; this document is not evidence that it has been implemented. Provider implementation status is recorded separately in [current state](current-state.md).

# Engineering Decision Document
## Video Intelligence Infrastructure — Build-from-Scratch Architecture

**Document status:** Decision-ready. All critical-path choices are closed.  
**Audience:** Project owner, maintainers, infrastructure engineers.  
**Baseline:** Greenfield. No legacy migration path is required. `video-service` is an independently operated external Transcode Provider, not the Engine's legacy foundation or shared runtime. It is nevertheless the required provider integration for transcode/preprocessing steps and may be called only through the versioned contract defined by [Decision Document v2](video-intelligence-infrastructure-v2.md).  
**Target:** A Video Intelligence Infrastructure that delivers **extreme speed, drastically low cost, high stability, and effortless debuggability** from day one, while structurally accommodating all 13 Selected Repository consumption patterns without future migration.  
**Non-negotiables:** Cost attribution per Artifact · Worker crash recovery · Hard resource boundaries · Every Extraction traceable to source evidence.


# 1. Executive Decision Summary

## 1.1 What is being built

A **greenfield Analysis Engine** whose input is raw video and whose output is **evidence-backed, schema-validated structured data**. P0/P1 analysis processes raw inputs without requiring provider transcoding. When a later phase requires preprocessing, transcoding or packaging, the Engine uses the mandatory versioned gRPC Transcode Provider contract implemented by `video-service` under #613. It must not call provider internals or implement a parallel transcode path.

The architecture is organized around **seven architectural commitments**, each closed with evidence:

| # | Commitment | Decision | Closing evidence |
|---|---|---|---|
| 1 | **Execution durability** | Temporal with PostgreSQL persistence, three Task Queues, Child Workflows for event windows | Celery’s failure modes (silent task loss, unrecoverable partial success, no introspection) are structural; Temporal persists execution history and retries Activities on another worker  |
| 2 | **GPU economics** | RTX 4090 as batch ASR workhorse; RTX 3060 as cost-floor GPU; Spot capacity mandatory | RTX 4090 delivers **~95× real-time** faster-whisper at **$0.0033 per audio hour**; RTX 3060 delivers **~28×** at **$0.0017 per audio hour**  |
| 3 | **Resource isolation** | cgroup v2 via `systemd-run --scope` per FFmpeg/model process group; `cpulimit` removed entirely | `cpulimit` signal throttling degrades **exponentially** under 4+ concurrent processes; cgroup v2 hard quotas eliminate context-switch overhead  |
| 4 | **Unified multimodal embedding** | EmbeddingGemma 2 as the single embedding model for text, image, video, and audio | 740M-parameter open model with **768-dimensional shared space**, modular modality loading, and MRL truncation to 128d **for up to 6× storage reduction**  |
| 5 | **Vector retrieval** | Qdrant with tiered multitenancy and on-disk int8 quantization from day one | Tiered multitenancy since v1.16: small tenants share shards, large tenants promote to dedicated shards **without moving collections**; scalar int8 cuts memory **~75%**  |
| 6 | **Codec strategy** | AV1 is the default target; software (`libsvtav1`) for quality, hardware (`av1_nvenc`) for speed; HEVC/H.264 as fallbacks | AV1 BD-Rate **−55% to −65% vs H.264**; hardware AV1 encode on RTX 4000 delivers **~60 streams of 1080p30 per GPU** with a **5–15% quality gap** vs software  |
| 7 | **Observability** | OTel tracing + server-side QoE proxies + per-Artifact cost record + SLO alerts from day one | “Observability without active SLOs is log collection.” Every Artifact must carry a cost record; every Workflow must be traceable end-to-end |


# 2. Target Architecture (Decided, Not Illustrative)

> **Cross-repository dependency:** The Analysis Engine technical architecture below does not remove the provider obligation. `video-service` must implement #613 in active milestone M2. P0/P1 can proceed on raw inputs; P2 visual preprocessing and P5 product integrations depend on the versioned provider contract. See [Engineering Decision Document v2](video-intelligence-infrastructure-v2.md) for the binding boundary, operation set, acceptance gates and execution ordering.

## 2.1 Logical Component Diagram

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                        Consumer Applications (13 Selected Repositories)     │
│   Learning · Gaming · Commerce · Industrial · Creative · Marketing          │
└──────────────────────────────────┬──────────────────────────────────────────┘
                                   │
┌──────────────────────────────────▼──────────────────────────────────────────┐
│                     Public API Layer (gRPC + Webhooks + MCP)                 │
│   analyze_video · search_moments · create_clip · extract_structured_data    │
│   get_artifacts · review_extraction · create_collection                     │
└──────────────────────────────────┬──────────────────────────────────────────┘
                                   │
┌──────────────────────────────────▼──────────────────────────────────────────┐
│                         Temporal Client (Go)                                │
│    Workflow start · Standalone Activity start · Query · Signal              │
└──────────────────────────────────┬──────────────────────────────────────────┘
                                   │
┌──────────────────────────────────▼──────────────────────────────────────────┐
│                    Temporal Service (self-hosted)                            │
│         PostgreSQL persistence · Durable state · Timers · Retries           │
└──────────┬───────────────────────┼───────────────────────┬──────────────────┘
           │                       │                       │
┌──────────▼──────────┐  ┌─────────▼──────────┐  ┌────────▼─────────────┐
│ analysis-control    │  │ analysis-cpu-queue  │  │ analysis-gpu-queue    │
│ Workflow Worker     │  │ ASR · OCR · embed   │  │ Visual detection ·   │
│ (Go, no FFmpeg)     │  │ (CPU instances)     │  │ tracking · VLM batch │
└─────────────────────┘  └─────────┬──────────┘  │ (GPU instances)       │
                                   │              └────────┬─────────────┘
                                   │                       │
                    ┌──────────────▼───────────────────────▼──────────────┐
                    │          systemd-run --scope (cgroup v2)             │
                    │   CPUQuota=80% · MemoryMax=4G · MemorySwapMax=0      │
                    │   TasksMax=256 · hard timeout=120s                   │
                    └──────────────────────┬──────────────────────────────┘
                                           │
                    ┌──────────────────────▼──────────────────────────────┐
                    │   FFmpeg / faster-whisper / TensorRT inference      │
                    └──────────────────────┬──────────────────────────────┘
                                           │
          ┌────────────────────────────────┼────────────────────────────────┐
          │                                │                                │
┌─────────▼─────────┐        ┌─────────────▼─────────────┐        ┌────────▼─────────┐
│  PostgreSQL        │        │  Qdrant                    │        │  S3-compatible   │
│  Job / Output /    │        │  Embeddings (text, image,  │        │  Raw assets /    │
│  Artifact /        │        │  audio, video) · tiered    │        │  Derived         │
│  Evidence          │        │  multitenancy · int8 disk  │        │  artifacts       │
└────────────────────┘        └────────────────────────────┘        └──────────────────┘
```

## 2.2 Why three Task Queues, not one

Temporal’s official guidance is explicit: **placing all Activities on a single Worker type is cost-prohibitive and inefficient for ML/AI workloads that require expensive GPU Workers and video processing that requires dedicated encoding hardware**. HeyGen runs **~100 Task Queues** across multiple clouds and serverless GPU providers, scheduling a **heterogeneous GPU fleet** .

The three-queue topology is the **minimum viable separation**:

| Queue | Worker type | Activities | Cost characteristic |
|---|---|---|---|
| `analysis-control-queue` | CPU, Go, no FFmpeg | Workflow state machine, Child Workflow orchestration | Negligible |
| `analysis-cpu-queue` | CPU, cheap instances ($0.10/hr) | ASR (faster-whisper on CPU fallback), OCR, text embedding | Low |
| `analysis-gpu-queue` | GPU, RTX 4090 / 3060 | Visual detection (TensorRT), tracking, CLIP/EmbeddingGemma batch, VLM batch | High, **VRAM-bound concurrency** |

**GPU Worker concurrency is derived from VRAM, not CPU cores.** On a 24 GB RTX 4090, if faster-whisper large-v3 occupies ~3 GB in float16 and a detection model occupies ~5.5 GiB, the safe concurrent Activity ceiling is computed at Worker startup via a **VRAM probe**, not hardcoded .


# 3. Execution Layer: Temporal — Exact Configuration

## 3.1 What Temporal replaces, and why Celery is not a candidate

The previous system at HeyGen combined **MySQL job table + polling scheduler + RabbitMQ + Celery workers + a separate tracker service**. Correctness depended on all five remaining synchronized. A worker completing a job but failing its callback, a tracker restart dropping requests, or a broker interruption leaving different parts of the system with different views of the same job all produced the same user-visible symptom: **a video stuck at a progress percentage indefinitely** .

The same migration case study lists the structural Celery failure modes in video/AI pipelines:

- **S3 upload succeeds, DB write crashes** → result lost, no way to retry only the DB step
- **Worker dies mid-task** → job silently disappears unless dead-letter queues are manually wired
- **No introspection** → cannot determine what stage a generation is in without querying multiple systems 

**Decision: Temporal with Go SDK for Workflow Workers.** Go is selected over Rust for the orchestration layer because the hot path is **process spawning, not in-process frame processing**. FFmpeg and model inference are separate processes; Go’s `os/exec` boundary does not cross CGO, and Rust’s zero-cost abstraction advantage does not materialize when the CPU-heavy work is external.

## 3.2 Temporal deployment: minimal viable

- **Self-hosted Temporal Server** + **PostgreSQL persistence**. No Cassandra. No Elasticsearch.
- **No Temporal UI.** `tctl` and OTel metrics replace it. UI is operational convenience, not architectural necessity.
- **One Temporal cluster** for all 13 products. Tenant isolation is enforced at the API and Qdrant layer, not by running separate Temporal clusters.

## 3.3 Worker tuning (exact values)

`analysis-control-queue` Workflow Worker:

```go
worker.Options{
    MaxConcurrentWorkflowTaskExecutionSize: 50,
    MaxConcurrentActivityExecutionSize:      0,   // no FFmpeg on this queue
    WorkerStopTimeout:                       30 * time.Second,
}
```

`analysis-gpu-queue` Activity Worker:

```go
worker.Options{
    MaxConcurrentActivityExecutionSize:      vramProbe(), // computed at startup
    MaxConcurrentWorkflowTaskExecutionSize:  0,
    WorkerStopTimeout:                       30 * time.Second,
}
```

**Do not mix `MaxConcurrentXXXTask` options with Worker tuners**; this causes a Worker initialization error.

## 3.4 Child Workflows for event windows — the structural requirement for Gaming and Industrial

Products in the **Event-centric** pattern (Gaming Coach, Industrial Copilot) require **pre-event and post-event windows**: finding the moments before a critical event, not just the event itself. This cannot be modeled as a flat Activity because the window duration is **determined at runtime** based on the detected event.

**Decision: Child Workflows are used from day one**, even though Phase 1 only exercises them for “the moment a concept was explained” in Learning Mentor. The Workflow Worker’s Child Workflow infrastructure is built in P0. When Gaming Coach connects in Phase 2, the same Child Workflow pattern extracts pre/post-event windows **without structural changes to the Workflow Worker**.

Temporal’s production users confirm this pattern: **child workflows are used selectively for operations that need an independent timeout, retry boundary, or failure domain** .


# 4. GPU Layer: Hardware Selection by Cost-per-Audio-Hour

## 4.1 The decision table

VRAM is **not** the bottleneck for ASR: faster-whisper large-v3 needs only **~3 GB in float16 and ~1.5 GB in int8** . The deciding metric is **throughput × price**: how many hours of audio a card transcribes per hour of rent.

| GPU | On-demand | Speed (× real-time) | Audio hours per GPU-hour | **$ per audio hour** | Role |
|---|---|---|---|---|---|
| **RTX 3060 12GB** | $0.047/hr | ~28× | 28 h | **$0.0017** | Cost-floor GPU |
| **RTX 4090 24GB** | $0.317/hr | ~95× | 95 h | **$0.0033** | Batch ASR workhorse |
| L4 24GB | $0.234/hr | ~40× | 40 h | $0.0059 | Always-on API card |
| A100 PCIe 80GB | $0.478/hr | ~110× | 110 h | $0.0043 | Many parallel streams |
| H100 PCIe 80GB | $1.774/hr | ~170× | 170 h | $0.0104 | Highest throughput |

**Decision: 1× RTX 4090 + 1× RTX 3060 for Phase 1.**

- The **4090** handles batch ASR, OCR batching, and medium-scale visual detection.
- The **3060** handles low-priority visual detection and embeddings as the cost floor.
- **Spot capacity is mandatory.** Transcription queues are the ideal interruptible workload: if the instance is reclaimed, the Activity resumes from the Temporal checkpoint .

## 4.2 What is NOT purchased in Phase 1

**A100 and H100 are not purchased.** They are only justified when **VLM batch throughput** becomes the bottleneck, and the cost per audio hour for ASR is **3× to 6× worse** than the RTX 4090. The RTX 4090 is the **lowest-cost-per-audio-hour** option for batch transcription .

## 4.3 Model residency on the GPU pool

| Model | Approximate VRAM | Hosted on | Purpose |
|---|---|---|---|
| faster-whisper large-v3-turbo | ~3 GB float16 | 4090 | Batch ASR for all languages |
| Detection model (TensorRT) | ~5–6 GiB | 4090 | VisualEntity extraction |
| EmbeddingGemma 2 (full multimodal) | ~1–2 GiB | 3060 | Unified embeddings |
| OCR model | ~1–2 GiB | 3060 | TextArtifact extraction |

**VLM inference does not enter the always-on Phase 1 path.** Multi-view understanding for Catalog Builder is executed as **offline batch**: the Workflow collects all frames for one Catalog across multiple angles, submits them as a single batch to `analysis-gpu-queue`, and the GPU is scheduled only when sufficient batch is available.


# 5. Resource Isolation: cgroup v2 — Exact Parameters

## 5.1 Why `cpulimit` is removed entirely

The production analysis is unambiguous: **`cpulimit` uses `SIGSTOP`/`SIGCONT` signals for CPU throttling. When 4 or more processes run concurrently, the signal-triggered pause/wakeup overhead is not linear — it increases exponentially.** This is the root cause of “single task runs smoothly, concurrent tasks cause system performance to collapse” . Adding `nice -19` only adjusts scheduling priority and **does not perform hard isolation**; it amplifies scheduling overhead under contention .

**Decision: `cpulimit` and `nice` are removed from the video path. All resource quotas are enforced via cgroup v2 hard limits.**

## 5.2 The exact `systemd-run` invocation

```bash
systemd-run --user --scope \
  --unit="analysis-${WORKFLOW_ID}-${ACTIVITY_ID}-${ATTEMPT}" \
  -p CPUQuota=80% \
  -p MemoryMax=4G \
  -p MemorySwapMax=0 \
  -p TasksMax=256 \
  <ffmpeg-or-model-command>
```

**Parameter rationale:**

| Parameter | Value | Rationale |
|---|---|---|
| `CPUQuota` | `80%` | On a 16-core host: 12 concurrent Activities × 0.8 core = 9.6 cores; **4 cores reserved** for OS, Temporal Workers, queue consumption, and disk I/O  |
| `MemoryMax` | `4G` first attempt; `8G` on retry | Hard ceiling; OOM kills only inside the scope, **leaving the rest of the server untouched**  |
| `MemorySwapMax=0` | `0` | Swap-induced latency cliffs are worse than a clean OOM kill |
| `TasksMax` | `256` | Prevents fork bombs from malformed inputs |
| Hard timeout | `120s` | A stuck task must not hold a scope indefinitely  |

## 5.3 Exit-code contract

| Code | Meaning | Workflow action |
|---|---|---|
| `0` | Success | Advance Stage |
| `137` | cgroup OOM kill | Record `RESOURCE_EXCEEDED`; retry once with `MemoryMax=8G`; then fail with clear error |
| `124` | Hard timeout | Record `TIMEOUT`; retry only if input is known to be slow |
| `1` / `255` | Encoding or inference error | Record `ENGINE_ERROR`; surface stderr in artifact; **do not retry blindly** |


# 6. Encoding Strategy: AV1-First, with Explicit Fallbacks

## 6.1 The AV1 evidence baseline

| Codec | BD-Rate vs H.264 | HW Encode (2026) | HW Decode (2026) | Live viable? |
|---|---|---|---|---|
| H.264 | Baseline (0%) | Universal | Universal | Yes |
| HEVC | −40% to −50% | Broad (post-2014) | Broad | Yes |
| **AV1** | **−55% to −65%** | **Growing (post-2022)** | **Broad (post-2022)** | **With ASIC/GPU** |
| VVC | −65% to −75% | Early (2024–25) | Limited | Not yet |

****

**AV1 is the default target.** It delivers roughly **15 percentage points more BD-Rate savings than HEVC** and **more than half the bitrate of H.264**. For a cost-aware orchestration layer, CDN egress cost is directly proportional to bitrate; ignoring AV1 optimizes for a more expensive delivery model from the starting line.

## 6.2 Hardware vs software AV1 — the quality gap is quantified, not ignored

**GPU fixed-function encoders produce a 5–15% quality deficit at equivalent bitrate** compared to software encoders due to simplified rate-distortion algorithms. **NVENC AV1 on RTX 4000 series achieves approximately 60 streams of 1080p30 AV1 per GPU** . **SVT-AV1 at 1080p Preset 8 requires approximately 4 physical CPU cores per stream**, translating to **~$0.19/stream-hour** at AWS c6i pricing — tolerable for VOD, prohibitive for large-scale live .

**Decision: AV1 encoder is selected per profile, using the following closed matrix:**

| Condition (evaluated in order) | Encoder | Rationale |
|---|---|---|
| `legacy_device_share > threshold` OR `maximum_compatibility = required` | `hevc_nvenc` or `h264_nvenc` | Compatibility fallback; H.264 remains the universal safety net |
| `latency_budget = strict` OR `live = true` | **`av1_nvenc`** | Hardware AV1 is the only AV1 path that meets live latency |
| `storage_or_cdn_cost_sensitivity = high` OR `quality_critical = true` | **`libsvtav1`** | Software AV1 is the reference-quality, smallest-file path |
| `hdr = true` AND `resolution >= 4K` | `hevc_nvenc` (10-bit) | 10-bit HEVC is required for HDR; AV1 10-bit hardware support is still maturing |

## 6.3 Phase 1 scope: Analysis does not require transcoding

**The Phase 1 Analysis Engine does not transcode.** Its input is raw video; its output is Artifacts. The only AV1-related decision in Phase 1 is that **thumbnail and preview-clip generation uses AV1 encoding** where the consumer supports it, so preview CDN costs are optimal from day one.

**The existing `video-service` is the Transcode Provider.** Its internal Celery/FFmpeg pipeline remains independently operated, but `video-service` must implement the versioned gRPC contract and adapter in mandatory Issue #613. The Analysis Engine invokes only that public contract; this additive provider-side change is required and does not migrate the provider's internal orchestration.


# 7. Embedding & Retrieval: EmbeddingGemma 2 + Qdrant

## 7.1 Why EmbeddingGemma 2, not CLIP plus separate audio models

**EmbeddingGemma 2 is an open multimodal embedding model that maps text (including code), images, video, and audio — and combinations thereof — into a single unified 768-dimensional vector space** . It has **740M total parameters**, combining a 270M text backbone with **selectively loadable vision (170M) and audio (300M) encoders** .

**Why this matters for the 13-product matrix:**

- **Persian Short Video** needs “search for a spoken word” and “search for a visible object” → **one shared space covers both with one query**.
- **Catalog Builder** needs “match a visual attribute to product text” → **cross-modal matching without a separate model**.
- **Gaming Coach** needs “find the moment event X appeared in HUD” → **image encoder on HUD frames, text query in the same 768-dimensional space**.

CLIP is **not selected as the primary model** because it covers text-image only; audio — required by Persian Short Video, Music Coach, and Influencer Intelligence — would need a separate model and a separate index.

**Matryoshka Representation Learning (MRL) is a cost lever from day one.** EmbeddingGemma 2 natively supports truncated embeddings at **128d, 256d, 512d, and 768d**, enabling **up to a 6× reduction in vector storage costs with minimal quality impact** . Phase 1 stores full 768d vectors for recall, but the index is configured to allow query-time truncation to 128d for latency-sensitive cross-tenant searches.

## 7.2 Qdrant configuration: tiered multitenancy and int8 quantization

**Qdrant is the vector retrieval layer.** PostgreSQL remains the system of record for Job, Output, Artifact, and Evidence.

**Two Qdrant features are enabled from day one:**

1. **Tiered Multitenancy (since v1.16): small tenants start in shared shards, and large tenants are promoted to dedicated shards without moving collections** . Each Selected Repository is a tenant. Phase 1 tenants (Learning Mentor, Catalog Builder, Persian Short Video) share shards; when a high-volume tenant emerges, it is promoted without a collection migration.

2. **Scalar INT8 quantization: ~75% memory reduction** . Vectors are stored on disk via mmap; OS page cache handles hot data. **On-disk vectors with int8 quantization mean RAM cost does not grow linearly with frame count.** One hour of video sampled at 2-second intervals produces ~1,800 candidate frames; this volume is disk-manageable and does not require a dedicated RAM-resident cluster.


# 8. Observability: From “Having Logs” to “Effortlessly Debuggable”

## 8.1 Three metric layers, all server-side computable

| Layer | Metrics | Source | Purpose |
|---|---|---|---|
| **Workflow** | completion rate, Activity schedule-to-start latency | Temporal SDK OTel metrics | Execution health |
| **Activity** | `activity_duration_seconds{engine, model}`, `gpu_seconds_consumed`, `input_tokens`, `output_tokens` | Activity writes at completion | Cost attribution |
| **Artifact** | `evidence_coverage_ratio`, `schema_validity_rate`, `word_timestamp_confidence_mean` | Computed at Artifact write time | Quality proxy |

## 8.2 Every Artifact carries a cost record

**This is not optional.** An Artifact without a cost record is not a completed Artifact.

```json
{
  "artifact_id": "...",
  "activity_type": "asr",
  "engine": "faster-whisper-large-v3-turbo",
  "gpu_seconds": 12.4,
  "gpu_type": "RTX-4090",
  "estimated_cost_usd": 0.0033,
  "input_duration_seconds": 300,
  "cost_per_minute_input": 0.00066
}
```

**This table is the calibration source for Phase 2 `PlanOutputs`.** Without Phase 1 cost records, later cost optimization is guesswork.

## 8.3 Minimum SLOs — active from day one

| SLO | Target | Alert |
|---|---|---|
| Analysis Workflow completion rate | **> 99%** (excluding active cancellation) | 10 consecutive minutes below threshold |
| Activity schedule-to-start latency (p99) | **< 10 seconds** | 5 consecutive minutes above threshold |
| GPU queue wait time (p95) | **< 60 seconds** | 10 consecutive minutes above threshold |

**“Observability without active SLOs is log collection.”** One of the Phase 1 exit gates is that **at least one of these three SLOs has triggered a real alert and been handled in production**.

## 8.4 The debug path

A failed analysis task → Temporal Workflow history shows exactly which Activity failed → OTel span for that Activity shows GPU memory peak and a reference to stderr → cgroup metrics show whether OOM was triggered → cost record for that Artifact shows how much the failure cost. **This path does not require reading a single line of application log.**


# 9. Data Model: Seven Artifact Types, Evidence as Mandatory Field

## 9.1 Why the model must be polymorphic from day one

The 13 products fall into **five consumption patterns**, each requiring a structurally different Artifact type:

| Pattern | Products | Distinct structural requirement |
|---|---|---|
| **A. Transcript-centric** | Learning Mentor · Persian Short Video · Music Coach | ASR + word-level timestamp + speaker diarization + **audio-video alignment** |
| **B. Visual-attribute-centric** | Catalog Builder · Fashion Marketplace · Personal Stylist · Textile Studio | Object detection + attribute extraction + **temporal object tracking** + multi-view evidence |
| **C. Event-centric** | Gaming Coach · Industrial Copilot · Influencer Intelligence | **HUD OCR + event detection + pre/post-event window** + procedure comparison |
| **D. Safety/classification-centric** | Kids Companion | **Content classification + safety signal extraction** + uncertainty/review support |
| **E. Spatial-centric** | Interior Copilot (optional) | Room segmentation + **camera motion tracking** + approximate spatial cues |

**If these are flattened into a single `Extraction` type, `TemporalEvent` loses its `pre_window`/`post_window` structure, and `SpatialCue` loses its `approximate` vs `measured` distinction.** The model must be polymorphic **before** Phase 2 activities are implemented.

## 9.2 The Artifact types

```
AnalysisRun
  ├── TranscriptSegment[]     ← Pattern A (word timestamps, speaker, language)
  ├── VisualEntity[]          ← Pattern B (object, attributes, tracking_id, multi-view refs)
  ├── TemporalEvent[]         ← Pattern C (event_type, pre_window, post_window, confidence)
  ├── AudioEvent[]            ← Pattern A/C (music, silence, effect, timestamp)
  ├── ClassificationLabel[]   ← Pattern D (safety_flag, category, uncertainty)
  ├── SpatialCue[]            ← Pattern E (room_id, camera_motion, approximate_relation)
  └── Evidence[]              ← All patterns (source_ref, frame, timestamp, model_version, review_status)
```

## 9.3 The non-negotiable rule

**Any `Extraction` field without `evidence_refs` must be marked `not_observable` or `unknown`. Filling with a guessed value is prohibited.**

This rule directly serves the “do not guess” requirement in Catalog Builder and Industrial Copilot, and it is the semantic foundation of “effortlessly debuggable”: **every output value is traceable to a source frame**.


# 10. What Exists From Day One vs What Is Deferred

## 10.1 Mandatory from day one (P0–P2)

| Component | Exists in P0–P2? | Why it cannot be deferred |
|---|---|---|
| Temporal + PostgreSQL persistence | **Yes** | Durable execution foundation for all 13 products |
| Three Task Queues | **Yes** | CPU/GPU/control separation is the cost control mechanism |
| Polymorphic Artifact data model (7 types) | **Yes** | Without it, Gaming/Industrial require data migration in Phase 2 |
| Child Workflow in Workflow Worker | **Yes** | Event windows for Gaming and “concept moments” for Learning both use it |
| EmbeddingGemma 2 | **Yes** | Single shared space for all modalities; no separate audio model |
| Qdrant with tiered multitenancy + int8 | **Yes** | Without it, adding a tenant in Phase 2 requires redesign |
| Evidence with provenance chain | **Yes** | Mandatory for Catalog Builder, Industrial Copilot, Gaming Coach |
| Cost record per Artifact | **Yes** | Without it, Phase 2 cost optimization is guesswork |
| SLOs + OTel | **Yes** | “Debuggability” is an architectural property, not an add-on |

## 10.2 Deferred to Phase 2, with pre-reserved slots

| Capability | Phase 2 slot |
|---|---|
| Gaming HUD OCR + event extraction | **Pre-reserved**: `TemporalEvent` type, Child Workflow for pre/post window, GPU queue for OCR |
| Industrial anomaly evidence | **Pre-reserved**: `VisualEntity` attributes, Evidence provenance chain |
| Fashion temporal object tracking | **Pre-reserved**: `VisualEntity.tracking_id` field, multi-view evidence references |
| Kids safety classification | **Pre-reserved**: `ClassificationLabel` type, review workflow |
| Interior room segmentation | **Pre-reserved**: `SpatialCue` type, camera motion tracking Activity |

**No structural changes to the Workflow Worker, data model, or Task Queue topology are required when these Phase 2 capabilities connect.** Only new Activity implementations and new `ActivityOptions` are added.


# 11. Build Sequence: 12 Weeks, Three Vertical Slices

| Phase | Weeks | Scope | Hard Gate |
|---|---|---|---|
| **P0: Runtime skeleton** | 1–2 | Temporal + PostgreSQL; three Task Queues; `systemd-run` cgroup v2 wrapper; faster-whisper Standalone Activity on RTX 4090 | A 5-minute audio is transcribed; after killing the Worker, Temporal resumes from checkpoint; VRAM within safe line |
| **P1: ASR + OCR vertical slice** | 3–4 | faster-whisper + pyannote (2–3 speakers); OCR Activity; `TranscriptSegment` + `TextArtifact` in PostgreSQL; frame Evidence per OCR text | A 5-minute video completes ASR + OCR end-to-end; word-level timestamps queryable; every OCR text traceable to a frame |
| **P2: Visual detection + Schema Extraction** | 5–6 | TensorRT detection model via Triton; `ExtractStructuredData` gRPC method; Schema validation; `unknown`/`not_observable` semantics | A Catalog Builder product video passes Schema extraction; every field has Evidence or explicit `unknown`; invalid Schema returns structured error, not guess |
| **P3: Retrieval** | 7–8 | Qdrant integration; EmbeddingGemma 2 frame embedding; hybrid search (text + vector + time filter); Collection management | “Search for a word in which segment” returns Timestamp + evidence frame; result includes `match_type` and `score` |
| **P4: Cost loop + observability** | 9–10 | Cost record writing; Temporal OTel metrics; three SLO alerts; Grafana dashboard | Any AnalysisRun’s cost is queryable; SLOs triggered and handled in staging |
| **P5: First product integration** | 11–12 | Learning Mentor, Catalog Builder, Persian Short Video end-to-end integration; Webhook notification; polling fallback | Each of the three products completes one real video analysis; output conforms to its Schema; all Evidence traceable |


# 12. Final Statement

**This architecture does not start with a migration. It starts with a vertical slice: Temporal scheduling → faster-whisper on RTX 4090 → cgroup v2 isolation → PostgreSQL Evidence → Qdrant EmbeddingGemma 2 retrieval → one cost record and three SLO alerts.** The polymorphic Artifact model, Child Workflow infrastructure, tiered-multitenancy Qdrant configuration, and single-embedding-space design are all in place **before** Phase 2 products connect, so Gaming HUD OCR, Industrial anomaly evidence, Fashion temporal tracking, and Kids safety classification are **incremental Activity additions — not migrations**.

**No rebuild. No migration. No compatibility path.**
