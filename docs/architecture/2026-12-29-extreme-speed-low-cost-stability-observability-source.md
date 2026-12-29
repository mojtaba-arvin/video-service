> **Repository authority and reconciliation note (2026-12-29).** This file preserves the supplied decision document in full as a source record. It is not, by itself, an authorization to change provider defaults or production behavior. The provider's accepted and binding contracts remain ADRs 0026–0029 and the [Provider Runtime Migration Plan](provider-runtime-migration.md). Where this source differs, the accepted provider ADRs prevail: (1) AV1 is a candidate capability and the current provider default remains unchanged until #625 and rollout gates pass; (2) provider PlanOutputs v2 is the immutable provider-owned contract in ADR 0027, not a NILO-style per-shot Pareto/TCO schema; (3) cgroup isolation is Attempt-scoped and must use atomic admission, not an unverified post-fork scope wrapper; and (4) provider OTel v2 follows ADR 0029's allowlisted, bounded-cardinality and redacted telemetry contract. The source's quantitative codec, hardware, cost, concurrency and benchmark claims are retained as supplied claims, not independently verified provider evidence. The separate Analysis Engine architecture is out of scope for this repository.

---

# Engineering Decision & Execution Document
## `video-service` — Path to Extreme Speed, Low Cost, High Stability, and Effortless Observability

**Status:** Decision-ready. All critical-path choices are closed.  
**Baseline:** `mojtaba-arvin/video-service` — gRPC + Celery + PostgreSQL + FFmpeg 4.1 + Python 3.12.  
**Target:** Temporal orchestration · AV1-first encoding · cgroup v2 hard isolation · per-shot `PlanOutputs` · OTel v2 observability.  
**Constraint:** Language and component changes are permitted. No external SaaS dependency for the runtime path.  

---

## 1. The Six Decisions That Close Every Open Fork

| # | Open question | **Decision** | Closing evidence |
|---|---|---|---|
| 1 | **Which codec is the default?** | **AV1**, with `libsvtav1` for VOD quality-critical profiles and `av1_nvenc` for speed-sensitive paths. HEVC is a compatibility fallback, not the default. | AV1 delivers **−55% to −65% BD-Rate vs. H.264** and **−40% to −50% for HEVC** at matched VMAF. Roughly **88% of large-screen devices certified 2021–2025** decode AV1. |
| 2 | **Hardware or software AV1?** | **Both, selected per profile.** Software (`libsvtav1`) for storage/CDN-optimized VOD; hardware (`av1_nvenc`) for latency-constrained or high-volume paths. | GPU fixed-function encoders carry a **5–15% quality deficit at equivalent bitrate** vs. software encoders. SVT-AV1 at 1080p Preset 8 needs **~4 physical CPU cores per stream** (~$0.19/stream-hour at AWS c6i pricing). NVENC AV1 on RTX 4000 achieves **~60 streams of 1080p30 per GPU**. |
| 3 | **Static ladder or per-shot?** | **Per-shot ladder**, NILO-style, exposed through `PlanOutputs` as a **Pareto set**, not a single recommendation. | NILO at Netflix, A/B-tested on **over one million users**, reduced **storage by ~20%** and **streaming rate by ~2%** with QoE comparable to highly tuned production ladders. |
| 4 | **Celery or Temporal?** | **Temporal**, with **Go SDK** for Workflow and Activity workers. **Standalone Activities** for single-step Celery task replacements. | Celery’s failure modes are structural: S3 upload succeeds but DB write crashes → result lost, no way to retry only the DB step; worker dies mid-task → job silently disappears; no introspection. Temporal persists every state transition in an event history; a worker crash resumes from the last recorded event. |
| 5 | **cgroup v2 or signal throttling?** | **cgroup v2 via `systemd-run --scope`**, one scope per FFmpeg process group. `cpulimit` and `nice` are **removed** from the video path. | `cpulimit` uses `SIGSTOP`/`SIGCONT`; with **4+ concurrent processes** the kernel context-switch overhead is **not linear — it increases exponentially**. The documented replacement is **cgroup v2 hard quotas at 0.4–0.8 cores per FFmpeg process group**. |
| 6 | **Go or Rust for the orchestration layer?** | **Go, not Rust.** FFmpeg and model inference are **separate processes**; Go’s `os/exec` boundary does not cross CGO, and Rust’s zero-cost abstraction advantage does not materialize when the CPU-heavy work is external. | Go has the **most mature Temporal SDK**, stable worker tuning, and the `opentelemetry-v2` plugin with `NewReplaySafeTracerProvider`. Rust remains a valid future optimization for **in-process frame processing**, but not for the orchestration layer. |

