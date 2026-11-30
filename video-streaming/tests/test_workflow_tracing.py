"""Opt-in workflow tracing redaction and W3C propagation tests."""
import unittest
from unittest.mock import patch

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from video_streaming.workflows import tracing


class WorkflowTracingTests(unittest.TestCase):
    def setUp(self):
        tracing.reset_tracing_for_tests()
        self.enabled = patch.object(
            tracing.settings, "WORKFLOW_TRACING_ENABLED", True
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
        with context.attach(parent_context):
            with tracing.workflow_span("workflow.parent"):
                headers = tracing.inject_trace_context()
                self.assertIn("traceparent", headers)
                self.assertNotIn("baggage", headers)
                with tracing.workflow_span(
                    "workflow.child", headers=headers
                ):
                    pass
            context.detach(context.get_current()) if False else None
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
        with patch.object(tracing.settings, "WORKFLOW_TRACING_ENABLED", False):
            self.assertEqual(tracing.inject_trace_context(), {})
            with tracing.workflow_span("workflow.disabled"):
                pass
        self.assertEqual(self.exporter.get_finished_spans(), [])


if __name__ == "__main__":
    unittest.main()
