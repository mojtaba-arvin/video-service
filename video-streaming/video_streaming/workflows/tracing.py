"""Opt-in, allowlisted OpenTelemetry for durable workflow boundaries.

Only W3C trace context is propagated. Baggage, arbitrary headers, exception
messages, plans, callback URLs and secret references are never exported.
"""
import atexit
import logging
import os
import queue
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

try:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import SpanProcessor
    from opentelemetry.sdk.trace.export import SpanExportResult
    from opentelemetry.trace import SpanKind, Status, StatusCode
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )
    _OTEL_AVAILABLE = True
except ImportError:
    # The standard gRPC image may omit optional telemetry dependencies. Keep
    # every workflow/servicer importable and make tracing a safe no-op there.
    _OTEL_AVAILABLE = False
    trace = None

    class SpanProcessor:
        pass

    class SpanExportResult:
        SUCCESS = 0

    class SpanKind:
        INTERNAL = 0
        SERVER = 1
        CONSUMER = 2
        PRODUCER = 3

    class StatusCode:
        UNSET = 0
        ERROR = 2

    class Status:
        def __init__(self, status_code, description=None):
            self.status_code = status_code
            self.description = description

    class TraceContextTextMapPropagator:
        @staticmethod
        def extract(_carrier):
            return None

        @staticmethod
        def inject(_carrier, context=None):
            return None


_PROPAGATOR = TraceContextTextMapPropagator()
_PROVIDER = None
_PROVIDER_LOCK = threading.Lock()
_OTLP_MAX_QUEUE_SIZE = 256
_OTLP_MAX_EXPORT_BATCH_SIZE = 64
_OTLP_SCHEDULE_DELAY_MILLIS = 500
_PROCESS_SHUTDOWN_TIMEOUT_SECONDS = 1.0
_LOGGER = logging.getLogger(__name__)
_DROPPED_SPANS = 0
_DROPPED_SPANS_LOCK = threading.Lock()
_ALLOWED_ATTRIBUTES = frozenset({
    "job.id",
    "workflow.id",
    "workflow.version",
    "stage.id",
    "attempt.id",
    "outbox.event_type",
    "dispatch.outcome",
    "error.type",
})
_UUID_ATTRIBUTE_KEYS = frozenset({
    "job.id", "workflow.id", "attempt.id",
})
_UUID_VALUE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_STAGE_VALUE = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")
_TRACEPARENT_VALUE = re.compile(
    r"^[0-9a-f]{2}-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$"
)
_ACTIVE_JOB_ID = ContextVar("video_service_active_job_id", default=None)
_ACTIVE_ATTEMPT_ID = ContextVar("video_service_active_attempt_id", default=None)
_ACTIVE_TRACEPARENT = ContextVar(
    "video_service_active_traceparent", default=None
)
_VERSION_VALUE = re.compile(r"^[0-9][A-Za-z0-9._+-]{0,31}$")
_ERROR_TYPE_VALUE = re.compile(r"^[A-Z][A-Za-z0-9]*(?:Error|Exception)$")
_ALLOWED_OUTBOX_EVENT_TYPES = frozenset({"WORKFLOW_PLAN_DISPATCH"})
_ALLOWED_DISPATCH_OUTCOMES = frozenset({
    "published", "retry", "dead", "cancelled", "lease_lost",
    "dispatched", "completed", "retryable_failure",
    "already_completed", "already_running",
})
_ALLOWED_SPAN_NAMES = frozenset({
    "workflow.operation",
    "workflow.outbox.publish",
    "workflow.stage.execute",
    "workflow.dispatch_plan",
    "workflow.execute_node",
    "workflow.relay_outbox",
    "workflow.reconcile_capacity_deferred_stages",
    "workflow.webhook.deliver",
    "workflow.webhook.secret.resolve",
    "workflow.webhook.signing_secret.resolve",
    "workflow.provider.submit",
    "workflow.provider.status",
    "workflow.provider.cancel",
})


def tracing_enabled():
    if not _OTEL_AVAILABLE:
        return False
    return os.environ.get("WORKFLOW_TRACING_ENABLED", "false").strip().lower() in (
        "1", "true", "yes", "on"
    )