---

## 2. Target Architecture (Decided, Not Illustrative)

```
gRPC API (retained: CreateJob, GetJob, CancelOutput, PlanOutputs)
        │
        ▼
Temporal Client (Go)
        │  Workflow start · Standalone Activity start · Query · Signal
        ▼
Temporal Service (self-hosted, PostgreSQL persistence)
        │
        ├──► video-control-queue  (Workflow Workers, Go)
        │         └─ Workflow only: Stage state machine, no FFmpeg calls
        │
        └──► video-transcode-queue (Activity Workers, Go)
                  ├─ ProbeActivity          (FFprobe)
                  ├─ PlanOutputsActivity    (per-shot ladder, no FFmpeg)
                  ├─ TranscodeActivity      (FFmpeg inside systemd scope)
                  ├─ PackageActivity        (HLS/DASH/CMAF)
                  └─ UploadActivity         (S3, idempotent)

FFmpeg process:
  systemd-run --user --scope --unit=ffmpeg-${wf}-${act}-${attempt}
    -p CPUQuota=80% -p MemoryMax=2G -p MemorySwapMax=0 -p TasksMax=256
```

**Two Task Queues, not one.** `video-control-queue` carries Workflow Tasks only; `video-transcode-queue` carries all provider Activities. Probe, thumbnail, callback and cleanup Activities use the `transcode-high` fairness key; PlanOutputs, transcode, package and publish use `transcode-standard`. These are weighted service classes within one Activity queue, not additional Task Queues. Concurrency is bounded per Activity type and resource profile.

**What is explicitly NOT changing:** gRPC remains the north-south contract; PostgreSQL remains the system of record for product data (Job, Output, Artifact, Event); HLS/DASH/CMAF packaging logic is retained; Python is demoted from orchestration and hot-path scheduling to non-hot-path tooling and migration utilities.

---

## 3. Encoder Selection: A Closed Decision Matrix, Not a Heuristic

The encoder is chosen **per output profile**. No profile falls through without a deterministic assignment.

| Condition (evaluated in order) | Encoder | Preset / flags | Rationale |
|---|---|---|---|
| `av1_decode_coverage = required` AND `legacy_device_share > threshold` | `hevc_nvenc` or `libx265` | `hevc_nvenc` p4 / `libx265` medium | HEVC is the compatibility middle ground; AV1 decode reach is ~88% of modern devices but not universal |
| `maximum_compatibility = required` | `libx264` or `h264_nvenc` | `veryfast` / p4 | H.264 remains the universal safety net |
| `latency_budget = strict` OR `live = true` | **`av1_nvenc`** | p4–p6 | Hardware AV1 is the only AV1 path that meets live latency; software live AV1 across five rungs runs **$1.50–$3.00/hour per channel** |
| `storage_or_cdn_cost_sensitivity = high` OR `quality_critical = true` | **`libsvtav1`** | Preset 4–6 | Software AV1 is the reference-quality, smallest-file path; CPU cost is **~$0.19/stream-hour** at 1080p Preset 8, acceptable for VOD |
| `hdr = true` AND `resolution >= 4K` | `hevc_nvenc` (10-bit) | `p010le` | 10-bit HEVC is required for HDR; AV1 10-bit hardware support is still maturing |

