"""Ed25519 authenticity and tamper-resistance tests for Attempt receipts."""
import base64
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding, PrivateFormat, PublicFormat, NoEncryption,
)

from video_streaming.execution.supervisor import reconcile_orphaned_attempt_cgroups
from video_streaming.execution.termination_receipts import (
    TerminationReceiptError,
    sign_termination_receipt,
    verify_termination_receipt,
)
from video_streaming.workflows.repository import (
    _operation_requires_termination_evidence,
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

    def test_operation_contract_controls_termination_evidence_requirement(self):
        self.assertFalse(_operation_requires_termination_evidence(
            "video.input.check", cgroup_enabled=True
        ))
        self.assertTrue(_operation_requires_termination_evidence(
            "video.hls.package", cgroup_enabled=True
        ))
        self.assertFalse(_operation_requires_termination_evidence(
            "video.hls.package", cgroup_enabled=False
        ))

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

    def test_non_string_receipt_fields_raise_documented_error(self):
        envelope = sign_termination_receipt(
            self.payload, "worker-key-2026-12", self.private_bytes
        )
        for field, value in (
                ("outcome", []),
                ("lease_identity_sha256", None)):
            malformed = dict(envelope)
            malformed["payload"] = dict(envelope["payload"], **{field: value})
            with self.subTest(field=field):
                with self.assertRaises(TerminationReceiptError):
                    verify_termination_receipt(
                        malformed, {"worker-key-2026-12": self.public_bytes}
                    )

    def test_receipt_rejects_unsafe_host_and_key_identifiers(self):
        unsafe_worker = dict(self.payload, worker_id="worker-host\nforged")
        unicode_worker = dict(self.payload, worker_id="wörker")
        with self.assertRaises(TerminationReceiptError):
            sign_termination_receipt(
                unicode_worker, "worker-key-2026-12", self.private_bytes
            )
        with self.assertRaises(TerminationReceiptError):
            sign_termination_receipt(
                unsafe_worker, "worker-key-2026-12", self.private_bytes
            )
        with self.assertRaises(TerminationReceiptError):
            sign_termination_receipt(
                self.payload, "worker-key\nforged", self.private_bytes
            )

    def test_supervisor_rejects_non_finite_cleanup_timeout(self):
        with self.assertRaisesRegex(ValueError, "cleanup_timeout_seconds"):
            reconcile_orphaned_attempt_cgroups(
                None, None, None, None, None,
                worker_id="worker-test-1",
                cleanup_timeout_seconds=float("nan"),
            )

    def test_supervisor_accepts_worker_cleanup_timeout_above_legacy_limit(self):
        class Result:
            def scalars(self):
                return self

            def all(self):
                return []

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, statement):
                return Result()

        class Repository:
            def _session(self):
                return Session()

        result = reconcile_orphaned_attempt_cgroups(
            Repository(), None, None, None, None,
            worker_id="worker-test-1", cleanup_timeout_seconds=121,
        )
        self.assertEqual(result["status"], "reconciled")

    def test_expired_attempt_cgroup_gets_supervisor_restart_receipt(self):
        attempt_id = str(uuid4())
        job_id = str(uuid4())
        workflow_id = str(uuid4())
        stage_id = str(uuid4())
        attempt = SimpleNamespace(
            id=attempt_id,
            state="RUNNING",
            lease_expires_at=datetime.now(timezone.utc),
            lease_token_hash="b" * 64,
            lease_owner="worker-restarted",
        )
        stage = SimpleNamespace(id=stage_id)
        workflow = SimpleNamespace(id=workflow_id, job_id=job_id)
        reservation = SimpleNamespace(
            lease_token_hash="b" * 64,
            lease_owner="worker-restarted",
        )

        class Result:
            def scalars(self):
                return self

            def all(self):
                return [(attempt, stage, workflow, reservation)]

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, statement):
                return Result()

        class Repository:
            def __init__(self):
                self.receipt = None
                self.record_count = 0
                self.operations = []
                self.scan_failures = []

            def _session(self):
                return Session()

            def reconcile_recorded_supervisor_termination_receipt(self, unused):
                self.operations.append("reconcile")
                if self.receipt is None:
                    return None
                return {"reservation_state": "EXPIRED"}

            def fence_supervisor_scope_for_termination(
                    self, attempt_id, worker_id, lease_identity_sha256, seal_scope):
                self.operations.append("fence")
                seal_scope()
                return lease_identity_sha256

            def mark_supervisor_scan_failed(self, attempt_id, reason, now=None):
                self.scan_failures.append((attempt_id, reason))
                return True

            def mark_supervisor_scope_cleanup_complete(self, attempt_id, now=None):
                return True

            def record_supervisor_termination_receipt(self, envelope, public_keys):
                self.record_count += 1
                self.operations.append("record")
                self.receipt = (envelope, public_keys)
                return {"reservation_state": "EXPIRED"}

        repository = Repository()
        with tempfile.TemporaryDirectory() as root:
            scope = os.path.join(root, "attempt-" + attempt_id)
            os.mkdir(scope)
            events_path = os.path.join(scope, "cgroup.events")
            with open(events_path, "w") as stream:
                stream.write("populated 1\nfrozen 0\n")
            with open(os.path.join(scope, "pids.max"), "w") as stream:
                stream.write("64")
            kill_path = os.path.join(scope, "cgroup.kill")
            with open(kill_path, "w") as stream:
                stream.write("")
            def wait_empty(scope_path, timeout_seconds):
                repository.operations.append("empty")
                with open(os.path.join(scope_path, "cgroup.events"), "w") as stream:
                    stream.write("populated 0\nfrozen 0\n")
                return True
            public_ring = json.dumps({
                "worker-key": base64.b64encode(self.public_bytes).decode("ascii")
            })
            with patch(
                "video_streaming.execution.supervisor._wait_for_empty",
                side_effect=wait_empty,
            ), patch("video_streaming.execution.supervisor.os.rmdir"):
                result = reconcile_orphaned_attempt_cgroups(
                    repository,
                    root,
                    "worker-key",
                    base64.b64encode(self.private_bytes).decode("ascii"),
                    public_ring,
                    worker_id="worker-restarted",
                )
            with open(kill_path, "r") as stream:
                self.assertEqual(stream.read(), "1")
            # An already-empty scope can be cleaned after a persisted receipt
            # without issuing another kill or signing a second receipt.
            with open(events_path, "w") as stream:
                stream.write("populated 0\nfrozen 0\n")
            repository.operations.clear()
            with patch(
                "video_streaming.execution.supervisor._wait_for_empty",
                side_effect=wait_empty,
            ), patch("video_streaming.execution.supervisor.os.rmdir"):
                replay = reconcile_orphaned_attempt_cgroups(
                    repository,
                    root,
                    "worker-key",
                    base64.b64encode(self.private_bytes).decode("ascii"),
                    public_ring,
                    worker_id="worker-restarted",
                )
            self.assertEqual(replay["receipts"], 1)
            self.assertEqual(replay["failed"], 0)
            self.assertEqual(repository.scan_failures, [])
            with open(kill_path, "r") as stream:
                self.assertEqual(stream.read(), "1")
            self.assertEqual(repository.record_count, 1)
            self.assertEqual(repository.operations, ["reconcile"])
        self.assertEqual(result["receipts"], 1)
        envelope, trusted_keys = repository.receipt
        self.assertEqual(envelope["payload"]["outcome"], "CGROUP_KILL")
        self.assertEqual(envelope["payload"]["attempt_id"], attempt_id)
        self.assertEqual(envelope["payload"]["lease_identity_sha256"], "b" * 64)
        self.assertEqual(trusted_keys["worker-key"], self.public_bytes)
        self.assertEqual(repository.record_count, 1)


    def test_missing_cgroup_scopes_do_not_stall_bounded_supervisor_scan(self):
        attempts = [
            SimpleNamespace(
                id=str(uuid4()), state="FAILED",
                lease_token_hash="b" * 64, lease_owner="worker",
            ),
            SimpleNamespace(
                id=str(uuid4()), state="RETRYABLE",
                lease_token_hash="b" * 64, lease_owner="worker",
            ),
            SimpleNamespace(
                id=str(uuid4()), state="FAILED",
                lease_token_hash="b" * 64, lease_owner="worker",
            ),
        ]
        stage = SimpleNamespace(id=str(uuid4()))
        workflow = SimpleNamespace(id=str(uuid4()), job_id=str(uuid4()))
        reservations = {
            attempt.id: SimpleNamespace(
                state="RECONCILE_REQUIRED",
                lease_expires_at=datetime.now(timezone.utc),
                supervisor_scan_attempted_at=None,
                lease_token_hash="b" * 64,
                lease_owner="worker",
                pool_id="cpu-pool",
                cpu_units=1,
            )
            for attempt in attempts
        }

        class Result:
            def scalars(self):
                return self

            def all(self):
                return [
                    (attempt, stage, workflow, reservations[attempt.id])
                    for attempt in attempts[:2]
                ]

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, statement):
                return Result()

        class Repository:
            def __init__(self):
                self.missing = []
                self.receipts = []
                self.scan_failures = []

            def _session(self):
                return Session()

            def reconcile_recorded_supervisor_termination_receipt(self, attempt_id):
                return None

            def mark_supervisor_scope_missing(self, attempt_id, now=None):
                self.missing.append(attempt_id)
                attempts[:] = [
                    attempt for attempt in attempts if attempt.id != attempt_id
                ]
                return True

            def fence_supervisor_scope_for_termination(
                    self, attempt_id, worker_id, lease_identity_sha256, seal_scope):
                reservation = reservations[attempt_id]
                if worker_id != reservation.lease_owner:
                    return False
                seal_scope()
                return lease_identity_sha256

            def mark_supervisor_scan_failed(self, attempt_id, reason, now=None):
                self.scan_failures.append((attempt_id, reason))
                return True

            def mark_supervisor_scope_cleanup_complete(self, attempt_id, now=None):
                return True

            def record_supervisor_termination_receipt(self, envelope, public_keys):
                self.receipts.append(envelope)
                return {"reservation_state": "EXPIRED"}

        repository = Repository()
        with tempfile.TemporaryDirectory() as root:
            permission_attempt_id = attempts[0].id
            missing_attempt_id = attempts[1].id
            valid_attempt_id = attempts[2].id
            permission_scope = os.path.join(
                root, "attempt-" + permission_attempt_id
            )
            os.mkdir(permission_scope)
            with open(os.path.join(permission_scope, "cgroup.events"), "w") as stream:
                stream.write("populated 0\nfrozen 0\n")
            with open(os.path.join(permission_scope, "pids.max"), "w") as stream:
                stream.write("64")
            valid_scope = os.path.join(root, "attempt-" + valid_attempt_id)
            os.mkdir(valid_scope)
            with open(os.path.join(valid_scope, "cgroup.events"), "w") as stream:
                stream.write("populated 0\nfrozen 0\n")
            with open(os.path.join(valid_scope, "pids.max"), "w") as stream:
                stream.write("64")
            public_ring = json.dumps({
                "worker-key": base64.b64encode(self.public_bytes).decode("ascii")
            })
            real_stat = os.stat

            def stat_with_temporary_permission_error(path, *args, **kwargs):
                if os.fspath(path) == permission_scope:
                    raise PermissionError("temporary scope inspection denial")
                return real_stat(path, *args, **kwargs)

            with patch(
                "video_streaming.execution.supervisor.os.stat",
                side_effect=stat_with_temporary_permission_error,
            ), patch("video_streaming.execution.supervisor.os.rmdir"):
                first = reconcile_orphaned_attempt_cgroups(
                    repository,
                    root,
                    "worker-key",
                    base64.b64encode(self.private_bytes).decode("ascii"),
                    public_ring,
                    worker_id="worker",
                    limit=2,
                )
            with patch("video_streaming.execution.supervisor.os.rmdir"):
                second = reconcile_orphaned_attempt_cgroups(
                    repository,
                    root,
                    "worker-key",
                    base64.b64encode(self.private_bytes).decode("ascii"),
                    public_ring,
                    worker_id="worker",
                    limit=2,
                )
            with open(os.path.join(valid_scope, "pids.max"), "r") as stream:
                self.assertEqual(stream.read(), "0")

        self.assertEqual(first["scanned"], 2)
        self.assertEqual(first["receipts"], 0)
        self.assertEqual(first["failed"], 1)
        self.assertEqual(repository.missing, [missing_attempt_id])
        self.assertIn(
            (permission_attempt_id, "scope_lookup_failed"),
            repository.scan_failures,
        )
        self.assertEqual(second["scanned"], 2)
        self.assertEqual(second["receipts"], 2)
        self.assertEqual(second["failed"], 0)
        self.assertEqual(len(repository.receipts), 2)
        self.assertEqual(
            {item["payload"]["attempt_id"] for item in repository.receipts},
            {permission_attempt_id, valid_attempt_id},
        )

    def test_unreserved_process_group_attempt_is_host_scoped_and_cleaned(self):
        attempt = SimpleNamespace(
            id=str(uuid4()),
            state="FAILED",
            lease_token_hash="c" * 64,
            lease_owner="worker-unreserved",
            lease_expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        stage = SimpleNamespace(
            id=str(uuid4()), operation="video.hls.package"
        )
        workflow = SimpleNamespace(id=str(uuid4()), job_id=str(uuid4()))

        class Result:
            def scalars(self):
                return self

            def all(self):
                return [(attempt, stage, workflow, None)]

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, statement):
                return Result()

        class Repository:
            def __init__(self):
                self.receipts = []
                self.fences = []

            def _session(self):
                return Session()

            def reconcile_recorded_supervisor_termination_receipt(self, attempt_id):
                return None

            def mark_supervisor_scan_failed(self, attempt_id, reason, now=None):
                return True

            def mark_supervisor_scope_missing(self, attempt_id, now=None):
                raise AssertionError("unreserved Attempts have no reservation to quarantine")

            def fence_supervisor_scope_for_termination(
                    self, attempt_id, worker_id, lease_identity_sha256, seal_scope):
                self.fences.append((attempt_id, worker_id, lease_identity_sha256))
                seal_scope()
                return lease_identity_sha256

            def record_supervisor_termination_receipt(self, envelope, public_keys):
                self.receipts.append(envelope)
                return {"reservation_state": None}

        repository = Repository()
        with tempfile.TemporaryDirectory() as root:
            scope = os.path.join(root, "attempt-" + attempt.id)
            os.mkdir(scope)
            with open(os.path.join(scope, "cgroup.events"), "w") as stream:
                stream.write("populated 0\nfrozen 0\n")
            with open(os.path.join(scope, "pids.max"), "w") as stream:
                stream.write("64")
            public_ring = json.dumps({
                "worker-key": base64.b64encode(self.public_bytes).decode("ascii")
            })
            with patch("video_streaming.execution.supervisor.os.rmdir"):
                result = reconcile_orphaned_attempt_cgroups(
                    repository,
                    root,
                    "worker-key",
                    base64.b64encode(self.private_bytes).decode("ascii"),
                    public_ring,
                    worker_id="worker-unreserved",
                    limit=10,
                )

        self.assertEqual(result["receipts"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(
            repository.fences,
            [(attempt.id, "worker-unreserved", "c" * 64)],
        )
        self.assertEqual(len(repository.receipts), 1)
        public_key = base64.b64decode(json.loads(public_ring)["worker-key"])
        verified = verify_termination_receipt(
            repository.receipts[0], {"worker-key": public_key}
        )
        self.assertEqual(verified["payload"]["attempt_id"], attempt.id)

    def test_stored_receipt_retries_scope_cleanup_after_commit(self):
        attempt = SimpleNamespace(
            id=str(uuid4()), state="FAILED", lease_expires_at=None,
            lease_token_hash=None, lease_owner=None,
        )
        stage = SimpleNamespace(id=str(uuid4()))
        workflow = SimpleNamespace(id=str(uuid4()), job_id=str(uuid4()))
        reservation = SimpleNamespace(
            state="EXPIRED",
            lease_owner="worker-cleanup",
            decision_json={"supervisor_scope_cleanup_pending": True},
        )

        class Result:
            def scalars(self):
                return self

            def all(self):
                return [(attempt, stage, workflow, reservation)]

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, statement):
                return Result()

        class Repository:
            def __init__(self):
                self.scan_failures = []
                self.cleanup_completed = []

            def _session(self):
                return Session()

            def reconcile_recorded_supervisor_termination_receipt(self, attempt_id):
                return {"found": True, "reservation_state": "EXPIRED"}

            def mark_supervisor_scan_failed(self, attempt_id, reason, now=None):
                self.scan_failures.append((attempt_id, reason))
                return True

            def mark_supervisor_scope_cleanup_complete(self, attempt_id, now=None):
                self.cleanup_completed.append(attempt_id)
                return True

        repository = Repository()
        with tempfile.TemporaryDirectory() as root:
            scope = os.path.join(root, "attempt-" + attempt.id)
            os.mkdir(scope)
            with open(os.path.join(scope, "cgroup.events"), "w") as stream:
                stream.write("populated 0\nfrozen 0\n")
            first = reconcile_orphaned_attempt_cgroups(
                repository, root, None, None, None,
                worker_id="worker-cleanup",
                limit=10,
            )
            with patch("video_streaming.execution.supervisor.os.rmdir"):
                second = reconcile_orphaned_attempt_cgroups(
                    repository, root, None, None, None,
                    worker_id="worker-cleanup",
                    limit=10,
                )

        self.assertEqual(first["receipts"], 1)
        self.assertEqual(first["failed"], 1)
        self.assertEqual(
            repository.scan_failures,
            [(attempt.id, "scope_cleanup_pending")],
        )
        self.assertEqual(second["receipts"], 1)
        self.assertEqual(second["failed"], 0)
        self.assertEqual(repository.cleanup_completed, [attempt.id])

    def test_persisted_receipt_reconciles_after_worker_removed_cgroup(self):
        attempt = SimpleNamespace(id=str(uuid4()), state="FAILED")
        stage = SimpleNamespace(id=str(uuid4()))
        workflow = SimpleNamespace(id=str(uuid4()), job_id=str(uuid4()))
        reservation = SimpleNamespace(
            lease_expires_at=datetime.now(timezone.utc),
            lease_owner="worker-test-1",
            state="RECONCILE_REQUIRED",
        )

        class Result:
            def scalars(self):
                return self

            def all(self):
                return [(attempt, stage, workflow, reservation)]

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, statement):
                return Result()

        class Repository:
            def __init__(self):
                self.reconciled = []

            def _session(self):
                return Session()

            def reconcile_recorded_supervisor_termination_receipt(self, attempt_id):
                self.reconciled.append(attempt_id)
                return {"reservation_state": "EXPIRED"}

            def mark_supervisor_scope_cleanup_complete(self, attempt_id, now=None):
                return True

            def record_supervisor_termination_receipt(self, envelope, public_keys):
                raise AssertionError("an already-persisted receipt must not be re-recorded")

        repository = Repository()
        with tempfile.TemporaryDirectory() as root:
            result = reconcile_orphaned_attempt_cgroups(
                repository,
                root,
                None,
                None,
                None,
                worker_id="worker-test-1",
            )
        self.assertEqual(result["receipts"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(repository.reconciled, [attempt.id])

    def test_supervisor_scan_is_scoped_to_the_configured_host_identity(self):
        class Result:
            def scalars(self):
                return self

            def all(self):
                return []

        class Session:
            def __init__(self):
                self.statement = None

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, statement):
                self.statement = statement
                return Result()

        class Repository:
            def __init__(self):
                self.session = Session()

            def _session(self):
                return self.session

        repository = Repository()
        result = reconcile_orphaned_attempt_cgroups(
            repository,
            None,
            None,
            None,
            None,
            worker_id="worker-host-a",
        )
        compiled = repository.session.statement.compile()
        self.assertIn("worker_id", str(compiled))
        self.assertIn("workflow_attempt_scope_ownership", str(compiled))
        self.assertIn("worker-host-a", compiled.params.values())
        self.assertEqual(result["scanned"], 0)

    def test_supervisor_rejects_an_unconfigured_host_identity(self):
        with self.assertRaisesRegex(ValueError, "worker_id"):
            reconcile_orphaned_attempt_cgroups(
                None, None, None, None, None, worker_id=""
            )
        with self.assertRaisesRegex(ValueError, "worker_id"):
            reconcile_orphaned_attempt_cgroups(
                None, None, None, None, None, worker_id="wörker"
            )

    def test_payload_cannot_bind_another_attempt_cgroup(self):
        payload = dict(self.payload, scope_id="attempt-" + str(uuid4()))
        with self.assertRaises(TerminationReceiptError):
            sign_termination_receipt(
                payload, "worker-key-2026-12", self.private_bytes
            )


if __name__ == "__main__":
    unittest.main()
