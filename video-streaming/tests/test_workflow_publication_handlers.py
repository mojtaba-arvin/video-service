"""Contract tests for durable publication and webhook handlers."""
import hashlib
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from video_streaming.workflows.errors import (
    PermanentOperationError, RetryableOperationError,
)
from video_streaming.security.secret_store import (
    SecretContextMismatch, SecretDecryptionError,
)
from video_streaming.ffmpeg.webhook_transport import (
    WebhookDestinationError, WebhookTransportError,
)
from video_streaming.workflows.publication_handlers import (
    _upload_file,
    build_publication_handlers,
)
from video_streaming.security.webhook_signing import (
    DELIVERY_ID_HEADER, SIGNATURE_HEADER, TIMESTAMP_HEADER, VERSION_HEADER,
    stable_delivery_id, verify_webhook_signature,
)


class _Context:
    def __init__(self, artifacts=None, attempt_id="attempt-123"):
        self.job_id = "job-123"
        self.attempt_id = attempt_id
        self.node_id = "node-publication"
        self.stage_key = "playlist-0-webhook"
        self.idempotency_key = "job-123:fingerprint:webhook-node"
        self.input_artifacts = artifacts or {}
        self.heartbeats = 0

    def heartbeat(self):
        self.heartbeats += 1
        return True

    def is_terminal(self):
        return False

    def cancel(self, reason=None):
        raise AssertionError("unexpected cancellation: {}".format(reason))


class _ArtifactStore:
    def __init__(self):
        self.objects = {}

    def add(self, uri, payload, logical_name=None):
        checksum = hashlib.sha256(payload).hexdigest()
        self.objects[uri] = payload
        return {
            "uri": uri, "size_bytes": len(payload),
            "checksum_sha256": checksum, "logical_name": logical_name,
            "media_type": "application/octet-stream",
        }

    def download_file(self, uri, destination_path, expected_sha256=None, on_chunk=None):
        payload = self.objects[uri]
        digest = hashlib.sha256(payload).hexdigest()
        if expected_sha256 and digest != expected_sha256:
            raise ValueError("checksum mismatch")
        with open(destination_path, "wb") as target:
            target.write(payload)
        if payload and on_chunk:
            on_chunk(len(payload))
        return {"path": destination_path, "size_bytes": len(payload),
                "checksum_sha256": digest}

    def put_bytes(self, payload, logical_key, attempt_id, media_type=None, on_chunk=None):
        if on_chunk and payload:
            on_chunk(len(payload))
        uri = "s3://artifacts/{}/{}".format(attempt_id, logical_key)
        checksum = hashlib.sha256(payload).hexdigest()
        self.objects[uri] = payload
        return {"uri": uri, "size_bytes": len(payload),
                "checksum_sha256": checksum, "media_type": media_type}


class _S3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, Metadata, ContentType,
                   IfNoneMatch=None):
        if IfNoneMatch == "*" and (Bucket, Key) in self.objects:
            error = RuntimeError("precondition failed")
            error.response = {
                "ResponseMetadata": {"HTTPStatusCode": 412},
                "Error": {"Code": "PreconditionFailed"},
            }
            raise error
        payload = Body.read()
        self.objects[(Bucket, Key)] = {
            "body": payload, "metadata": dict(Metadata),
            "content_type": ContentType,
        }
        return {"ETag": '"test-etag"'}

    def head_object(self, Bucket, Key):
        value = self.objects[(Bucket, Key)]
        return {"ContentLength": len(value["body"]),
                "Metadata": value["metadata"]}


class _Repository:
    def __init__(self):
        self.webhook_events = []

    def get_job_snapshot(self, job_id):
        return {"id": job_id, "reference_id": "reference-456"}

    def record_webhook_delivery_event(self, job_id, attempt_id, event_type, payload):
        self.webhook_events.append({
            "job_id": job_id, "attempt_id": attempt_id,
            "event_type": event_type, "payload": dict(payload),
        })


class _Response:
    status = 202

    def close(self):
        self.closed = True