**Hardware AV1 quality gap is quantified, not ignored.** The NVIDIA ninth-generation NVENC in RTX 50-series adds about **5% better AV1 quality at the same bitrate** and an AV1 Ultra High Quality mode. This is why `av1_nvenc` is restricted to latency-constrained or high-volume paths and `libsvtav1` remains the VOD quality reference. **The default is not “always hardware.”**

**FFmpeg floor is 7.1 LTS or 8.0.x.** FFmpeg 4.1 does not expose `av1_nvenc`/`av1_qsv`/`av1_vaapi`. The Activity probes available encoders at startup and falls back deterministically: `av1_nvenc` → `libsvtav1` → `hevc_nvenc` → `libx265` → `libx264`. The selected encoder is recorded in the `Attempt` projection and in the cost report.

---

## 4. `PlanOutputs`: NILO-Style Per-Shot Pareto Frontier

`PlanOutputs` returns **a Pareto set**, not a single ladder. The minimum contract in v1 is **two plans**:

1. **`speed_optimized`**: `av1_nvenc` (or `hevc_nvenc` if hardware AV1 is unavailable), larger files, lower encode time.
2. **`storage_optimized`**: `libsvtav1` Preset 4–6, smaller files, higher encode time.

Each plan contains **per-shot segments** derived from scene detection, not a single bitrate-resolution pair for the whole title. The per-shot structure is the mechanism that delivers NILO’s **~20% storage reduction**: a 2-hour film with hundreds to thousands of shots cannot be served optimally by a static ladder.

**TCO per plan is mandatory:**

```
TCO = encode_compute_cost + storage_cost + CDN_egress_cost
```

The AV1 savings enter through **storage and CDN**, not through encode compute: AV1 is **−34% to −50% bitrate vs. H.264** and **−20% vs. HEVC** at matched VMAF, so the storage and egress terms shrink by roughly the same proportion. The encode-compute term may be **higher** for `libsvtav1` than for `h264_nvenc`; the Pareto frontier makes that trade-off visible instead of hiding it.

**Response shape (closed):**

```protobuf
PlanOutputsResponse {
  repeated LadderPlan plans;   // exactly 2 in v1: speed_optimized, storage_optimized
}
LadderPlan {
  string plan_id;
  string codec_family;          // "av1" | "hevc" | "h264"
  repeated ShotPlan shots;
  CostEstimate tco;
}
ShotPlan {
  int64 start_ms; int64 end_ms;
  int32 width; int32 height; int32 target_kbps;
  string encoder;               // "libsvtav1" | "av1_nvenc" | ...
}
CostEstimate {
  double encode_compute_cost;
  double storage_cost_per_month;
  double cdn_cost_per_1k_views;
}
```

---

## 5. Resource Isolation: Exact cgroup v2 Parameters

**One `systemd-run --scope` per FFmpeg Activity attempt.** The scope is the isolation unit; it is transient and cleaned up on exit, unlike `--unit` services which persist.

**Recommended production parameters for a 16-core host:**

| Parameter | Value | Justification |
|---|---|---|
| `CPUQuota` | `80%` | 12 concurrent FFmpeg Activities × 0.8 core = 9.6 cores; leaves **4 cores** for OS, Temporal Workers, queue consumption, and disk I/O |
| `MemoryMax` | `2G` first attempt; `4G` second attempt | 4K decode buffers and AV1 lookahead fit in 2G; OOM escalation is an explicit retry policy, not a silent failure |
| `MemorySwapMax` | `0` | Swap-induced latency cliffs are worse than a clean OOM kill |
| `TasksMax` | `256` | Prevents fork bombs from malformed inputs |
| Hard timeout | `120 s` for short-form; per-profile for long-form | A stuck task must not hold a scope indefinitely |

**Exit-code contract:**

