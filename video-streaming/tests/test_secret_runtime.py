"""Fail-closed tests for the worker-only workflow secret resolver."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from video_streaming.workflows import secret_runtime


class WorkflowSecretRuntimeTests(unittest.TestCase):
    def test_public_callback_resolver_is_exported_and_uses_callback_purpose(self):
        repository = object()
        with patch.object(
            secret_runtime, "_resolve_job_webhook_secret", return_value="callback"
        ) as resolve:
            result = secret_runtime.resolve_job_webhook_secret(
                "job-1", "opaque-ref", repository=repository
            )

        self.assertEqual(result, "callback")
        resolve.assert_called_once_with(
            "job-1", "opaque-ref", "webhook.callback", repository=repository
        )

    def test_public_signing_resolver_is_exported_and_uses_signing_purpose(self):
        repository = object()
        with patch.object(
            secret_runtime, "_resolve_job_webhook_secret", return_value="signing"
        ) as resolve:
            result = secret_runtime.resolve_job_webhook_signing_secret(
                "job-1", "opaque-ref", repository=repository
            )

        self.assertEqual(result, "signing")
        resolve.assert_called_once_with(
            "job-1", "opaque-ref", "webhook.signing", repository=repository
        )

    def test_sts_identity_failure_stops_before_repository_or_kms(self):
        repository = Mock()
        with patch.object(
            secret_runtime,
            "get_verified_workflow_worker_identity",
            side_effect=PermissionError("identity unavailable"),
        ), patch.object(secret_runtime, "get_workflow_secret_key_provider") as key_provider:
            with self.assertRaisesRegex(PermissionError, "identity unavailable"):
                secret_runtime.resolve_job_webhook_secret(
                    "job-1", "opaque-ref", repository=repository
                )

        repository.get_job_secret_envelope_for_worker.assert_not_called()
        key_provider.assert_not_called()

    def test_job_scope_denial_stops_before_kms_resolution(self):
        repository = Mock()
        repository.get_job_secret_envelope_for_worker.side_effect = PermissionError(
            "job scope denied"
        )
        with patch.object(
            secret_runtime,
            "get_verified_workflow_worker_identity",
            return_value=object(),
        ), patch.object(secret_runtime, "get_workflow_secret_key_provider") as key_provider:
            with self.assertRaisesRegex(PermissionError, "job scope denied"):
                secret_runtime.resolve_job_webhook_secret(
                    "job-1", "opaque-ref", repository=repository
                )

        key_provider.assert_not_called()

    def test_kms_provider_unavailable_fails_closed_without_plaintext_fallback(self):
        repository = Mock()
        repository.get_job_secret_envelope_for_worker.return_value = SimpleNamespace(
            context=object()
        )
        with patch.object(
            secret_runtime,
            "get_verified_workflow_worker_identity",
            return_value=object(),
        ), patch.object(
            secret_runtime,
            "get_workflow_secret_key_provider",
            side_effect=RuntimeError("KMS unavailable"),
        ), patch.object(secret_runtime, "resolve_secret") as decrypt:
            with self.assertRaisesRegex(RuntimeError, "KMS unavailable"):
                secret_runtime.resolve_job_webhook_secret(
                    "job-1", "opaque-ref", repository=repository
                )

        decrypt.assert_not_called()
        repository.get_job_secret_envelope_for_worker.assert_called_once()

    def test_successful_resolution_is_scoped_to_verified_worker_and_purpose(self):
        repository = Mock()
        envelope = SimpleNamespace(context=object())
        repository.get_job_secret_envelope_for_worker.return_value = envelope
        worker = object()
        provider = object()
        with patch.object(
            secret_runtime,
            "get_verified_workflow_worker_identity",
            return_value=worker,
        ), patch.object(
            secret_runtime, "get_workflow_secret_key_provider", return_value=provider
        ), patch.object(
            secret_runtime, "resolve_secret", return_value="synthetic-canary-value"
        ) as decrypt:
            result = secret_runtime.resolve_job_webhook_signing_secret(
                "job-1", "opaque-signing-ref", repository=repository
            )

        self.assertEqual(result, "synthetic-canary-value")
        repository.get_job_secret_envelope_for_worker.assert_called_once_with(
            "job-1", worker, "webhook.signing", "opaque-signing-ref"
        )
        decrypt.assert_called_once_with(envelope, envelope.context, provider)

    def test_empty_job_id_is_rejected_before_external_dependencies(self):
        with patch.object(secret_runtime, "get_verified_workflow_worker_identity") as identity:
            with self.assertRaisesRegex(ValueError, "job_id is required"):
                secret_runtime.resolve_job_webhook_secret("", "opaque-ref")
        identity.assert_not_called()


if __name__ == "__main__":
    unittest.main()
