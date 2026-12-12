"""Attempt cgroup cleanup is gated on durable signed termination evidence."""

import base64
import builtins
import io
import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding, PrivateFormat, NoEncryption, PublicFormat,
)

from video_streaming.execution.attempt_scope import attempt_cgroup_scope
from video_streaming.execution.cgroup_v2 import (
    AttemptCgroupV2,
    CgroupV2CleanupError,
)
from video_streaming.execution.termination_receipts import verify_termination_receipt
from video_streaming import settings


class AttemptScopeReceiptTests(unittest.TestCase):

    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.private_bytes = self.private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        self.public_bytes = self.private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        self.context = {
            "job_id": str(uuid4()),
            "workflow_id": str(uuid4()),
            "stage_id": str(uuid4()),
            "lease_identity_sha256": "a" * 64,
            "worker_id": "worker-host-test",
        }

    def make_fake_cgroup(self):
        class FakeCgroup:
            def __init__(self, attempt_id, **kwargs):
                self.kwargs = dict(kwargs, attempt_id=attempt_id)
                self.cleaned = False
                self.waits = 0
                self.boot_id = str(uuid4())

            def wait_empty(self, timeout):
                self.waits += 1
                return True

            def scope_identity(self):
                return {
                    "scope_id": "attempt-" + self.kwargs["attempt_id"],
                    "scope_device": 1,
                    "scope_inode": 2,
                    "boot_id": self.boot_id,
                }

            def termination_receipt_payload(self, context):
                return {
                    "schema_version": 1,
                    "attempt_id": self.kwargs["attempt_id"],
                    "job_id": context["job_id"],
                    "workflow_id": context["workflow_id"],
                    "stage_id": context["stage_id"],
                    "lease_identity_sha256": context["lease_identity_sha256"],
                    "worker_id": context["worker_id"],
                    "scope_id": "attempt-" + self.kwargs["attempt_id"],
                    "scope_device": 1,
                    "scope_inode": 2,
                    "boot_id": self.boot_id,
                    "monotonic_ns": 123456,
                    "observed_at": datetime.now(timezone.utc).isoformat(),
                    "outcome": "NATURAL_EXIT",
                    "process_exit_codes": [0],
                }

            def cleanup(self, timeout_seconds):
                self.cleaned = True

        return FakeCgroup

    def test_scope_registration_failure_prevents_handler_admission(self):
        FakeCgroup = self.make_fake_cgroup()
        instances = []

        def factory(attempt_id, **kwargs):
            instance = FakeCgroup(attempt_id, **kwargs)
            instances.append(instance)
            return instance

        entered = []
        with patch.object(settings, "ATTEMPT_CGROUP_V2_ENABLED", True), patch(
            "video_streaming.execution.attempt_scope.AttemptCgroupV2",
            side_effect=factory,
        ):
            with self.assertRaisesRegex(
                    RuntimeError, "ownership registration was rejected"):
                with attempt_cgroup_scope(
                        "attempt-registration-failure",
                        receipt_context=self.context,
                        scope_register=lambda _identity: False):
                    entered.append(True)

        self.assertEqual(entered, [])
        self.assertTrue(instances[0].cleaned)

    def test_scope_cleans_only_after_signed_receipt_is_persisted(self):
        envelopes = []
        registered_identity = {}
        FakeCgroup = self.make_fake_cgroup()
        instances = []

        def factory(attempt_id, **kwargs):
            instance = FakeCgroup(attempt_id, **kwargs)
            instances.append(instance)
            return instance

        def register_scope(identity):
            registered_identity.update(identity)
            return True

        def persist_receipt(envelope):
            self.assertFalse(instances[0].cleaned)
            verified = verify_termination_receipt(
                envelope, {"worker-key": self.public_bytes}
            )
            for field in ("scope_id", "scope_device", "scope_inode", "boot_id"):
                self.assertEqual(
                    verified["payload"][field], registered_identity[field]
                )
            envelopes.append(envelope)

        with patch.object(settings, "ATTEMPT_CGROUP_V2_ENABLED", True), patch(
            "video_streaming.execution.attempt_scope.AttemptCgroupV2",
            side_effect=factory,
        ), patch.dict("os.environ", {
            "ATTEMPT_TERMINATION_RECEIPT_KEY_ID": "worker-key",
            "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64": (
                base64.b64encode(self.private_bytes).decode("ascii")
            ),
        }, clear=False):
            attempt_id = str(uuid4())
            with attempt_cgroup_scope(
                    attempt_id,
                    receipt_context=self.context,
                    receipt_sink=persist_receipt,
                    scope_register=register_scope,
                    scope_mark_cleanup_complete=lambda: True):
                pass

        self.assertEqual(len(envelopes), 1)
        self.assertTrue(instances[0].cleaned)
        verified = verify_termination_receipt(
            envelopes[0], {"worker-key": self.public_bytes}
        )
        self.assertEqual(verified["payload"]["worker_id"], "worker-host-test")

    def test_database_failure_preserves_empty_cgroup_for_supervisor(self):
        FakeCgroup = self.make_fake_cgroup()
        instances = []

        def factory(attempt_id, **kwargs):
            instance = FakeCgroup(attempt_id, **kwargs)
            instances.append(instance)
            return instance

        def fail_persist(_envelope):
            raise RuntimeError("sensitive database diagnostic")

        with patch.object(settings, "ATTEMPT_CGROUP_V2_ENABLED", True), patch(
            "video_streaming.execution.attempt_scope.AttemptCgroupV2",
            side_effect=factory,
        ), patch.dict("os.environ", {
            "ATTEMPT_TERMINATION_RECEIPT_KEY_ID": "worker-key",
            "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64": (
                base64.b64encode(self.private_bytes).decode("ascii")
            ),
        }, clear=False):
            with self.assertLogs(
                    "video_streaming.execution.attempt_scope", level="WARNING") as logs:
                with self.assertRaises(CgroupV2CleanupError):
                    with attempt_cgroup_scope(
                            "attempt-456",
                            receipt_context=self.context,
                            receipt_sink=fail_persist,
                            scope_register=lambda _identity: True,
                            scope_mark_cleanup_pending=lambda _reason: True):
                        pass

        self.assertFalse(instances[0].cleaned)
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("sensitive", logs.output[0])

    def test_missing_receipt_key_preserves_cgroup_instead_of_silent_cleanup(self):
        FakeCgroup = self.make_fake_cgroup()
        instances = []

        def factory(attempt_id, **kwargs):
            instance = FakeCgroup(attempt_id, **kwargs)
            instances.append(instance)
            return instance

        with patch.object(settings, "ATTEMPT_CGROUP_V2_ENABLED", True), patch(
            "video_streaming.execution.attempt_scope.AttemptCgroupV2",
            side_effect=factory,
        ), patch.dict("os.environ", {
            "ATTEMPT_TERMINATION_RECEIPT_KEY_ID": "",
            "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64": "",
        }, clear=False):
            attempt_id = str(uuid4())
            with self.assertRaises(CgroupV2CleanupError):
                with attempt_cgroup_scope(
                        attempt_id,
                        receipt_context=self.context,
                        receipt_sink=lambda _envelope: None,
                        scope_register=lambda _identity: True,
                        scope_mark_cleanup_pending=lambda _reason: True):
                    pass

        self.assertFalse(instances[0].cleaned)

    def test_non_receipt_scope_retains_existing_cleanup_behavior(self):
        FakeCgroup = self.make_fake_cgroup()
        instances = []

        def factory(attempt_id, **kwargs):
            instance = FakeCgroup(attempt_id, **kwargs)
            instances.append(instance)
            return instance

        with patch.object(settings, "ATTEMPT_CGROUP_V2_ENABLED", True), patch(
            "video_streaming.execution.attempt_scope.AttemptCgroupV2",
            side_effect=factory,
        ):
            with attempt_cgroup_scope("legacy-attempt"):
                pass

        self.assertTrue(instances[0].cleaned)