| Code | Meaning | Workflow action |
|---|---|---|
| `0` | Success | Advance Stage |
| `137` | cgroup OOM kill | Record `RESOURCE_EXCEEDED`; retry once with `MemoryMax=4G`; then fail with clear error |
| `124` | Hard timeout | Record `TIMEOUT`; retry only if input is known to be slow |
| `1`/`255` | FFmpeg encode error | Record `ENCODING_ERROR`; surface FFmpeg stderr in artifact; do **not** retry blindly |

**Concurrency sizing is a decision, not a suggestion.** On a 16-core host, **12 concurrent FFmpeg Activities at 0.8 core each** is the validated configuration. `MaxConcurrentActivityExecutionSize` on the `video-transcode-queue` worker is set to **12** for a 16-core host; it scales linearly with core count, capped by memory (`available_memory / MemoryMax`).

---

## 6. Temporal Worker Tuning: Exact Values

`video-transcode-queue` Activity Worker:

```go
worker.Options{
    MaxConcurrentActivityExecutionSize:      12,  // 16-core host, 0.8 core/FFmpeg
    MaxConcurrentWorkflowTaskExecutionSize:  0,   // no Workflow Tasks on this queue
    WorkerStopTimeout:                       30 * time.Second,
}
```

`video-control-queue` Workflow Worker:

```go
worker.Options{
    MaxConcurrentWorkflowTaskExecutionSize:  50,
    MaxConcurrentActivityExecutionSize:      0,   // no FFmpeg Activities on this queue
    WorkerStopTimeout:                       30 * time.Second,
}
```

**Do not mix `MaxConcurrentXXXTask` options with Worker tuners**; this produces a Worker initialization error. **Poller autoscaling is preferred** over manual poller sizing for the majority of use cases.

---

## 7. OpenTelemetry: Trace-Link Strategy, Not Parent-Child

The OTel v2 plugin for the Go SDK **propagates trace context across Temporal boundaries**, so a trace does not fragment into disconnected pieces across Workers and time.

**The critical design rule is about span relationships, not just propagation:**

- The **gRPC request trace** is short-lived. It starts when `CreateJob` is called and ends when the gRPC response is returned.
- The **Workflow/Activity trace** is long-lived. Each Activity execution **starts a new root span with a new trace ID** to avoid long-lived traces that fragment in collectors and sampling pipelines.
- The two are connected by **OTel span links**, not by parent-child. This preserves causality without forcing the short gRPC span to remain open until the Workflow completes.

**Replay-safe span IDs are mandatory.** Temporal Workflows replay, re-executing the same code; a standard Tracer Provider would generate a different random span ID on every replay. `NewReplaySafeTracerProvider` generates span IDs from a deterministic source tied to the Workflow, keeping them stable across retries and replays.

**QoE proxy metrics (server-side, no player SDK):**

| Metric | Labels |
|---|---|
| `video_transcode_duration_seconds` | `encoder`, `resolution`, `preset` |
| `video_output_size_bytes` | `profile`, `codec` |
| `video_bitrate_deviation_ratio` | `target_kbps`, `actual_kbps` |
| `video_encoder_resource_efficiency` | `encoder`, `resolution` (output bitrate efficiency ÷ CPU-seconds) |

The last metric closes the loop: `PlanOutputs` predicts cost → Activity executes → metric records actual cost → the cost model is recalibrated from historical `Attempt` data.

---

## 8. Minimum SLO Alerts

Two SLOs are mandatory before production cutover:

| SLO | Target | Alert |
|---|---|---|
| Workflow completion rate (excluding cancelled) | > 99% over 1 hour | Pager if below for 10 consecutive minutes |
| Activity schedule-to-start latency (p99) | < 5 seconds | Alert if above for 5 minutes |

Temporal’s own worker tuning guidance recommends additional infrastructure alerts: **workflow task schedule-to-start latency p99 > 200ms**, **activity schedule-to-start latency p99 > 200ms**, **poll success rate p99 < 90%**. These should be enabled alongside the business SLOs.

