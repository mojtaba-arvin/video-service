"""Regression tests ensuring sensitive task and callback values stay out of logs."""

import importlib.util
import logging
import unittest
from unittest.mock import Mock, patch

from video_streaming.security.webhook_signing import (
    DELIVERY_ID_HEADER, SIGNATURE_HEADER, TIMESTAMP_HEADER,
    stable_delivery_id, verify_webhook_signature,
)


_HAS_LOGGING_RUNTIME = all(
    importlib.util.find_spec(module_name) is not None
    for module_name in ("celery", "boto3", "botocore", "urllib3")
)

if _HAS_LOGGING_RUNTIME:
    from video_streaming.core.tasks.base import BaseTask
    from video_streaming.core.services.s3 import S3Service
    from video_streaming.ffmpeg.tasks.mixins.call_webhook import CallWebhookMixin
    class _DummyTask(BaseTask):
        name = "tests.sensitive_logging"

        def run(self, *args, **kwargs):
            return "ok"

    class _Cache:
        def get(self, key):
            return {"reference_id": "test-reference"}

    class _WebhookTask(CallWebhookMixin):
        cache = _Cache()
        logger = logging.getLogger("tests.webhook_logging")


@unittest.skipUnless(
    _HAS_LOGGING_RUNTIME,
    "Celery, Boto3 and runtime dependencies are installed in the VOD integration job",
)
class SensitiveLoggingTests(unittest.TestCase):

    def test_celery_task_arguments_are_not_logged(self):
        secret = "signed-storage-secret"
        signing_secret = "synthetic-webhook-signing-secret"
        with self.assertLogs(
                "video_streaming.core.tasks.base", level="INFO") as captured:
            # Test our logging wrapper without depending on a configured
            # Celery request stack or an installed message broker.
            with patch("celery.app.task.Task.__call__", return_value="ok"):
                result = _DummyTask()(
                    "input.mp4",
                    webhook_url="https://callback.invalid/hook?token={}".format(
                        secret
                    ),
                    signing_secret=signing_secret,
                )

        self.assertEqual(result, "ok")
        self.assertEqual(len(captured.records), 1)
        self.assertEqual(
            captured.records[0].task_name,
            "tests.sensitive_logging",
        )
        rendered = "\\n".join(captured.output)
        self.assertNotIn(secret, rendered)
        self.assertNotIn(signing_secret, rendered)
        self.assertNotIn("webhook_url", rendered)
        self.assertNotIn("signing_secret", rendered)

    def test_webhook_query_credentials_are_not_logged(self):
        secret = "callback-token-secret"
        signing_secret = "synthetic-callback-signing-secret"
        url = "https://callback.invalid/hook?token={}".format(secret)
        response = Mock()
        response.status = 204
        response.reason = "No Content"

        with patch(
                "video_streaming.ffmpeg.tasks.mixins.call_webhook.request_webhook",
                return_value=response) as transport:
            with self.assertLogs("tests.webhook_logging", level="INFO") as captured:
                result = _WebhookTask().call_webhook(
                    "job-123", webhook_url=url, signing_secret=signing_secret,
                    delivery_stage_key="p0",
                )

        self.assertTrue(result)
        rendered = "\\n".join(captured.output)
        self.assertEqual(len(captured.records), 1)
        self.assertEqual(captured.records[0].http_status, 204)
        self.assertEqual(captured.records[0].request_id, "job-123")
        self.assertNotIn(secret, rendered)
        self.assertNotIn(signing_secret, rendered)
        self.assertNotIn(url, rendered)
        self.assertEqual(transport.call_args.args[0], url)
        response.close.assert_called_once_with()

    def test_signed_legacy_callback_signs_exact_transmitted_bytes(self):
        secret = "s" * 48
        response = Mock()
        response.status = 204
        response.reason = "No Content"
        url = "https://callback.invalid/hook"

        with patch(
                "video_streaming.ffmpeg.tasks.mixins.call_webhook.request_webhook",
                return_value=response) as transport:
            result = _WebhookTask().call_webhook(
                "job-signed", webhook_url=url,
                signing_secret=secret, delivery_stage_key="p0",
            )

        self.assertTrue(result)
        body = transport.call_args.kwargs["body"]
        headers = transport.call_args.kwargs["headers"]
        self.assertIsInstance(body, bytes)
        self.assertEqual(headers[DELIVERY_ID_HEADER],
                         stable_delivery_id("job-signed", "p0"))
        self.assertTrue(headers[SIGNATURE_HEADER].startswith("v1="))
        self.assertTrue(verify_webhook_signature(
            secret, headers[TIMESTAMP_HEADER], headers[DELIVERY_ID_HEADER],
            body, headers[SIGNATURE_HEADER],
        ))
        response.close.assert_called_once_with()

    def test_webhook_transport_is_bounded_and_does_not_follow_redirects(self):
        url = "https://callback.invalid/hook"
        response = Mock()
        response.status = 302
        response.reason = "Found"

        with patch(
                "video_streaming.ffmpeg.tasks.mixins.call_webhook.request_webhook",
                return_value=response) as transport:
            with patch(
                    "video_streaming.ffmpeg.tasks.mixins.call_webhook."
                    "settings.WEBHOOK_CONNECT_TIMEOUT_SECONDS",
                    2.0):
                with patch(
                        "video_streaming.ffmpeg.tasks.mixins.call_webhook."
                        "settings.WEBHOOK_READ_TIMEOUT_SECONDS",
                        4.0):
                    with patch.object(
                            _WebhookTask,
                            "check_http_status",
                            side_effect=ValueError("redirect rejected")):
                        with self.assertRaisesRegex(
                                ValueError, "redirect rejected"):
                            _WebhookTask().call_webhook(
                                "job-456", webhook_url=url
                            )

        kwargs = transport.call_args.kwargs
        self.assertEqual(kwargs["connect_timeout"], 2.0)
        self.assertEqual(kwargs["read_timeout"], 4.0)
        self.assertEqual(kwargs["allow_loopback"], False)
        response.close.assert_called_once_with()

    def test_s3_exception_log_omits_provider_exception_message(self):
        secret = "provider-secret-value"
        service = S3Service.__new__(S3Service)

        with self.assertLogs(
                "video_streaming.core.services.s3", level="ERROR") as captured:
            with self.assertRaisesRegex(ValueError, secret):
                service._exception_handler(
                    ValueError("request contained {}".format(secret))
                )

        rendered = "\\n".join(captured.output)
        self.assertIn("ValueError", rendered)
        self.assertNotIn(secret, rendered)


if __name__ == "__main__":
    unittest.main()