class DurablePublicationHandlerTests(unittest.TestCase):
    def setUp(self):
        self.s3 = _S3()
        self.store = _ArtifactStore()
        self.repository = _Repository()

    def build(self, **kwargs):
        return build_publication_handlers(
            self.s3, self.store, self.repository, **kwargs
        )

    def test_installed_s3_sdk_exposes_conditional_write_parameters(self):
        import botocore.session

        model = botocore.session.get_session().get_service_model("s3")
        self.assertIn(
            "IfNoneMatch",
            model.operation_model("PutObject").input_shape.members,
        )
        self.assertIn(
            "IfNoneMatch",
            model.operation_model("CompleteMultipartUpload").input_shape.members,
        )

    def test_single_file_upload_uses_attempt_scoped_key_when_replace_allowed(self):
        source = self.store.add("s3://input/thumbnail", b"jpeg-data")
        context = _Context({"thumbnail-node": [{
            **source, "logical_name": "thumbnail.image",
        }]})
        handler = self.build()["video.output.upload_file"]
        result = handler({"parameters": {
            "bucket": "media-output", "key": "thumbs/image.jpg",
            "dont_replace": False,
        }}, context)
        record = result["artifacts"][0]
        self.assertIn(".workflow-attempts/", record["uri"])
        self.assertEqual(record["logical_name"], "output.published_object")
        self.assertEqual(result["metrics"]["output_bytes"], len(b"jpeg-data"))

    def test_single_file_retry_reuses_same_idempotent_publication(self):
        source = self.store.add("s3://input/thumbnail", b"jpeg-data")
        artifacts = {"thumbnail-node": [{
            **source, "logical_name": "thumbnail.image",
        }]}
        handler = self.build()["video.output.upload_file"]
        first = handler({"parameters": {
            "bucket": "media-output", "key": "thumbs/retry.jpg",
            "dont_replace": True,
        }}, _Context(artifacts, attempt_id="attempt-first"))
        second = handler({"parameters": {
            "bucket": "media-output", "key": "thumbs/retry.jpg",
            "dont_replace": True,
        }}, _Context(artifacts, attempt_id="attempt-retry"))
        self.assertEqual(first["artifacts"][0]["uri"], second["artifacts"][0]["uri"])
        self.assertTrue(second["artifacts"][0]["metadata"]["replayed"])

    def test_single_file_dont_replace_is_atomic_at_requested_key(self):
        source = self.store.add("s3://input/thumbnail", b"jpeg-data")
        context = _Context({"thumbnail-node": [{
            **source, "logical_name": "thumbnail.image",
        }]})
        handler = self.build()["video.output.upload_file"]
        handler({"parameters": {
            "bucket": "media-output", "key": "thumbs/image.jpg",
            "dont_replace": True,
        }}, context)
        stored = self.s3.objects[("media-output", "thumbs/image.jpg")]
        self.assertEqual(stored["body"], b"jpeg-data")

    def test_directory_upload_publishes_versioned_files_before_manifest(self):
        files = []
        for path, payload in (
            ("master.m3u8", b"#EXTM3U\n720p.m3u8\n"),
            ("720p.m3u8", b"#EXTM3U\n#EXTINF:2,\nsegment.ts\n"),
            ("segment.ts", b"transport-stream"),
        ):
            artifact = self.store.add("s3://package/" + path, payload)
            files.append({"path": path, "artifact": artifact})
        entrypoint = files[0]["artifact"]
        manifest_payload = json.dumps({
            "schema_version": 1, "protocol": "hls",
            "entrypoint": entrypoint, "files": files,
        }).encode("utf-8")
        manifest = self.store.add("s3://package/directory.json", manifest_payload)
        context = _Context({"package-node": [{
            **manifest, "logical_name": "package.directory_manifest",
        }]})
        with patch(
            "video_streaming.workflows.publication_handlers.process_correlation_metadata",
            return_value={
                "job_id": "11111111-1111-4111-8111-111111111111",
                "attempt_id": "99999999-9999-4999-8999-999999999999",
                "trace_id": "0123456789abcdef0123456789abcdef",
            },
        ):
            result = self.build()["video.output.upload_directory"](
                {"parameters": {
                    "bucket": "media-output", "key": "vod/master.m3u8",
                    "protocol": "hls", "dont_replace": False,
                }},
                context,
            )
        published = result["artifacts"][0]
        self.assertIn(".workflow-attempts/", published["uri"])
        bucket, key = published["uri"][5:].split("/", 1)
        root_object = self.s3.objects[(bucket, key)]
        root = root_object["body"].decode("utf-8")
        self.assertIn(".workflow-versions/", root)
        self.assertEqual(root_object["metadata"]["job_id"], "11111111-1111-4111-8111-111111111111")
        self.assertEqual(root_object["metadata"]["trace_id"], "0123456789abcdef0123456789abcdef")
        self.assertEqual(root_object["metadata"]["attempt_id"], context.attempt_id)
        self.assertEqual(result["metrics"]["artifact_count"], 4)

    def test_directory_upload_rejects_derived_s3_keys_before_any_write(self):
        files = []
        for path, payload in (
            ("master.m3u8", b"#EXTM3U\\n720p.m3u8\\n"),
            ("720p.m3u8", b"#EXTM3U\\n#EXTINF:2,\\nsegment.ts\\n"),
            ("segment.ts", b"transport-stream"),
        ):
            artifact = self.store.add("s3://long-package/" + path, payload)
            files.append({"path": path, "artifact": artifact})
        manifest_payload = json.dumps({
            "schema_version": 1,
            "protocol": "hls",
            "entrypoint": files[0]["artifact"],
            "files": files,
        }).encode("utf-8")
        manifest = self.store.add(
            "s3://long-package/directory.json", manifest_payload
        )
        context = _Context({"package-node": [{
            **manifest, "logical_name": "package.directory_manifest",
        }]})
        handler = self.build()["video.output.upload_directory"]
        with self.assertRaises(PermanentOperationError):
            handler({"parameters": {
                "bucket": "media-output",
                "key": "v" * 940 + "/master.m3u8",
                "protocol": "hls",
                "dont_replace": False,
            }}, context)
        self.assertEqual(self.s3.objects, {})

    def test_directory_retry_reuses_versioned_package_and_entrypoint(self):
        files = []
        for path, payload in (
            ("master.m3u8", b"#EXTM3U\n720p.m3u8\n"),
            ("720p.m3u8", b"#EXTM3U\n#EXTINF:2,\nsegment.ts\n"),
            ("segment.ts", b"transport-stream"),
        ):
            artifact = self.store.add("s3://retry-package/" + path, payload)
            files.append({"path": path, "artifact": artifact})
        manifest_payload = json.dumps({
            "schema_version": 1, "protocol": "hls",
            "entrypoint": files[0]["artifact"], "files": files,
        }).encode("utf-8")
        manifest = self.store.add("s3://retry-package/manifest.json", manifest_payload)
        artifacts = {"package-node": [{
            **manifest, "logical_name": "package.directory_manifest",
        }]}
        handler = self.build()["video.output.upload_directory"]
        params = {"bucket": "media-output", "key": "vod/master.m3u8",
                  "protocol": "hls", "dont_replace": False}
        first = handler({"parameters": params}, _Context(artifacts, "attempt-one"))
        second = handler({"parameters": params}, _Context(artifacts, "attempt-two"))
        self.assertEqual(first["artifacts"][0]["uri"], second["artifacts"][0]["uri"])
        self.assertEqual(second["validation_report"]["valid"], True)

    def test_webhook_uses_stable_delivery_id_header_and_writes_receipt(self):
        calls = []

        def requester(url, **kwargs):
            calls.append((url, kwargs))
            return _Response()

        handlers = self.build(
            webhook_secret_resolver=lambda job_id, secret_id: "https://callback.example/hook",
            webhook_requester=requester,
        )
        context = _Context()
        result = handlers["video.webhook.deliver"](
            {"parameters": {
                "enabled": True, "webhook_secret_ref": "opaque-secret-reference",
            }},
            context,
        )
        self.assertEqual(calls[0][0], "https://callback.example/hook")
        self.assertEqual(
            calls[0][1]["headers"]["Idempotency-Key"],
            context.idempotency_key,
        )
        self.assertEqual(
            json.loads(calls[0][1]["body"]),
            {"request_id": "job-123", "reference_id": "reference-456"},
        )
        self.assertEqual(
            result["artifacts"][0]["logical_name"],
            "webhook.delivery_receipt",
        )
        receipt_uri = result["artifacts"][0]["uri"]
        receipt = json.loads(self.store.objects[receipt_uri].decode("utf-8"))
        self.assertEqual(receipt["status"], "delivered")
        self.assertEqual(receipt["delivery_id"], context.idempotency_key)
        self.assertEqual(
            [event["event_type"] for event in self.repository.webhook_events],
            [
                "WEBHOOK_DELIVERY_ATTEMPT_STARTED",
                "WEBHOOK_DELIVERY_ATTEMPT_SUCCEEDED",
            ],
        )
        self.assertEqual(
            self.repository.webhook_events[-1]["payload"],
            {"delivery_id": context.idempotency_key, "http_status": 202},
        )
        self.assertTrue(all(
            set(event["payload"]).issubset({
                "delivery_id", "http_status", "failure_code",
            }) for event in self.repository.webhook_events
        ))

    def test_webhook_http_5xx_is_recorded_before_retryable_failure(self):
        class ServerErrorResponse:
            status = 503

            def close(self):
                self.closed = True

        handlers = self.build(
            webhook_secret_resolver=lambda *_args: "https://callback.example/hook",
            webhook_requester=lambda *_args, **_kwargs: ServerErrorResponse(),
        )
        context = _Context()
        with self.assertRaises(RetryableOperationError):
            handlers["video.webhook.deliver"](
                {"parameters": {
                    "enabled": True,
                    "webhook_secret_ref": "opaque-secret-reference",
                }},
                context,
            )
        self.assertEqual(
            [event["event_type"] for event in self.repository.webhook_events],
            [
                "WEBHOOK_DELIVERY_ATTEMPT_STARTED",
                "WEBHOOK_DELIVERY_ATTEMPT_FAILED",
            ],
        )
        self.assertEqual(
            self.repository.webhook_events[-1]["payload"],
            {
                "delivery_id": context.idempotency_key,
                "failure_code": "HTTP_5XX",
                "http_status": 503,
            },
        )


    def test_webhook_destination_policy_rejection_is_terminal_and_redacted(self):
        destination_secret = "callback-destination-canary"
        url = "https://callback.invalid/hook?token=" + destination_secret

        def reject_destination(*_args, **_kwargs):
            raise WebhookDestinationError("blocked " + url)

        handlers = self.build(
            webhook_secret_resolver=lambda *_args: url,
            webhook_requester=reject_destination,
        )
        context = _Context()
        with self.assertRaises(PermanentOperationError) as raised:
            handlers["video.webhook.deliver"](
                {"parameters": {
                    "enabled": True,
                    "webhook_secret_ref": "opaque-callback-ref",
                }},
                context,
            )

        self.assertNotIn(destination_secret, str(raised.exception))
        self.assertNotIn(url, str(raised.exception))
        self.assertEqual(
            [event["event_type"] for event in self.repository.webhook_events],
            [
                "WEBHOOK_DELIVERY_ATTEMPT_STARTED",
                "WEBHOOK_DELIVERY_ATTEMPT_FAILED",
            ],
        )
        self.assertEqual(self.repository.webhook_events[-1]["payload"], {
            "delivery_id": context.idempotency_key,
            "failure_code": "DESTINATION_REJECTED",
        })
        self.assertNotIn(destination_secret, json.dumps(self.repository.webhook_events))

    def test_webhook_transport_failure_is_retryable_and_redacted(self):
        transport_canary = "transport-error-canary"
        url = "https://callback.invalid/hook?token=" + transport_canary

        def fail_transport(*_args, **_kwargs):
            raise WebhookTransportError("connect failed for " + url)

        handlers = self.build(
            webhook_secret_resolver=lambda *_args: url,
            webhook_requester=fail_transport,
        )
        context = _Context()
        with self.assertRaises(RetryableOperationError) as raised:
            handlers["video.webhook.deliver"](
                {"parameters": {
                    "enabled": True,
                    "webhook_secret_ref": "opaque-callback-ref",
                }},
                context,
            )

        self.assertNotIn(transport_canary, str(raised.exception))
        self.assertNotIn(url, str(raised.exception))
        self.assertEqual(
            self.repository.webhook_events[-1]["payload"],
            {
                "delivery_id": context.idempotency_key,
                "failure_code": "TRANSPORT_ERROR",
            },
        )
        self.assertNotIn(transport_canary, json.dumps(self.repository.webhook_events))

    def test_webhook_redirect_and_client_errors_are_terminal_and_close_response(self):
        for status, failure_code in ((302, "HTTP_3XX"), (429, "HTTP_4XX")):
            with self.subTest(status=status):
                self.repository.webhook_events.clear()
                response = _Response()
                response.status = status
                handlers = self.build(
                    webhook_secret_resolver=lambda *_args: "https://callback.invalid/hook",
                    webhook_requester=lambda *_args, **_kwargs: response,
                )
                context = _Context()
                with self.assertRaises(PermanentOperationError):
                    handlers["video.webhook.deliver"](
                        {"parameters": {
                            "enabled": True,
                            "webhook_secret_ref": "opaque-callback-ref",
                        }},
                        context,
                    )
                self.assertTrue(response.closed)
                self.assertEqual(
                    self.repository.webhook_events[-1]["payload"],
                    {
                        "delivery_id": context.idempotency_key,
                        "failure_code": failure_code,
                        "http_status": status,
                    },
                )
                self.assertFalse(any(
                    event["event_type"] == "WEBHOOK_DELIVERY_ATTEMPT_SUCCEEDED"
                    for event in self.repository.webhook_events
                ))

    def test_callback_secret_context_mismatch_fails_before_delivery(self):
        secret_canary = "callback-secret-context-canary"
        calls = []

        def invalid_context(*_args):
            raise SecretContextMismatch(secret_canary)

        handlers = self.build(
            webhook_secret_resolver=invalid_context,
            webhook_requester=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
        with self.assertRaises(PermanentOperationError) as raised:
            handlers["video.webhook.deliver"](
                {"parameters": {
                    "enabled": True,
                    "webhook_secret_ref": "opaque-callback-ref",
                }},
                _Context(),
            )
        self.assertNotIn(secret_canary, str(raised.exception))
        self.assertEqual(calls, [])
        self.assertEqual(self.repository.webhook_events, [])

    def test_callback_secret_decryption_failure_is_retryable_before_delivery(self):
        secret_canary = "callback-secret-decryption-canary"
        calls = []

        def unavailable_secret(*_args):
            raise SecretDecryptionError(secret_canary)

        handlers = self.build(
            webhook_secret_resolver=unavailable_secret,
            webhook_requester=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
        with self.assertRaises(RetryableOperationError) as raised:
            handlers["video.webhook.deliver"](
                {"parameters": {
                    "enabled": True,
                    "webhook_secret_ref": "opaque-callback-ref",
                }},
                _Context(),
            )
        self.assertNotIn(secret_canary, str(raised.exception))
        self.assertEqual(calls, [])
        self.assertEqual(self.repository.webhook_events, [])

    def test_signing_secret_decryption_failure_is_retryable_before_delivery(self):
        secret_canary = "signing-secret-decryption-canary"
        calls = []

        def unavailable_signing_secret(*_args):
            raise SecretDecryptionError(secret_canary)

        handlers = self.build(
            webhook_secret_resolver=lambda *_args: "https://callback.invalid/hook",
            webhook_signing_secret_resolver=unavailable_signing_secret,
            webhook_requester=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
        with self.assertRaises(RetryableOperationError) as raised:
            handlers["video.webhook.deliver"](
                {"parameters": {
                    "enabled": True,
                    "webhook_secret_ref": "opaque-callback-ref",
                    "webhook_signing_secret_ref": "opaque-signing-ref",
                }},
                _Context(),
            )
        self.assertNotIn(secret_canary, str(raised.exception))
        self.assertEqual(calls, [])
        self.assertEqual(self.repository.webhook_events, [])

    def test_published_s3_object_contains_safe_correlation_metadata(self):
        payload = b"published-output"
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "output.bin")
            with open(path, "wb") as stream:
                stream.write(payload)
            with patch(
                "video_streaming.workflows.publication_handlers.process_correlation_metadata",
                return_value={
                    "job_id": "11111111-1111-4111-8111-111111111111",
                    "attempt_id": "33333333-3333-4333-8333-333333333333",
                    "trace_id": "0123456789abcdef0123456789abcdef",
                },
            ):
                _upload_file(
                    self.s3,
                    "media-output",
                    "jobs/j1/output.bin",
                    path,
                    "attempt-123",
                    "job-123:stage:publish",
                    hashlib.sha256(payload).hexdigest(),
                    "application/octet-stream",
                    True,
                    _Context(),
                )
        metadata = self.s3.objects[
            ("media-output", "jobs/j1/output.bin")
        ]["metadata"]
        self.assertEqual(
            metadata["job_id"], "11111111-1111-4111-8111-111111111111"
        )
        self.assertEqual(metadata["attempt_id"], "attempt-123")
        self.assertEqual(
            metadata["trace_id"], "0123456789abcdef0123456789abcdef"
        )
        self.assertNotIn("CALLBACK_SECRET_CANARY", repr(metadata))

    def test_signed_webhook_uses_distinct_key_and_exact_transmitted_body(self):
        calls = []

        def requester(url, **kwargs):
            calls.append((url, kwargs))
            return _Response()

        signing_secret = "s" * 48
        handlers = self.build(
            webhook_secret_resolver=lambda *_args: "https://callback.example/hook",
            webhook_signing_secret_resolver=lambda *_args: signing_secret,
            webhook_requester=requester,
        )
        context = _Context()
        traceparent = (
            "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        )
        with patch(
            "video_streaming.workflows.publication_handlers.inject_trace_context",
            return_value={"traceparent": traceparent},
        ):
            result = handlers["video.webhook.deliver"](
                {"parameters": {
                    "enabled": True,
                    "webhook_secret_ref": "callback-ref",
                    "webhook_signing_secret_ref": "signing-ref",
                }},
                context,
            )
        body = calls[0][1]["body"]
        headers = calls[0][1]["headers"]
        self.assertIsInstance(body, bytes)
        self.assertEqual(headers["traceparent"], traceparent)
        self.assertEqual(headers[VERSION_HEADER], "v1")
        self.assertEqual(headers[DELIVERY_ID_HEADER],
                         stable_delivery_id(context.job_id, context.stage_key))
        self.assertTrue(headers[SIGNATURE_HEADER].startswith("v1="))
        self.assertTrue(verify_webhook_signature(
            signing_secret, headers[TIMESTAMP_HEADER],
            headers[DELIVERY_ID_HEADER], body, headers[SIGNATURE_HEADER],
        ))
        self.assertEqual(json.loads(body), {
            "request_id": "job-123", "reference_id": "reference-456",
        })
        receipt = json.loads(
            self.store.objects[result["artifacts"][0]["uri"]].decode("utf-8")
        )
        self.assertEqual(receipt["delivery_id"], headers[DELIVERY_ID_HEADER])

    def test_disabled_webhook_emits_skipped_receipt_without_resolving_secret(self):
        handlers = self.build(
            webhook_secret_resolver=lambda *_args: self.fail("must not resolve")
        )
        result = handlers["video.webhook.deliver"](
            {"parameters": {"enabled": False}}, _Context()
        )
        self.assertEqual(result["validation_report"]["status"], "skipped")
        self.assertEqual(result["metrics"]["delivery_count"], 0)


if __name__ == "__main__":
    unittest.main()