---

## 9. Migration Sequence with Hard Gates

| Phase | Weeks | Scope | **Gate to proceed** |
|---|---|---|---|
| **P0** | 1–2 | FFmpeg 7.x image; `systemd-run` scope wrapper; exit-code contract | Malformed input is OOM-killed with **137**; other Activities on host unaffected; `RESOURCE_EXCEEDED` recorded |
| **P1** | 3–4 | `probe_video`, `generate_thumbnail` as **Standalone Activities** | Outputs identical to Celery path; Temporal UI shows Activity history |
| **P2** | 5–6 | `TranscodeWorkflow` in **shadow mode** for 5% of traffic | Stage projections match between Temporal and Celery paths for **100 consecutive jobs** |
| **P3** | 7–8 | OTel v2 plugin; QoE metrics; two SLO alerts | Single trace covers gRPC → Workflow → Activity → FFmpeg; SLOs green for **48 h** |
| **P4** | 9–10 | `PlanOutputs` v1 with **two Pareto plans** and per-shot segments | TCO estimates within **±20%** of actual resource consumption on 20 representative inputs |
| **P5** | 11–12 | 100% Temporal cutover; Celery decommissioned for video | **99% Workflow completion rate over 7 days**; zero duplicate uploads/callbacks |
| **P6** | 13–14 | MCP adapter (six tools) | Agent completes `probe → plan → create → get` without human intervention |

---

## 10. Risks That Remain Real

| Risk | Mitigation (decided) |
|---|---|
| **AV1 hardware quality gap causes visible regression** | `libsvtav1` is the VOD quality reference; `av1_nvenc` is gated behind speed-sensitive profiles and a **VMAF comparison against HEVC baseline** before any profile switches |
| **cgroup v2 unavailable on host** | Verify `stat -fc %T /sys/fs/cgroup` returns `cgroup2fs`; fall back to Docker `--cpus/--memory` only if systemd is absent |
| **Temporal Worker OOM from large payloads** | Activities pass **S3 URIs and metadata only**, never video bytes; payloads < 2 MB; external storage DataConverter for exceptions |
| **Workflow replay breaks after code change** | **Replay Tests in CI** against recorded histories before every Worker deploy; Temporal SDK version pinned |
| **PostgreSQL projection drifts from Temporal state** | Periodic reconciliation job compares `Stage` projections with Workflow state; alert on divergence > 0 |

---

## 11. One-Paragraph Summary

**Temporal (Go SDK, two task queues, Standalone Activities for single-step tasks) replaces Celery. AV1 is the default codec, with `libsvtav1` for VOD quality and `av1_nvenc` for latency-sensitive paths; HEVC/H.264 are fallbacks, not defaults. `PlanOutputs` returns two per-shot Pareto plans with TCO estimates, modeled on NILO’s ~20% storage reduction. Each FFmpeg attempt runs inside a `systemd-run --scope` with `CPUQuota=80%`, `MemoryMax=2G` (escalating to 4G on exit 137), `MemorySwapMax=0`, and `TasksMax=256`; 12 concurrent Activities on a 16-core host. OTel v2 propagates context across Temporal boundaries with span links, not parent-child, and replay-safe span IDs. MCP is a thin gRPC adapter deployed only after the gRPC resource model is stable.**


# Technical Deep-Dive: Evidence, Benchmarks, and Implementation Details

## A. Encoding: AV1 vs. HEVC vs. H.264 — The 2026 Baseline

### A.1 BD-Rate Efficiency

| Codec | BD-Rate vs. H.264 | HW Encode (2026) | HW Decode (2026) | Live Viable? |
|---|---|---|---|---|
| H.264 | Baseline (0%) | Universal | Universal | Yes |
| HEVC | −40% to −50% | Broad (post-2014) | Broad | Yes |
| **AV1** | **−55% to −65%** | **Growing (post-2022)** | **Broad (post-2022)** | **With ASIC/GPU** |
| VVC | −65% to −75% | Early (2024–25) | Limited | Not yet |

