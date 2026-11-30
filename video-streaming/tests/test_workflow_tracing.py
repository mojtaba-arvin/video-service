"""Opt-in workflow tracing redaction and W3C propagation tests."""
import os
import unittest
from threading import Event
from unittest.mock import patch

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from video_streaming.workflows import tracing


class _FailingExporter(SpanExporter):
    def __init__(self):
        self.called = Event()

    def export(self, spans):
        self.called.set()
        raise RuntimeError("synthetic exporter outage")


class WorkflowTracingTests(unittest.TestCase):
    def setUp(self):
        tracing.reset_tracing_for_tests()
        self.enabled = patch.dict(
            os.environ, {"WORKFLOW_TRACING_ENABLED": "true"}
        )
        self.enabled.start()
        self.exporter = InMemorySpanExporter()
        self.provider = TracerProvider()
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        tracing._PROVIDER = self.provider

    def tearDown(self):
        tracing.reset_tracing_for_tests()
        self.enabled.stop()

    def test_only_allowlisted_attributes_are_exported(self):
        with tracing.workflow_span(
            "workflow.test",
            {
                "job.id": "job-123",
                "workflow.version": "7",
                "callback.secret": "callback-canary",
                "secret_ref": "opaque-reference-canary",
                "http.url": "https://user:password@example.invalid/hook",
                "exception.message": "signing-canary",
            },
        ):
            pass
        spans = self.exporter.get_finished_spans()
        self.assertEqual(len(spans), 1)
        self.assertEqual(
            spans[0].attributes,
            {"job.id": "job-123", "workflow.version": "7"},
        )
        rendered = repr(spans[0])
        for marker in (
            "callback-canary",
            "opaque-reference-canary",
            "password",
            "signing-canary",
        ):
            self.assertNotIn(marker, rendered)

    def test_w3c_trace_context_propagates_without_baggage(self):
        from opentelemetry import baggage, context

        parent_context = baggage.set_baggage(
            "callback_secret", "baggage-canary"
        )
        token = context.attach(parent_context)
        try:
            with tracing.workflow_span("workflow.parent"):
                headers = tracing.inject_trace_context()
                self.assertIn("traceparent", headers)
                self.assertNotIn("baggage", headers)
                with tracing.workflow_span(
                    "workflow.child", headers=headers
                ):
                    pass
        finally:
            context.detach(token)
        spans = {span.name: span for span in self.exporter.get_finished_spans()}
        self.assertEqual(
            spans["workflow.child"].parent.span_id,
            spans["workflow.parent"].context.span_id,
        )
        self.assertNotIn("baggage-canary", repr(spans["workflow.child"]))

    def test_exception_message_and_traceback_are_not_recorded(self):
        try:
            with tracing.workflow_span("workflow.failure"):
                raise RuntimeError("https://callback.invalid/?token=canary-secret")
        except RuntimeError:
            pass
        span = self.exporter.get_finished_spans()[0]
        self.assertEqual(span.attributes["error.type"], "RuntimeError")
        self.assertEqual(len(span.events), 1)
        self.assertEqual(
            span.events[0].attributes,
            {"exception.type": "RuntimeError"},
        )
        self.assertNotIn("canary-secret", repr(span))
        self.assertNotIn("callback.invalid", repr(span))

    def test_disabled_tracing_emits_no_headers_or_spans(self):
        with patch.dict(os.environ, {"WORKFLOW_TRACING_ENABLED": "false"}):
            self.assertEqual(tracing.inject_trace_context(), {})
            with tracing.workflow_span("workflow.disabled"):
                pass
        self.assertEqual(self.exporter.get_finished_spans(), ())

    def test_exporter_failure_does_not_change_workflow_outcome(self):
        tracing.reset_tracing_for_tests()
        exporter = _FailingExporter()
        provider = TracerProvider()
        provider.add_span_processor(
            BatchSpanProcessor(
                exporter, schedule_delay_millis=1, export_timeout_millis=1000
            )
        )
        tracing._PROVIDER = provider
        completed = []
        with tracing.workflow_span("workflow.exporter_outage"):
            completed.append("business-operation-completed")
        self.assertEqual(completed, ["business-operation-completed"])
        provider.force_flush(timeout_millis=2000)
        self.assertTrue(exporter.called.wait(2))
        tracing.shutdown_tracing()
        self.assertIsNone(tracing._PROVIDER)

    def test_shutdown_flush_is_best_effort_and_resets_provider(self):
        with tracing.workflow_span("workflow.shutdown"):
            pass
        tracing.shutdown_tracing()
        self.assertIsNone(tracing._PROVIDER)


if __name__ == "__main__":
    unittest.main()