def _otlp_timeout_seconds():
    try:
        timeout = float(os.environ.get("WORKFLOW_OTLP_TIMEOUT_SECONDS", "1.0"))
    except (TypeError, ValueError):
        return 1.0
    return timeout if 0 < timeout <= 5 else 1.0


class _BoundedBatchSpanProcessor(SpanProcessor):
    """Bounded, non-blocking span queue with a daemon exporter worker."""

    def __init__(
        self,
        exporter,
        max_queue_size=256,
        max_export_batch_size=64,
        schedule_delay_millis=500,
    ):
        self._exporter = exporter
        self._max_queue_size = int(max_queue_size)
        self._max_export_batch_size = int(max_export_batch_size)
        self._schedule_delay_seconds = max(0, int(schedule_delay_millis)) / 1000.0
        if (
            self._max_queue_size < 1
            or self._max_export_batch_size < 1
            or self._max_export_batch_size > self._max_queue_size
        ):
            raise ValueError("telemetry queue and batch bounds are invalid")
        self._queue = queue.Queue(maxsize=self._max_queue_size)
        self._shutdown_event = threading.Event()
        self._condition = threading.Condition()
        self._pending = 0
        self._dropped_spans = 0
        self._worker = threading.Thread(
            target=self._run,
            name="workflow-telemetry-export",
            daemon=True,
        )
        self._worker.start()

    @property
    def dropped_spans(self):
        with self._condition:
            return self._dropped_spans

    @property
    def queue_size(self):
        return self._queue.qsize()

    def on_start(self, span, parent_context=None):
        return None

    def on_end(self, span):
        global _DROPPED_SPANS
        if self._shutdown_event.is_set() or not span.context.trace_flags.sampled:
            return
        dropped = 0
        with self._condition:
            try:
                self._queue.put_nowait(span)
            except queue.Full:
                self._dropped_spans += 1
                dropped = self._dropped_spans
                with _DROPPED_SPANS_LOCK:
                    _DROPPED_SPANS += 1
            else:
                self._pending += 1
                self._condition.notify_all()
                return
        # Emit a bounded-cardinality warning without span attributes, IDs,
        # exception messages, callback URLs or other caller-controlled data.
        if dropped == 1 or dropped % 100 == 0:
            _LOGGER.warning(
                "workflow telemetry span queue full; dropped_spans=%d",
                dropped,
            )

    def _run(self):
        while not self._shutdown_event.is_set() or not self._queue.empty():
            try:
                first = self._queue.get(timeout=self._schedule_delay_seconds or 0.01)
            except queue.Empty:
                continue
            batch = [first]
            deadline = time.monotonic() + self._schedule_delay_seconds
            while len(batch) < self._max_export_batch_size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    batch.append(self._queue.get(timeout=remaining))
                except queue.Empty:
                    break
            try:
                result = self._exporter.export(batch)
                if result != SpanExportResult.SUCCESS:
                    _LOGGER.warning("workflow telemetry exporter returned failure")
            except Exception as exc:
                _LOGGER.warning(
                    "workflow telemetry export failed (exception_type=%s)",
                    type(exc).__name__,
                )
            finally:
                for _ in batch:
                    self._queue.task_done()
                with self._condition:
                    self._pending -= len(batch)
                    self._condition.notify_all()

    def force_flush(self, timeout_millis=30000):
        deadline = time.monotonic() + max(0, timeout_millis) / 1000.0
        with self._condition:
            while self._pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
        return True

    def shutdown(self):
        self._shutdown_event.set()
        # The worker is daemonized and the join is bounded even if export is
        # blocked. A stuck collector must never keep the interpreter alive.
        self._worker.join(timeout=max(0.1, self._schedule_delay_seconds + 0.1))
        if not self._worker.is_alive():
            shutdown_thread = threading.Thread(
                target=self._shutdown_exporter,
                name="workflow-telemetry-exporter-shutdown",
                daemon=True,
            )
            shutdown_thread.start()

    def _shutdown_exporter(self):
        try:
            self._exporter.shutdown()
        except Exception as exc:
            _LOGGER.warning(
                "workflow telemetry exporter shutdown failed (exception_type=%s)",
                type(exc).__name__,
            )