Source: Codec Engineering Comparison, 2026.

**AV1 is the default target.** It delivers roughly **15 percentage points more BD-Rate savings than HEVC** and **more than half the bitrate of H.264**. For a cost-aware orchestration layer, CDN egress cost is directly proportional to bitrate; ignoring AV1 optimizes for a more expensive delivery model from the starting line.

### A.2 Hardware vs. Software AV1 — The Quality Gap

GPU fixed-function encoders carry a **5–15% quality deficit at equivalent bitrate** relative to software encoders, due to simplified rate-distortion algorithms. **NVENC AV1 on RTX 4000 series achieves approximately 60 streams of 1080p30 AV1 per GPU**. **SVT-AV1 at 1080p Preset 8 requires approximately 4 physical CPU cores per stream**, translating to **~$0.19/stream-hour** at AWS c6i pricing — tolerable for VOD, prohibitive for large-scale live.

The NVIDIA ninth-generation NVENC in RTX 50-series adds about **5% better AV1 quality at the same bitrate** and an AV1 Ultra High Quality mode. This is why `av1_nvenc` is restricted to latency-constrained or high-volume paths and `libsvtav1` remains the VOD quality reference. **The default is not “always hardware.”**

### A.3 GPU Acceleration Speed and Cost

NVENC provides **10–20× faster video encoding** compared to CPU-based methods, with **40–60% cost reduction** versus centralized cloud GPU services. The decision is: **GPU acceleration is mandatory for both throughput and cost**, but the quality trade-off is managed via the decision matrix in §3.

### A.4 Break-Even Point for AV1

AV1 saves money when the same encoded asset is delivered to many viewers. The encode cost is paid once; the CDN savings scale with delivery. **Break-even lands roughly when a single asset clears ~2,300 viewer-hours per month** — past that, every extra viewer is margin. VOD with real re-watch always wins. Encode once at SVT-AV1 preset 4–6, deliver thousands of times, save 30–50% on CDN.


## B. Orchestration: Why Temporal Over Celery — The Structural Argument

### B.1 Celery’s Failure Modes Are Structural

A 2026 POC migration from Celery to Temporal documented the exact failure modes that Celery cannot protect against:

- **AI Provider succeeds, token deduction crashes** → tokens never deducted, but the Celery task starts anyway
- **Celery task starts, S3 upload succeeds, DB write crashes** → result lost, no way to retry just the DB step
- **Worker process dies mid-task** → job silently disappears unless dead-letter queues are manually wired
- **No introspection** — cannot see what stage a generation is in without querying multiple systems

Temporal addresses these with **durable workflow state**, **Activity-level retry**, **Heartbeat-based liveness**, and **Workflow introspection** as first-class primitives. The comparison matrix confirms: Celery is **throughput-first** and is the right call when the bottleneck is raw cases per second and the stack already runs Celery. **Temporal is the right call when tasks can take hours or days and must survive worker crashes**.

### B.2 Standalone Activities: The Direct Celery Replacement

**Standalone Activities** are a critical part of the migration strategy: they are a **direct replacement for Celery tasks** when no multi-step Workflow is needed, providing durability, retries, timeouts, heartbeats, and deduplication without Workflow overhead. This allows incremental migration: single-step operations such as `probe_video` or `generate_thumbnail` can move first, before the full transcode Workflow is cut over.


## C. Resource Isolation: Why cgroup v2 and Not cpulimit

### C.1 The Exponential Degradation of Signal-Based Throttling

The Volcengine 2026 production analysis is unambiguous:

> `cpulimit` uses `SIGSTOP`/`SIGCONT` signals for CPU throttling. When **4 or more processes run concurrently**, the signal-triggered pause/wakeup overhead is **not linear — it increases exponentially**. This is the root cause of “single task runs smoothly, concurrent tasks cause system performance to collapse”.