class CgroupTerminationReceiptPayloadTests(unittest.TestCase):

    def test_payload_binds_empty_scope_and_reaped_process_exit_codes(self):
        with tempfile.TemporaryDirectory() as root:
            cgroup_path = os.path.join(root, "attempt-123")
            os.mkdir(cgroup_path)
            with open(os.path.join(cgroup_path, "pids.max"), "w") as stream:
                stream.write("64")
            cgroup = AttemptCgroupV2.__new__(AttemptCgroupV2)
            cgroup.path = cgroup_path
            cgroup.attempt_id = "attempt-123"
            cgroup._closed = False
            cgroup._sealed = False
            cgroup._termination_requested = False
            cgroup._processes = [
                SimpleNamespace(poll=lambda: 0),
                SimpleNamespace(poll=lambda: -9),
            ]
            cgroup.wait_empty = lambda _timeout: True
            real_open = builtins.open

            def fake_open(path, *args, **kwargs):
                if path == "/proc/sys/kernel/random/boot_id":
                    return io.StringIO("boot-id-test\n")
                return real_open(path, *args, **kwargs)

            with patch("builtins.open", side_effect=fake_open):
                payload = cgroup.termination_receipt_payload({
                    "job_id": "job",
                    "workflow_id": "workflow",
                    "stage_id": "stage",
                    "lease_identity_sha256": "a" * 64,
                    "worker_id": "worker-host-test",
                })

        self.assertEqual(payload["scope_id"], "attempt-123")
        self.assertEqual(payload["boot_id"], "boot-id-test")
        self.assertEqual(payload["process_exit_codes"], [0, -9])
        self.assertEqual(payload["outcome"], "NATURAL_EXIT")
        self.assertGreater(payload["scope_inode"], 0)

    def test_payload_refuses_unreaped_processes(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "pids.max"), "w") as stream:
                stream.write("64")
            cgroup = AttemptCgroupV2.__new__(AttemptCgroupV2)
            cgroup.path = root
            cgroup.attempt_id = "attempt-123"
            cgroup._closed = False
            cgroup._sealed = False
            cgroup._termination_requested = False
            cgroup._processes = [SimpleNamespace(poll=lambda: None)]
            cgroup.wait_empty = lambda _timeout: True
            with self.assertRaises(CgroupV2CleanupError):
                cgroup.termination_receipt_payload({
                    "job_id": "job",
                    "workflow_id": "workflow",
                    "stage_id": "stage",
                    "lease_identity_sha256": "a" * 64,
                    "worker_id": "worker-host-test",
                })


if __name__ == "__main__":
    unittest.main()