def _provider():
    global _PROVIDER
    if _PROVIDER is not None:
        return _PROVIDER
    with _PROVIDER_LOCK:
        if _PROVIDER is not None:
            return _PROVIDER
        from opentelemetry.sdk.trace import TracerProvider
        provider = TracerProvider()
        endpoint = os.environ.get("WORKFLOW_OTLP_ENDPOINT", "").strip()
        if tracing_enabled() and endpoint:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )
            exporter = OTLPSpanExporter(
                endpoint=endpoint,
                timeout=_otlp_timeout_seconds(),
            )
            provider.add_span_processor(
                _BoundedBatchSpanProcessor(
                    exporter,
                    schedule_delay_millis=_OTLP_SCHEDULE_DELAY_MILLIS,
                    max_queue_size=_OTLP_MAX_QUEUE_SIZE,
                    max_export_batch_size=_OTLP_MAX_EXPORT_BATCH_SIZE,
                )
            )
        _PROVIDER = provider
        return _PROVIDER


def configure_tracing(exporter=None):
    """Initialize an in-memory/custom exporter for tests or OTLP for runtime."""
    if not tracing_enabled():
        return False
    if exporter is not None:
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        global _PROVIDER
        with _PROVIDER_LOCK:
            _PROVIDER = provider
    else:
        _provider()
    return True


def tracing_dropped_span_count():
    """Return this process's bounded-queue span-drop counter."""
    with _DROPPED_SPANS_LOCK:
        return _DROPPED_SPANS


def reset_tracing_for_tests():
    """Reset this module's provider and test counters.

    Never call from application code.
    """
    global _PROVIDER, _DROPPED_SPANS
    with _DROPPED_SPANS_LOCK:
        _DROPPED_SPANS = 0
    with _PROVIDER_LOCK:
        if _PROVIDER is not None:
            _PROVIDER.shutdown()
        _PROVIDER = None


def shutdown_tracing():
    """Attempt a best-effort flush without holding process exit on an exporter."""
    global _PROVIDER
    with _PROVIDER_LOCK:
        provider = _PROVIDER
        _PROVIDER = None
    if provider is None:
        return

    def flush_and_shutdown():
        try:
            provider.force_flush(
                timeout_millis=int(_PROCESS_SHUTDOWN_TIMEOUT_SECONDS * 1000)
            )
        except Exception:
            pass
        try:
            provider.shutdown()
        except Exception:
            # Telemetry shutdown must never prevent process termination.
            pass

    # The span exporter runs on a worker thread and a collector can
    # remain blocked even after force_flush times out. Run both operations on a
    # daemon thread and bound the caller's wait; daemonization ensures atexit
    # cannot keep the API/worker process alive when the collector is unhealthy.
    shutdown_thread = threading.Thread(
        target=flush_and_shutdown,
        name="workflow-telemetry-shutdown",
        daemon=True,
    )
    shutdown_thread.start()
    shutdown_thread.join(timeout=_PROCESS_SHUTDOWN_TIMEOUT_SECONDS)


def inject_trace_context():
    """Return only the validated W3C traceparent.

    Vendor state and baggage are excluded.
    """
    if not tracing_enabled():
        return {}
    carrier = {}
    _PROPAGATOR.inject(carrier)
    return {
        key: value for key, value in carrier.items()
        if key == "traceparent" and isinstance(value, str)
    }


def inject_correlation_headers():
    """Return only the stable Job UUID and W3C traceparent for Celery headers."""
    headers = inject_trace_context()
    job_id = _ACTIVE_JOB_ID.get()
    if isinstance(job_id, str) and _UUID_VALUE.fullmatch(job_id):
        headers["job_id"] = job_id
    return headers