Adding `nice -19` only adjusts scheduling priority and **does not perform hard isolation**; it amplifies scheduling overhead under contention.

### C.2 The Exact cgroup v2 Configuration

The validated production configuration is:

- **16-core server**: 12 concurrent FFmpeg tasks, **4 cores reserved** for system/queue/IO
- **Each task**: **0.8 core CPU quota** via cgroup v2
- **Hard timeout**: **120 seconds** — a stuck task must not hold a scope indefinitely

The exact `systemd-run` invocation:

```bash
systemd-run --user --scope \
  --unit="ffmpeg-${WORKFLOW_ID}-${ACTIVITY_ID}-${ATTEMPT}" \
  -p CPUQuota=80% \
  -p MemoryMax=2G \
  -p MemorySwapMax=0 \
  -p TasksMax=256 \
  <ffmpeg-command>
```

**`--scope` vs. `--unit`:** `--scope` is required so the command runs synchronously in the current context and the cgroup is automatically cleaned up when the command exits. Using `--unit` creates a persistent service that does not auto-clean and is therefore inappropriate for per-Activity isolation.


## D. Per-Shot Ladder Optimization: NILO’s Production Evidence

### D.1 The NILO Method

NILO (Nested Iterative Ladder Optimization), published at ACM MMSys 2026, introduces a **multi-objective optimization framework** that captures both QoE and CDN efficiency during ladder construction. It was evaluated at Netflix using **trace-driven simulations** and an **A/B test in production with over one million users**.

### D.2 The Quantified Results

**NILO reduces storage by approximately 20% and streaming rate by about 2%**, with QoE comparable to highly tuned production ladders. Options exist for greater efficiency gains at the cost of modest QoE degradation.

**The mechanism:** per-shot ladder construction. A 2-hour film with hundreds to thousands of shots cannot be served optimally by a static ladder. Each shot gets a bitrate-resolution pair derived from its complexity, not a single pair for the whole title.

### D.3 Implementation in `PlanOutputs`

`PlanOutputs` must return **a Pareto set**, not a single ladder. The minimum contract in v1 is **two plans**:

1. **`speed_optimized`**: `av1_nvenc` (or `hevc_nvenc` if hardware AV1 is unavailable), larger files, lower encode time.
2. **`storage_optimized`**: `libsvtav1` Preset 4–6, smaller files, higher encode time.

**TCO per plan is mandatory**:

```
TCO = encode_compute_cost + storage_cost + CDN_egress_cost
```

The AV1 savings enter through **storage and CDN**, not through encode compute: AV1 is **−34% to −50% bitrate vs. H.264** and **−20% vs. HEVC** at matched VMAF, so the storage and egress terms shrink by roughly the same proportion. The encode-compute term may be **higher** for `libsvtav1` than for `h264_nvenc`; the Pareto frontier makes that trade-off visible instead of hiding it.


## E. Observability: OTel v2 with Trace Links — The Exact Pattern

### E.1 The Span Relationship Contract

The OTel v2 plugin for the Go SDK **propagates trace context across Temporal boundaries**, so a trace does not fragment into disconnected pieces across Workers and time.

**The critical design rule is about span relationships, not just propagation:**

- The **gRPC request trace** is short-lived. It starts when `CreateJob` is called and ends when the gRPC response is returned.
- The **Workflow/Activity trace** is long-lived. Each Activity execution **starts a new root span with a new trace ID** to avoid long-lived traces that fragment in collectors and sampling pipelines.
- The two are connected by **OTel span links**, not by parent-child. This preserves causality without forcing the short gRPC span to remain open until the Workflow completes.

**Replay-safe span IDs are mandatory.** Temporal Workflows replay, re-executing the same code; a standard Tracer Provider would generate a different random span ID on every replay. `NewReplaySafeTracerProvider` generates span IDs from a deterministic source tied to the Workflow, keeping them stable across retries and replays.

### E.2 Server-Side QoE Proxy Metrics

