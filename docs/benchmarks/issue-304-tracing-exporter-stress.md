# Workflow tracing exporter stress acceptance

- **Status:** Repository-level stress tests added; exact-head CI and deployment evidence pending
- **Tracking:** Issue [#304](https://github.com/mojtaba-arvin/video-service/issues/304)
- **Implementation:** [PR #303](https://github.com/mojtaba-arvin/video-service/pull/303)
- **Safety boundary:** tracing is opt-in; PostgreSQL/outbox/Celery state remains authoritative

## Configured bounds

The OTLP implementation uses these explicit bounds:

| Setting | Value |
|---|---:|
| Export timeout | 1 second by default; accepted configuration is capped at 5 seconds |
| Custom processor queue | 256 spans |
| Export batch | 64 spans |
| Scheduled export delay | 500 ms |
| Process-exit telemetry wait | 1 second |

The custom bounded processor is asynchronous. A full queue drops the newest diagnostic span, increments the process-local counter exposed by `tracing.tracing_dropped_span_count()`, and emits a rate-limited warning with only the count (no span/Job identifiers or exception message). Regression tests verify the queue bound, counter and redacted warning. It must not block span creation, PostgreSQL commits, outbox acknowledgements, Celery task execution, retry or cancellation. Trace loss is not workflow loss. The trace pipeline is not the source of truth for Job/Workflow state.

## Reproduction

Run the deterministic tracing tests in both supported regression environments:

```sh
PYTHONPATH=video-streaming python -m unittest discover \
  -s video-streaming/tests -p 'test_workflow_tracing.py' -v
```

Run the real PostgreSQL/Redis/Celery integration suite with the same environment variables and service topology used by `.github/workflows/ci.yml`:

```sh
PYTHONPATH=video-streaming \
WORKFLOW_DATABASE_URL=postgresql+psycopg2://postgres:postgres@localhost:5432/workflows \
WORKFLOW_TEST_BROKER_URL=redis://127.0.0.1:6379/5 \
WORKFLOW_TEST_RESULT_BACKEND=redis://127.0.0.1:6379/6 \
CELERY_BROKER_URL=redis://127.0.0.1:6379/5 \
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/6 \
python -m unittest discover -s video-streaming/tests \
  -p 'test_workflow_redis_celery.py' -v
```

The integration test records three raw outbox-to-terminal latency samples for each mode: tracing disabled, healthy in-memory exporter, and failing exporter. It prints a JSON `WORKFLOW_TRACING_LATENCY_REPORT` containing raw samples plus p50/p95. The failing mode also exercises one outbox retry, a cancelled Job that must not publish, and successful Celery task completion. These measurements are diagnostic CI samples, not production SLOs or a throughput claim.

The tracing unit tests saturate a deliberately small queue while an exporter is blocked, assert span creation remains non-blocking and the queue stays within its configured capacity, and verify bounded shutdown. A subprocess test confirms a blocked exporter cannot hold interpreter exit beyond the test deadline.

## Evidence boundary and remaining deployment work

- The in-memory healthy/failing exporters exercise processor behavior; they are not a real OTLP collector, TLS/auth, DNS/network outage, or production sink.
- The subprocess test validates Python process exit behavior, not a deployed systemd/container orchestrator grace-period configuration.
- Staging collector TLS/auth/sampling, sink-side redaction, alert delivery, measured baseline, process-manager grace periods and rollback remain under #212/#215.
- No throughput gain, production availability improvement, or SLO is claimed from synthetic CI samples.