def validate_trace_context(headers):
    """Return a validated traceparent carrier, excluding all other metadata."""
    if not tracing_enabled() or not isinstance(headers, dict):
        return {}
    value = headers.get("traceparent")
    if not isinstance(value, str) or len(value) > 256:
        return {}
    extracted = _PROPAGATOR.extract({"traceparent": value})
    span_context = trace.get_current_span(extracted).get_span_context()
    if not span_context.is_valid:
        return {}
    carrier = {}
    _PROPAGATOR.inject(carrier, context=extracted)
    traceparent = carrier.get("traceparent")
    return {"traceparent": traceparent} if isinstance(traceparent, str) else {}


def _safe_attribute_value(key, value):
    if key in _UUID_ATTRIBUTE_KEYS:
        return isinstance(value, str) and bool(_UUID_VALUE.fullmatch(value))
    if key == "stage.id":
        return isinstance(value, str) and bool(_STAGE_VALUE.fullmatch(value))
    if key == "workflow.version":
        return (
            isinstance(value, (str, int))
            and not isinstance(value, bool)
            and bool(_VERSION_VALUE.fullmatch(str(value)))
        )
    if key == "outbox.event_type":
        return isinstance(value, str) and value in _ALLOWED_OUTBOX_EVENT_TYPES
    if key == "dispatch.outcome":
        return isinstance(value, str) and value in _ALLOWED_DISPATCH_OUTCOMES
    if key == "error.type":
        return isinstance(value, str) and bool(_ERROR_TYPE_VALUE.fullmatch(value))
    return False


def _safe_attributes(attributes):
    safe = {}
    if not isinstance(attributes, dict):
        return safe
    for key, value in attributes.items():
        if (
            isinstance(key, str)
            and key in _ALLOWED_ATTRIBUTES
            and _safe_attribute_value(key, value)
        ):
            safe[key] = value
    return safe


def _safe_event_attributes(attributes):
    if not isinstance(attributes, dict):
        return {}
    value = attributes.get("exception.type")
    if isinstance(value, str) and _ERROR_TYPE_VALUE.fullmatch(value):
        return {"exception.type": value}
    return {}


class SafeTaskError(RuntimeError):
    """Trusted constant-message task error that is safe to expose in worker logs."""


class _SafeSpan:
    """Narrow span facade that cannot export caller-controlled event data."""

    def __init__(self, span):
        self._span = span

    def set_attribute(self, key, value):
        safe = _safe_attributes({key: value})
        if key in safe:
            self._span.set_attribute(key, safe[key])

    def add_event(self, name, attributes=None, timestamp=None):
        if name != "exception":
            return
        self._span.add_event(
            "exception",
            _safe_event_attributes(attributes),
            timestamp=timestamp,
        )

    def record_exception(
        self, exception, attributes=None, timestamp=None, escaped=False
    ):
        # Exception messages, stack traces and arbitrary exception attributes
        # are intentionally never recorded.
        return None

    def set_status(self, status, description=None):
        status_code = (
            status.status_code if isinstance(status, Status)
            else StatusCode.UNSET
        )
        self._span.set_status(Status(status_code))

    def get_span_context(self):
        return self._span.get_span_context()

    def is_recording(self):
        return self._span.is_recording()


@contextmanager
def process_context_environment():
    """Return only stable Job/trace identifiers safe for FFmpeg child processes."""
    environment = {}
    job_id = _ACTIVE_JOB_ID.get()
    if isinstance(job_id, str) and _UUID_VALUE.fullmatch(job_id):
        environment["VIDEO_SERVICE_JOB_ID"] = job_id
    attempt_id = _ACTIVE_ATTEMPT_ID.get()
    if isinstance(attempt_id, str) and _UUID_VALUE.fullmatch(attempt_id):
        environment["VIDEO_SERVICE_ATTEMPT_ID"] = attempt_id
    traceparent = _ACTIVE_TRACEPARENT.get()
    if isinstance(traceparent, str) and _TRACEPARENT_VALUE.fullmatch(traceparent):
        environment["TRACEPARENT"] = traceparent
    return environment


