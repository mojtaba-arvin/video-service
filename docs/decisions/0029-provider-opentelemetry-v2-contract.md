# ADR 0029 — Provider OpenTelemetry v2 semantic contract

- **Status:** Accepted telemetry contract; Go runtime instrumentation and collector-backed production rollout remain pending
- **Date:** 2026-12-26
- **Scope:** This repository's Transcode Provider only
- **Related:** ADRs [0002](0002-durable-workflow-state-and-typed-operations.md), [0006](0006-reliability-and-observability-as-cross-cutting-constraints.md), [0017](0017-celery-attempt-lease-worker-integration.md), [0023](0023-greenfield-video-intelligence-analysis-engine.md), Issue [#687](https://github.com/mojtaba-arvin/video-service/issues/687)
- **Implementation sequence:** [Provider Runtime Migration Plan](../architecture/provider-runtime-migration.md)

## Context

The provider already has opt-in OpenTelemetry tracing for durable workflow boundaries. The current implementation uses an allowlisted span-name/attribute surface, W3C traceparent propagation, a bounded non-blocking OTLP exporter queue, redacted error metadata and optional SDK dependencies. It deliberately excludes baggage, arbitrary headers, exception messages, plans, callback URLs and secret references.

The post-v0.2.1 migration names OTel v2 as a provider target. "OTel v2" is the provider's semantic telemetry contract version; it does not mean upgrading the OpenTelemetry SDK/API to a hypothetical major version 2. The current Python test dependencies pin OpenTelemetry 1.36.0. The target Go runtime may use a different SDK release while preserving this contract.

The Analysis Engine has separate observability ownership. The provider must not import Engine-specific queues, attributes, dashboards, credentials or SLO definitions.

## Decision

### 1. Contract version and resource identity

- The provider telemetry contract is version `2`, independently versioned from the OpenTelemetry SDK.
- Every resource identifies `service.name=video-service`, the immutable `service.version`/image version, `deployment.environment.name`, and `video_service.telemetry.contract_version=2`.
- SDK language/version and exporter identity use standard OTel resource attributes.
- Provider and Analysis Engine telemetry remain independently owned; trace context may cross the public gRPC boundary, but provider credentials, collectors and operational dashboards are not implicitly shared.

### 2. Trace propagation

- Propagate only a validated W3C `traceparent` across provider gRPC calls, Temporal Workflow/Activity headers and child media processes.
- Do not propagate baggage, arbitrary HTTP/gRPC metadata, vendor-specific state or caller-controlled headers.
- A missing or invalid traceparent creates a new trace; it must not reject a valid Job.
- The gRPC request span is short-lived and ends with the response. Long-lived Workflow/Activity execution must not keep that request span open as a parent. Each Activity execution starts a new root span with a new trace ID and links to the originating gRPC/Workflow context; retries and replay preserve causal links without reusing trace IDs as Job/Attempt identities. Use the Temporal Go SDK's replay-safe tracing integration so replay does not generate unstable span identities.
- Trace export failure, queue saturation or collector outage must never fail, delay or change the durable Job/Workflow/Attempt outcome.

### 3. Span model and allowlisted attributes

Use fixed span names and bounded typed attributes for these provider boundaries:

1. gRPC server operations: Submit, Status, Cancel and capability lookup.
2. Job admission and durable dispatch.
3. Temporal provider Workflow execution.
4. Provider Activity/Stage execution and durable Attempt claim/complete.
5. Attempt process/cgroup execution and FFmpeg operation.
6. Artifact upload, read-back verification and publication.
7. Callback delivery and reconciliation.

Trace attributes may include only validated, allowlisted values:

- Stable UUIDs: `job.id`, `workflow.id`, `attempt.id`.
- Bounded identifiers: `stage.id`, `workflow.version`.
- Bounded enums: `provider.operation`, `provider.codec`, `provider.packaging`, `provider.resource_profile`, `provider.outcome`, `dispatch.outcome`, `error.type`.
- Standard OTel service/resource attributes.

The provider must not export tenant IDs, input/output object keys, bucket names, local file paths, signed URLs, webhook URLs, secret references, credentials, raw media metadata, arbitrary request fields, exception messages, stack traces or unrestricted exception attributes. Job/Workflow/Attempt IDs may appear on traces and structured logs where required for incident correlation; they must never be metric dimensions.

### 4. Metrics and cardinality

In addition to the provider lifecycle instruments below, the runtime records server-side QoE proxies: transcode duration, output size, bitrate-deviation distribution and encoder resource efficiency. These are histograms/counters with bounded dimensions such as encoder family, resolution class, preset class, codec, packaging and output type. Actual/target bitrate values are observations, not metric labels. The metric set must not use arbitrary numeric bitrate values, tenant IDs, object keys or other caller-controlled values as dimensions.

Use monotonic counters and histograms with explicit units. The initial bounded metric set is:

| Instrument | Type/unit | Allowed dimensions |
|---|---|---|
| `provider.jobs.accepted` | Counter, `{job}` | outcome, bounded operation |
| `provider.jobs.terminal` | Counter, `{job}` | terminal state, bounded error type |
| `provider.activities.attempts` | Counter, `{attempt}` | operation, resource profile, outcome |
| `provider.activity.duration` | Histogram, seconds | operation, resource profile, outcome |
| `provider.queue.wait` | Histogram, seconds | bounded queue class, outcome |
| `provider.output.bytes` | Histogram, bytes | artifact type, codec, packaging |
| `provider.resource.cpu_time` | Histogram, seconds | operation, resource profile |
| `provider.resource.gpu_time` | Histogram, seconds | operation, bounded configured hardware class (never device ID/model string) |
| `provider.cgroup.limit_events` | Counter, `{event}` | controller, bounded outcome |
| `provider.telemetry.dropped_spans` | Counter, `{span}` | service instance class only |

No metric may include Job, Workflow, Stage, Attempt, Artifact, tenant, user, URI, bucket, key, file path, error message or other unbounded/caller-controlled values as a label. Histograms use fixed, reviewed bucket boundaries; do not create a new instrument or label from request data.

### 5. Structured logs and redaction

- Logs are structured and include `trace_id`, `span_id`, stable Job/Attempt correlation where operationally required, bounded operation/outcome/error type and immutable image version.
- Logs never include secret values/references, callback URLs, signed URLs, raw object keys, media payloads, authorization headers, exception messages or stack traces from untrusted operations.
- Security/audit records remain separate from telemetry. Telemetry is not the authoritative audit ledger for admission, quota, cancellation or artifact publication.
- Correlation metadata attached to S3 objects follows the same allowlist and is not reused as a metric label.

### 6. Exporter behavior

- Use OTLP with a bounded queue and bounded batch size. Export is asynchronous and non-blocking with finite timeout and shutdown budgets.
- Queue overflow increments a bounded dropped-span counter and emits a redacted warning; it never blocks the media process or workflow state transition.
- Collector unavailability, exporter exception or flush timeout is non-fatal. The worker must still terminate cleanly.
- Sampling is explicit and versioned; errors and terminal state transitions retain sufficient trace evidence without exporting sensitive data.
- The target Go worker must preserve these behaviors rather than adopting an unbounded synchronous exporter.

## Verification

- Unit tests use an in-memory exporter to assert fixed span names, allowlisted attributes, W3C traceparent propagation, Activity root-span/link relationships, replay-stable span identity and redaction.
- Collector-backed CI asserts OTLP export, bounded-cardinality metric labels, metric units/buckets, exporter outage behavior, queue saturation and bounded shutdown.
- Negative tests inject tenant IDs, URLs, object keys, secret references, arbitrary headers and exception messages and prove they are absent from spans/logs/metrics.
- Temporal replay and Activity retry tests prove trace correlation is preserved through span links without reusing trace IDs as business identities.
- QoE proxy metrics assert fixed units/buckets and prove raw bitrate values, identifiers and caller-controlled data never become labels.
- CI telemetry evidence is repository evidence only; it does not claim production SLOs or external collector availability.

## Consequences

The provider receives one stable telemetry contract across the Celery legacy drain and the Temporal/Go target. The SDK may change without changing the contract. Cardinality and redaction remain enforceable, and telemetry failure cannot corrupt or stall durable media execution.