All QoE metrics are computed **server-side**. No player SDK is required.

| Metric | Labels | Source |
|---|---|---|
| `video_transcode_duration_seconds` | `encoder`, `resolution`, `preset` | Activity end timestamp − start timestamp |
| `video_output_size_bytes` | `profile`, `codec` | S3 object size after upload |
| `video_bitrate_deviation_ratio` | `target_kbps`, `actual_kbps` | `(actual − target) / target` |
| `video_encoder_resource_efficiency` | `encoder`, `resolution` | `output_bitrate_efficiency / cpu_seconds_consumed` — used to calibrate `PlanOutputs` cost model |

**These metrics form a closed loop**: `PlanOutputs` predicts cost → Activity executes → metric records actual cost → the cost model is recalibrated from historical `Attempt` data. This is what turns “cost reporting” into “cost intelligence.”


## F. Worker Tuning: Exact Go Values and Rationale

### F.1 `video-transcode-queue` Activity Worker

```go
worker.Options{
    MaxConcurrentActivityExecutionSize:      12,  // 16-core host, 0.8 core/FFmpeg
    MaxConcurrentWorkflowTaskExecutionSize:  0,   // no Workflow Tasks on this queue
    WorkerStopTimeout:                       30 * time.Second,
}
```

### F.2 `video-control-queue` Workflow Worker

```go
worker.Options{
    MaxConcurrentWorkflowTaskExecutionSize:  50,
    MaxConcurrentActivityExecutionSize:      0,   // no FFmpeg Activities on this queue
    WorkerStopTimeout:                       30 * time.Second,
}
```

**Critical tuning facts:**

- **Do not mix `MaxConcurrentXXXTask` options with Worker tuners**; this produces a Worker initialization error.
- **Poller autoscaling is preferred** over manual poller sizing for the majority of use cases.
- **Priority handling is Temporal-native, not a custom scheduler.** Keep exactly two Task Queues: `video-control-queue` and `video-transcode-queue`. Within the Activity queue, use the same priority key with `transcode-high` fairness weight 2.0 and `transcode-standard` weight 1.0. This weighted-share policy gives high-class work a larger best-effort dispatch share while preserving a positive standard share; it is not strict preemption or a hard SLA. Fairness is partition-local and probabilistic, so CI must exercise saturation and verify both classes progress.


## G. Risks That Remain Real — and Their Exact Mitigations

| Risk | Mitigation (decided) |
|---|---|
| **AV1 hardware quality gap causes visible regression** | `libsvtav1` is the VOD quality reference; `av1_nvenc` is gated behind speed-sensitive profiles and a **VMAF comparison against HEVC baseline** before any profile switches |
| **cgroup v2 unavailable on host** | Verify `stat -fc %T /sys/fs/cgroup` returns `cgroup2fs`; fall back to Docker `--cpus/--memory` only if systemd is absent |
| **Temporal Worker OOM from large payloads** | Activities pass **S3 URIs and metadata only**, never video bytes; payloads < 2 MB; external storage DataConverter for exceptions |
| **Workflow replay breaks after code change** | **Replay Tests in CI** against recorded histories before every Worker deploy; Temporal SDK version pinned |
| **PostgreSQL projection drifts from Temporal state** | Periodic reconciliation job compares `Stage` projections with Workflow state; alert on divergence > 0 |


## H. Final Statement

`video-service` does not need a new architecture. It needs **three execution-layer replacements** — Temporal for durability, cgroup v2 for isolation, AV1 for cost — and **two capability additions** — per-shot `PlanOutputs` for cost intelligence, OTel v2 for trace continuity — all on top of the existing gRPC contract and PostgreSQL product model.

The migration is **incremental, gated, and reversible at every phase**. No phase requires a big-bang cutover. The first production gate — a malformed input being OOM-killed with a clear exit code while other Activities remain healthy — is achievable in **two weeks** and delivers immediate stability value independent of the later phases.