def process_correlation_metadata():
    """Return safe correlation fields for S3 metadata/logs, never metric labels."""
    environment = process_context_environment()
    metadata = {}
    job_id = environment.get("VIDEO_SERVICE_JOB_ID")
    traceparent = environment.get("TRACEPARENT")
    if job_id:
        metadata["job_id"] = job_id
    attempt_id = environment.get("VIDEO_SERVICE_ATTEMPT_ID")
    if attempt_id:
        metadata["attempt_id"] = attempt_id
    if traceparent:
        metadata["trace_id"] = traceparent.split("-")[1]
    return metadata


@contextmanager
def workflow_span(name, attributes=None, headers=None, kind=SpanKind.INTERNAL):
    """Create a span using fixed names, typed IDs and redacted event/status data."""
    safe_attributes = _safe_attributes(attributes)
    job_id = safe_attributes.get("job.id")
    if job_id is None and isinstance(headers, dict):
        header_job_id = headers.get("job_id")
        if (
                isinstance(header_job_id, str)
                and _UUID_VALUE.fullmatch(header_job_id)):
            job_id = header_job_id
    job_token = _ACTIVE_JOB_ID.set(job_id or _ACTIVE_JOB_ID.get())
    attempt_id = safe_attributes.get("attempt.id")
    attempt_token = _ACTIVE_ATTEMPT_ID.set(
        attempt_id or _ACTIVE_ATTEMPT_ID.get()
    )
    trace_token = None
    try:
        if not tracing_enabled():
            yield None
            return
        context = None
        if isinstance(headers, dict):
            carrier = {
                key: value for key, value in headers.items()
                if key == "traceparent" and isinstance(value, str)
            }
            if carrier:
                context = _PROPAGATOR.extract(carrier)
                if kind == SpanKind.INTERNAL:
                    kind = SpanKind.CONSUMER
        safe_name = (
            name if isinstance(name, str) and name in _ALLOWED_SPAN_NAMES
            else "workflow.operation"
        )
        tracer = _provider().get_tracer(
            "video_streaming.durable_workflows", "1.0"
        )
        with tracer.start_as_current_span(
            safe_name,
            context=context,
            kind=kind,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            carrier = {}
            _PROPAGATOR.inject(carrier)
            active_traceparent = carrier.get("traceparent")
            if (
                    isinstance(active_traceparent, str)
                    and _TRACEPARENT_VALUE.fullmatch(active_traceparent)):
                trace_token = _ACTIVE_TRACEPARENT.set(active_traceparent)
            for key, value in safe_attributes.items():
                span.set_attribute(key, value)
            try:
                yield _SafeSpan(span)
            except Exception as exc:
                # Do not call record_exception: provider messages/tracebacks may
                # contain callback URLs, credentials or arbitrary customer data.
                span.set_attribute("error.type", type(exc).__name__)
                span.add_event(
                    "exception", {"exception.type": type(exc).__name__}
                )
                span.set_status(Status(StatusCode.ERROR))
                raise
    finally:
        if trace_token is not None:
            _ACTIVE_TRACEPARENT.reset(trace_token)
        _ACTIVE_JOB_ID.reset(job_token)
        _ACTIVE_ATTEMPT_ID.reset(attempt_token)


def _redact_task_exception(exception):
    """Remove exception messages/chains before Celery can log or serialize them.

    The exception class is preserved so Celery autoretry classification keeps
    working; only its user-controlled message and chained context are removed.
    """
    try:
        exception.args = (type(exception).__name__,)
        exception.__cause__ = None
        exception.__context__ = None
        exception.__suppress_context__ = True
    except Exception:
        # Never replace the original exception type or change task retry policy.
        pass


def traced_task(span_name, attributes_builder=None):
    """Wrap a Celery task; consume only traceparent and redact failure messages."""
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            headers = {}
            try:
                from celery import current_task
                request = current_task.request
                if isinstance(request.headers, dict):
                    headers = request.headers
            except (AttributeError, RuntimeError):
                pass
            attributes = (
                attributes_builder(*args, **kwargs)
                if attributes_builder is not None else {}
            )
            try:
                with workflow_span(span_name, attributes, headers=headers):
                    return function(*args, **kwargs)
            except Exception as exc:
                if not isinstance(exc, SafeTaskError):
                    _redact_task_exception(exc)
                raise
        return wrapped
    return decorate


atexit.register(shutdown_tracing)
