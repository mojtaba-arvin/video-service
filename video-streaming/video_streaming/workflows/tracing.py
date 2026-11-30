"""Opt-in, allowlisted OpenTelemetry for durable workflow boundaries.

Only W3C trace context is propagated. Baggage, arbitrary headers, exception
messages, plans, callback URLs and secret references are never exported.
"""
import atexit
import os
from contextlib import contextmanager
from functools import wraps
import threading

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import (
    TraceContextTextMapPropagator,
)

_PROPAGATOR = TraceContextTextMapPropagator()
_PROVIDER = None
_PROVIDER_LOCK = threading.Lock()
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
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )
            exporter = OTLPSpanExporter(
                endpoint=endpoint,
                timeout=_otlp_timeout_seconds(),
            )
            provider.add_span_processor(
                BatchSpanProcessor(
                    exporter,
                    schedule_delay_millis=500,
                    max_queue_size=256,
                    max_export_batch_size=64,
                    export_timeout_millis=int(
                        _otlp_timeout_seconds() * 1000
                    ),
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


def reset_tracing_for_tests():
    """Reset only this module's provider; never call from application code."""
    global _PROVIDER
    with _PROVIDER_LOCK:
        if _PROVIDER is not None:
            _PROVIDER.shutdown()
        _PROVIDER = None

def shutdown_tracing():
    """Best-effort bounded flush for API and worker process termination."""
    global _PROVIDER
    with _PROVIDER_LOCK:
        provider = _PROVIDER
        _PROVIDER = None
    if provider is None:
        return
    try:
        provider.force_flush(timeout_millis=1000)
    except Exception:
        pass
    try:
        provider.shutdown()
    except Exception:
        # Telemetry shutdown must never prevent process termination.
        pass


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
