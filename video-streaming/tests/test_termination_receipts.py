"""Ed25519 authenticity and tamper-resistance tests for Attempt receipts."""
import unittest
from datetime import datetime, timezone
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding, PrivateFormat, PublicFormat, NoEncryption,
)

from video_streaming.execution.termination_receipts import (
    TerminationReceiptError,
    sign_termination_receipt,
    verify_termination_receipt,
)


class TerminationReceiptTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.private_bytes = self.private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        self.public_bytes = self.private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        attempt_id = str(uuid4())
        self.payload = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "job_id": str(uuid4()),
            "workflow_id": str(uuid4()),
            "stage_id": str(uuid4()),
            "lease_identity_sha256": "a" * 64,
            "worker_id": "worker-test-1",
            "scope_id": "attempt-" + attempt_id,
            "scope_device": 1,
            "scope_inode": 2,
            "boot_id": str(uuid4()),
            "monotonic_ns": 123456789,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "outcome": "CGROUP_KILL",
            "process_exit_codes": [-9, 0],
        }

    def test_signed_receipt_verifies_against_trusted_key(self):
        envelope = sign_termination_receipt(
            self.payload, "worker-key-2026-12", self.private_bytes
        )
        verified = verify_termination_receipt(
            envelope, {"worker-key-2026-12": self.public_bytes}
        )
        self.assertEqual(verified["payload"], self.payload)
        self.assertEqual(len(verified["receipt_sha256"]), 64)
        self.assertEqual(len(verified["signature_sha256"]), 64)

    def test_unknown_key_and_tampered_payload_are_rejected(self):
        envelope = sign_termination_receipt(
            self.payload, "worker-key-2026-12", self.private_bytes
        )
        with self.assertRaises(TerminationReceiptError):
            verify_termination_receipt(envelope, {})
        tampered = dict(envelope)
        tampered["payload"] = dict(envelope["payload"], worker_id="other-worker")
        with self.assertRaises(TerminationReceiptError):
            verify_termination_receipt(
                tampered, {"worker-key-2026-12": self.public_bytes}
            )

    def test_payload_cannot_bind_another_attempt_cgroup(self):
        payload = dict(self.payload, scope_id="attempt-" + str(uuid4()))
        with self.assertRaises(TerminationReceiptError):
            sign_termination_receipt(
                payload, "worker-key-2026-12", self.private_bytes
            )


if __name__ == "__main__":
    unittest.main()
