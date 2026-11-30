"""Opt-in, allowlisted OpenTelemetry for durable workflow boundaries.

Only W3C trace context is propagated. Baggage, arbitrary headers, exception
messages, plans, callback URLs and secret references are never exported.
"""
import atexit
import logging
import os
import queue
from contextlib import contextmanager
from functools import wraps
import threading
import time

from opentelemetry import trace
from opentelemetry.sdk.trace import SpanProcessor
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import (
    TraceContextTextMapPropagator,
)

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


def tracing_enabled():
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
    """Reset only this module's provider and test counters; never call from application code."""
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

    # BatchSpanProcessor exporters run on a worker thread and a collector can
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
    """Return only traceparent/tracestate; baggage and arbitrary headers are excluded."""
    if not tracing_enabled():
        return {}
    carrier = {}
    _PROPAGATOR.inject(carrier)
    return {
        key: value for key, value in carrier.items()
        if key in ("traceparent", "tracestate") and isinstance(value, str)
    }


def _safe_attributes(attributes):
    safe = {}
    for key, value in (attributes or {}).items():
        if key not in _ALLOWED_ATTRIBUTES:
            continue
        if isinstance(value, (str, int, float, bool)):
            safe[key] = value
    return safe


@contextmanager
def workflow_span(name, attributes=None, headers=None, kind=SpanKind.INTERNAL):
    """Create a span with a fixed caller-owned name and strictly allowlisted data."""
    if not tracing_enabled():
        yield None
        return
    context = None
    if isinstance(headers, dict):
        carrier = {
            key: value for key, value in headers.items()
            if key in ("traceparent", "tracestate") and isinstance(value, str)
        }
        if carrier:
            context = _PROPAGATOR.extract(carrier)
            kind = SpanKind.CONSUMER
    tracer = _provider().get_tracer("video_streaming.durable_workflows", "1.0")
    with tracer.start_as_current_span(
        name,
        context=context,
        kind=kind,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        for key, value in _safe_attributes(attributes).items():
            span.set_attribute(key, value)
        try:
            yield span
        except Exception as exc:
            # Do not call record_exception: provider messages/tracebacks may
            # contain callback URLs, credentials or arbitrary customer data.
            span.set_attribute("error.type", type(exc).__name__)
            span.add_event("exception", {"exception.type": type(exc).__name__})
            span.set_status(Status(StatusCode.ERROR))
            raise


def traced_task(span_name, attributes_builder=None):
    """Wrap a Celery task; consume only W3C context from Celery message headers."""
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
            with workflow_span(span_name, attributes, headers=headers):
                return function(*args, **kwargs)
        return wrapped
    return decorate


atexit.register(shutdown_tracing)
