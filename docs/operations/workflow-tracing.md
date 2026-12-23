# Durable workflow tracing

**Status:** repository-side opt-in instrumentation foundation; not deployed collector acceptance.

## Configuration

Tracing is disabled by default. To enable it in an isolated environment, set:

- `WORKFLOW_TRACING_ENABLED=true`
- `WORKFLOW_OTLP_ENDPOINT=https://collector.example.internal/v1/traces`
- `WORKFLOW_OTLP_TIMEOUT_SECONDS=1.0` (bounded to 5 seconds maximum)

The OTLP exporter uses the vendor-neutral OTLP/HTTP protocol. Do not put credentials, signed URLs, or customer data in the endpoint. Keep exporter access on an internal network and configure transport authentication/TLS outside this application. A missing endpoint produces local spans without exporting them; it does not change durable workflow behavior.

## Propagation and redaction

Internal Celery headers carry only the stable provider `job_id` and validated W3C `traceparent`. Callback HTTP requests carry the validated `traceparent`; their existing body-level `request_id` remains the stable Job identity. `tracestate`, baggage and arbitrary message headers are excluded. Provider gRPC admission validates the incoming `traceparent`, stores only that allowlisted value in durable Job/outbox state, and the relay resumes the same trace after the PostgreSQL handoff. Span names are fixed by code, not derived from user input.

The current allowlist is limited to:

- `job.id`, `workflow.id`, `workflow.version`, `stage.id`, `attempt.id`
- `outbox.event_type`, `dispatch.outcome`
- `error.type` (exception class only)

Never add plan payloads/fingerprints, task arguments, tenant/customer metadata, callback URLs, signed URLs, bearer tokens, secret references, ciphertext, wrapped DEKs, or arbitrary exception text. The instrumentation deliberately does not call `record_exception`; it emits only a bounded exception-class event and error status.

The provider Submit, Status and Cancel gRPC operations create fixed server spans. Submit persists the child span's validated traceparent rather than the caller's parent span ID. The provider-issued Job UUID is the stable request/job identity. The validated traceparent is persisted in Job metadata and the initial outbox row; the shared follow-up-dispatch builder copies the validated Job context into capacity wake-ups, continuations, retries and reconciliation dispatches. The relay resumes that trace and publishes only the stable `job_id` and child `traceparent` in Celery headers; the existing task arguments continue to carry their versioned plan references. Task wrappers and nested Stage/Attempt spans retain the Job and Attempt IDs.

While a Stage/Attempt span is active, the process supervisor clears any inherited correlation variables and supplies only `VIDEO_SERVICE_JOB_ID`, `VIDEO_SERVICE_ATTEMPT_ID` and `TRACEPARENT` to FFmpeg/FFprobe child processes. A structured process-start log records `job_id`, `attempt_id` and `trace_id`; these IDs are log fields, never metric labels. S3 ArtifactStore uploads and durable publication uploads add only `job_id`, `attempt_id` and `trace_id` to object metadata. Durable and legacy callback adapters send the active W3C `traceparent` header; callback signatures and idempotency headers remain unchanged.

The current implementation wraps durable outbox relay, plan dispatch, node execution and expired-attempt reconciliation Celery task boundaries. It adds nested Stage/Attempt execution spans plus separate webhook destination-secret resolution, signing-secret resolution and webhook transport spans. Relay publication propagates the active trace context to the dispatch task; dispatch and node retries propagate it to child tasks. If the optional OpenTelemetry SDK/exporter packages are absent, the gRPC, relay and process-control modules remain importable; tracing becomes a no-op while the Job/Attempt process identifiers remain available.

## Exporter failure and lifecycle

The OTLP exporter runs behind the OpenTelemetry batch span processor with bounded queue size, batch size, export timeout and best-effort process-exit flush. Exporter errors are isolated by the batch processor and never become a dependency for PostgreSQL commits, outbox acknowledgement, task execution or retry decisions. Do not add exporter calls to transaction-critical code or make business outcomes depend on export success.

The module registers a bounded best-effort flush/shutdown with Python process exit. The actual API server/worker process managers still need deployment-level verification that their termination grace periods exceed the configured export timeout; no collector availability is assumed.

## Verification boundary

The in-memory tests verify attribute allowlisting, exception-message suppression, disabled-by-default behavior, parent/child propagation, exporter-failure isolation and bounded shutdown. The real Redis/Celery integration suite verifies W3C trace context survives relay publication, broker serialization, plan dispatch and node execution. CI/in-memory export is not proof of a deployed collector, TLS/auth policy, sampling behavior, exporter outage behavior under load, or actual sink redaction. Those remain under #215/#212. Remaining #249 acceptance is load-level exporter failure validation and deployment-level process-manager/collector verification.
