# Durable workflow tracing

**Status:** repository-side opt-in instrumentation foundation; not deployed collector acceptance.

## Configuration

Tracing is disabled by default. To enable it in an isolated environment, set:

- `WORKFLOW_TRACING_ENABLED=true`
- `WORKFLOW_OTLP_ENDPOINT=https://collector.example.internal/v1/traces`
- `WORKFLOW_OTLP_TIMEOUT_SECONDS=1.0` (bounded to 5 seconds maximum)

The OTLP exporter uses the vendor-neutral OTLP/HTTP protocol. Do not put credentials, signed URLs, or customer data in the endpoint. Keep exporter access on an internal network and configure transport authentication/TLS outside this application. A missing endpoint produces local spans without exporting them; it does not change durable workflow behavior.

## Propagation and redaction

Only W3C `traceparent` and `tracestate` are propagated through Celery headers. Baggage and arbitrary message headers are excluded. Span names are fixed by code, not derived from user input.

The current allowlist is limited to:

- `job.id`, `workflow.id`, `workflow.version`, `stage.id`
- `outbox.event_type`
- `error.type` (exception class only)

Never add plan payloads/fingerprints, task arguments, tenant/customer metadata, callback URLs, signed URLs, bearer tokens, secret references, ciphertext, wrapped DEKs, or arbitrary exception text. The instrumentation deliberately does not call `record_exception`; it emits only a bounded exception-class event and error status.

The current implementation wraps durable outbox relay, plan dispatch, node execution and expired-attempt reconciliation Celery task boundaries. It adds nested Stage/Attempt execution spans plus separate webhook destination-secret resolution, signing-secret resolution and webhook transport spans. Relay publication propagates the active trace context to the dispatch task; dispatch and node retries propagate it to child tasks.

## Exporter failure and lifecycle

The OTLP exporter runs behind the OpenTelemetry batch span processor with bounded queue size, batch size, export timeout and best-effort process-exit flush. Exporter errors are isolated by the batch processor and never become a dependency for PostgreSQL commits, outbox acknowledgement, task execution or retry decisions. Do not add exporter calls to transaction-critical code or make business outcomes depend on export success.

The module registers a bounded best-effort flush/shutdown with Python process exit. The actual API server/worker process managers still need deployment-level verification that their termination grace periods exceed the configured export timeout; no collector availability is assumed.

## Verification boundary

The in-memory tests verify attribute allowlisting, exception-message suppression, disabled-by-default behavior and trace-context propagation without baggage. CI/in-memory export is not proof of a deployed collector, TLS/auth policy, sampling behavior, exporter outage behavior under load, or actual sink redaction. Those remain under #215/#212. The remaining work in #249 includes explicit Stage/Attempt spans, webhook delivery/secret-resolution outcome spans, real Celery serialization/broker propagation coverage, exporter-failure isolation tests, and complete process shutdown/flush wiring.
