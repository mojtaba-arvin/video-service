"""Opt-in workflow tracing redaction and W3C propagation tests."""
import os
import subprocess
import sys
import time
import unittest
import traceback
from threading import Event
from unittest.mock import patch

from secret_canary_assertions import assert_canary_absent

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from video_streaming.workflows import tracing


class _FailingExporter(SpanExporter):
    def __init__(self):
        self.called = Event()

    def export(self, spans):
        self.called.set()
        raise RuntimeError("CALLBACK_SECRET_CANARY_exporter_message")


class _BlockingExporter(SpanExporter):
    def __init__(self):
        self.started = Event()
        self.release = Event()

    def export(self, spans):
        self.started.set()
        self.release.wait(timeout=10)
        return SpanExportResult.SUCCESS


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

    def test_grpc_import_remains_safe_without_optional_otel_packages(self):
        script = """
import builtins
import os

real_import = builtins.__import__
def import_without_otel(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "opentelemetry" or name.startswith("opentelemetry."):
        raise ModuleNotFoundError("optional telemetry package is absent")
    return real_import(name, globals, locals, fromlist, level)

builtins.__import__ = import_without_otel
os.environ["WORKFLOW_TRACING_ENABLED"] = "true"
from video_streaming.workflows import tracing
assert tracing.tracing_enabled() is False
assert tracing.validate_trace_context({
    "traceparent": "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
}) == {}
with tracing.workflow_span(
    "workflow.stage.execute",
    {
        "job.id": "11111111-1111-4111-8111-111111111111",
        "attempt.id": "22222222-2222-4222-8222-222222222222",
    },
    headers={},
):
    assert tracing.process_context_environment() == {
        "VIDEO_SERVICE_JOB_ID": "11111111-1111-4111-8111-111111111111",
        "VIDEO_SERVICE_ATTEMPT_ID": "22222222-2222-4222-8222-222222222222",
    }
import video_streaming.grpc.servicers.transcode_provider
import video_streaming.workflows.relay
import video_streaming.execution.process_control
import video_streaming.ffmpeg.jit_packaging
"""
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))
        )
        subprocess.run(
            [sys.executable, "-c", script],
            cwd=environment["PYTHONPATH"],
            env=environment,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_only_allowlisted_attributes_are_exported(self):
        with tracing.workflow_span(
            "workflow.dispatch_plan",
            {
                "job.id": "550e8400-e29b-41d4-a716-446655440000",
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
            {"job.id": "550e8400-e29b-41d4-a716-446655440000", "workflow.version": "7"},
        )
        rendered = repr(spans[0])
        for marker in (
            "callback-canary",
            "opaque-reference-canary",
            "password",
            "signing-canary",
        ):
            assert_canary_absent(self, marker, rendered, "exported span attributes")

    def test_traced_task_redacts_exception_before_worker_logging(self):
        secret = "CALLBACK_SECRET_CANARY_task_exception"

        @tracing.traced_task("workflow.execute_node")
        def failing_task():
            raise RuntimeError(secret)

        with self.assertRaises(RuntimeError) as raised:
            failing_task()

        exception = raised.exception
        self.assertEqual(exception.args, ("RuntimeError",))
        self.assertTrue(exception.__suppress_context__)
        rendered_traceback = "".join(
            traceback.format_exception(
                type(exception), exception, exception.__traceback__
            )
        )
        assert_canary_absent(
            self, secret, str(exception), "Celery task exception message"
        )
        assert_canary_absent(
            self, secret, rendered_traceback, "Celery task traceback"
        )

    def test_invalid_celery_job_id_header_is_ignored(self):
        with tracing.workflow_span(
            "workflow.stage.execute",
            headers={"job_id": "not-a-provider-uuid"},
        ):
            process_environment = tracing.process_context_environment()
            correlation_headers = tracing.inject_correlation_headers()
            self.assertNotIn("VIDEO_SERVICE_JOB_ID", process_environment)
            self.assertNotIn("job_id", correlation_headers)
            traceparent_pattern = (
                r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$"
            )
            self.assertRegex(
                process_environment.get("TRACEPARENT", ""),
                traceparent_pattern,
            )
            self.assertRegex(
                correlation_headers.get("traceparent", ""),
                traceparent_pattern,
            )

    def test_trace_context_exports_only_traceparent(self):
        traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"

        def inject_with_untrusted_metadata(carrier):
            carrier.update(
                {
                    "traceparent": traceparent,
                    "tracestate": "vendor=CALLBACK_SECRET_CANARY",
                    "baggage": "callback.secret=CALLBACK_SECRET_CANARY",
                    "authorization": "Bearer CALLBACK_SECRET_CANARY",
                }
            )

        with patch.object(
            tracing._PROPAGATOR,
            "inject",
            side_effect=inject_with_untrusted_metadata,
        ):
            headers = tracing.inject_trace_context()

        self.assertEqual(headers, {"traceparent": traceparent})
        assert_canary_absent(
            self, "CALLBACK_SECRET_CANARY", repr(headers),
            "trace propagation headers",
        )

    def test_process_context_carries_only_scoped_job_attempt_and_trace_ids(self):
        job_id = "11111111-1111-4111-8111-111111111111"
        attempt_id = "22222222-2222-4222-8222-222222222222"
        traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        with tracing.workflow_span(
            "workflow.stage.execute",
            {
                "job.id": job_id,
                "attempt.id": attempt_id,
                "callback.url": "CALLBACK_SECRET_CANARY",
            },
            headers={"traceparent": traceparent},
        ):
            environment = tracing.process_context_environment()
            metadata = tracing.process_correlation_metadata()
            celery_headers = tracing.inject_correlation_headers()
            self.assertEqual(celery_headers["job_id"], job_id)
            self.assertTrue(celery_headers["traceparent"].startswith(
                "00-0123456789abcdef0123456789abcdef-"
            ))
            self.assertEqual(
                set(environment),
                {
                    "VIDEO_SERVICE_JOB_ID",
                    "VIDEO_SERVICE_ATTEMPT_ID",
                    "TRACEPARENT",
                },
            )
            self.assertEqual(environment["VIDEO_SERVICE_JOB_ID"], job_id)
            self.assertEqual(environment["VIDEO_SERVICE_ATTEMPT_ID"], attempt_id)
            self.assertTrue(environment["TRACEPARENT"].startswith(
                "00-0123456789abcdef0123456789abcdef-"
            ))
            self.assertEqual(metadata["job_id"], job_id)
            self.assertEqual(metadata["attempt_id"], attempt_id)
            self.assertEqual(
                metadata["trace_id"], "0123456789abcdef0123456789abcdef"
            )
            self.assertNotIn("CALLBACK_SECRET_CANARY", repr(environment))
            self.assertNotIn("CALLBACK_SECRET_CANARY", repr(metadata))
            self.assertNotIn("CALLBACK_SECRET_CANARY", repr(metadata))
        self.assertEqual(tracing.process_context_environment(), {})

    def test_resumed_producer_span_keeps_kind_and_parent(self):
        from opentelemetry.trace import SpanKind

        traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        with tracing.workflow_span(
            "workflow.outbox.publish",
            headers={"traceparent": traceparent},
            kind=SpanKind.PRODUCER,
        ):
            pass
        spans = self.exporter.get_finished_spans()
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0].kind, SpanKind.PRODUCER)
        self.assertEqual(
            spans[0].context.trace_id,
            int("0123456789abcdef0123456789abcdef", 16),
        )
        self.assertEqual(
            spans[0].parent.span_id,
            int("0123456789abcdef", 16),
        )

    def test_trace_name_values_events_and_status_are_redacted(self):
        secret = "CALLBACK_SECRET_CANARY_6f9a"
        with tracing.workflow_span(
            secret,
            {
                "job.id": secret,
                "workflow.id": secret,
                "stage.id": secret,
                "attempt.id": secret,
                "workflow.version": secret,
                "outbox.event_type": secret,
                "dispatch.outcome": secret,
                "error.type": secret,
            },
        ) as span:
            span.add_event(
                secret,
                {
                    "exception.type": secret,
                    "exception.message": secret,
                    "callback.secret": secret,
                },
            )
            span.add_event(
                "exception",
                {
                    "exception.type": "RuntimeError",
                    "exception.message": secret,
                },
            )
            from opentelemetry.trace import Status, StatusCode

            span.set_status(Status(StatusCode.ERROR, secret))
            span.record_exception(RuntimeError(secret))

        exported = self.exporter.get_finished_spans()[0]
        self.assertEqual(exported.name, "workflow.operation")
        self.assertEqual(dict(exported.attributes), {})
        self.assertEqual(len(exported.events), 1)
        self.assertEqual(exported.events[0].name, "exception")
        self.assertEqual(
            dict(exported.events[0].attributes),
            {"exception.type": "RuntimeError"},
        )
        self.assertIsNone(exported.status.description)
        assert_canary_absent(self, secret, repr(exported), "exported span/event/status")

    def test_w3c_trace_context_propagates_without_baggage(self):
        from opentelemetry import baggage, context

        parent_context = baggage.set_baggage(
            "callback_secret", "baggage-canary"
        )
        token = context.attach(parent_context)
        try:
            with tracing.workflow_span("workflow.dispatch_plan"):
                headers = tracing.inject_trace_context()
                self.assertIn("traceparent", headers)
                self.assertNotIn("baggage", headers)
                with tracing.workflow_span(
                    "workflow.execute_node", headers=headers
                ):
                    pass
        finally:
            context.detach(token)
        spans = {span.name: span for span in self.exporter.get_finished_spans()}
        self.assertEqual(
            spans["workflow.execute_node"].parent.span_id,
            spans["workflow.dispatch_plan"].context.span_id,
        )
        assert_canary_absent(
            self, "baggage-canary", repr(spans["workflow.execute_node"]),
            "exported span context",
        )

    def test_exception_message_and_traceback_are_not_recorded(self):
        try:
            with tracing.workflow_span("workflow.stage.execute"):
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
        assert_canary_absent(self, "canary-secret", repr(span), "exception span")
        assert_canary_absent(self, "callback.invalid", repr(span), "exception span")

    def test_validate_trace_context_accepts_only_valid_traceparent(self):
        traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        headers = tracing.validate_trace_context({
            "traceparent": traceparent,
            "tracestate": "vendor=CALLBACK_SECRET_CANARY",
            "baggage": "callback.secret=CALLBACK_SECRET_CANARY",
            "authorization": "Bearer CALLBACK_SECRET_CANARY",
        })
        self.assertEqual(headers, {"traceparent": traceparent})
        self.assertEqual(
            tracing.validate_trace_context({"traceparent": "not-a-traceparent"}),
            {},
        )
        self.assertEqual(
            tracing.validate_trace_context({
                "traceparent": traceparent + "CALLBACK_SECRET_CANARY",
            }),
            {},
        )
        assert_canary_absent(
            self, "CALLBACK_SECRET_CANARY", repr(headers),
            "validated durable trace context",
        )

    def test_disabled_tracing_emits_no_headers_or_spans(self):
        with patch.dict(os.environ, {"WORKFLOW_TRACING_ENABLED": "false"}):
            self.assertEqual(tracing.inject_trace_context(), {})
            with tracing.workflow_span("workflow.dispatch_plan"):
                pass
        self.assertEqual(self.exporter.get_finished_spans(), ())

    def test_exporter_failure_does_not_change_workflow_outcome(self):
        tracing.reset_tracing_for_tests()
        exporter = _FailingExporter()
        provider = TracerProvider()
        provider.add_span_processor(
            tracing._BoundedBatchSpanProcessor(
                exporter, schedule_delay_millis=1, max_queue_size=8,
                max_export_batch_size=4,
            )
        )
        tracing._PROVIDER = provider
        completed = []
        with tracing.workflow_span("workflow.dispatch_plan"):
            completed.append("business-operation-completed")
        self.assertEqual(completed, ["business-operation-completed"])
        with self.assertLogs(
            "video_streaming.workflows.tracing", level="WARNING"
        ) as captured:
            provider.force_flush(timeout_millis=2000)
            self.assertTrue(exporter.called.wait(2))
        rendered_logs = "\n".join(record.getMessage() for record in captured.records)
        assert_canary_absent(
            self, "CALLBACK_SECRET_CANARY_exporter_message", rendered_logs,
            "exporter logs",
        )
        assert_canary_absent(
            self, "synthetic exporter outage", rendered_logs, "exporter logs"
        )
        tracing.shutdown_tracing()
        self.assertIsNone(tracing._PROVIDER)


    def test_batch_processor_queue_is_bounded_and_span_creation_is_nonblocking(self):
        tracing.reset_tracing_for_tests()
        exporter = _BlockingExporter()
        provider = TracerProvider()
        processor = tracing._BoundedBatchSpanProcessor(
            exporter,
            schedule_delay_millis=10,
            max_queue_size=8,
            max_export_batch_size=1,
        )
        provider.add_span_processor(processor)
        tracing._PROVIDER = provider

        with tracing.workflow_span("workflow.stage.execute"):
            pass
        self.assertTrue(exporter.started.wait(2))

        started = time.perf_counter()
        with self.assertLogs(level="WARNING") as captured:
            for index in range(50):
                with tracing.workflow_span(
                    "workflow.stage.execute",
                    {"job.id": "synthetic-{}".format(index)},
                ):
                    pass
        elapsed = time.perf_counter() - started

        self.assertLess(elapsed, 0.5)
        self.assertLessEqual(processor.queue_size, 8)
        self.assertGreater(processor.dropped_spans, 0)
        self.assertGreater(tracing.tracing_dropped_span_count(), 0)
        self.assertTrue(
            any(
                "workflow telemetry span queue full" in record.getMessage()
                for record in captured.records
            ),
            "queue overflow must be observable without exporting identifiers",
        )
        self.assertFalse(
            any("synthetic-" in record.getMessage() for record in captured.records),
            "queue overflow logs must not include Job identifiers",
        )
        exporter.release.set()
        self.assertTrue(provider.force_flush(timeout_millis=3000))
        provider.shutdown()
        tracing._PROVIDER = None

    def test_shutdown_returns_within_deadline_when_exporter_is_blocked(self):
        tracing.reset_tracing_for_tests()
        exporter = _BlockingExporter()
        provider = TracerProvider()
        provider.add_span_processor(
            tracing._BoundedBatchSpanProcessor(
                exporter,
                schedule_delay_millis=10,
                max_queue_size=8,
                max_export_batch_size=1,
            )
        )
        tracing._PROVIDER = provider

        with tracing.workflow_span("workflow.dispatch_plan"):
            pass
        self.assertTrue(exporter.started.wait(2))

        started = time.perf_counter()
        tracing.shutdown_tracing()
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.5)
        self.assertIsNone(tracing._PROVIDER)

        # Let the daemon shutdown worker finish after the simulated collector
        # recovers; it must not be required for the caller's bounded return.
        exporter.release.set()
        time.sleep(0.05)

    def test_process_exit_is_not_held_by_a_blocked_exporter(self):
        script = r'''
import threading
import traceback
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from video_streaming.workflows import tracing

started = threading.Event()
release = threading.Event()

class BlockingExporter(SpanExporter):
    def export(self, spans):
        started.set()
        release.wait(timeout=30)
        return SpanExportResult.SUCCESS

provider = TracerProvider()
provider.add_span_processor(tracing._BoundedBatchSpanProcessor(
    BlockingExporter(),
    schedule_delay_millis=10,
    max_queue_size=8,
    max_export_batch_size=1,
))
tracing._PROVIDER = provider
with tracing.workflow_span("workflow.dispatch_plan"):
    pass
if not started.wait(2):
    raise SystemExit("blocking exporter did not start")
tracing.shutdown_tracing()
'''
        completed = subprocess.run(
            [sys.executable, "-c", script],
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            msg="child process failed: {}".format(completed.stderr[-2000:]),
        )

    def test_shutdown_flush_is_best_effort_and_resets_provider(self):
        with tracing.workflow_span("workflow.dispatch_plan"):
            pass
        tracing.shutdown_tracing()
        self.assertIsNone(tracing._PROVIDER)


if __name__ == "__main__":
    unittest.main()
