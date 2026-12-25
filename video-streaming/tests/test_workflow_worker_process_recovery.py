"""OS-process crash/restart acceptance test for durable Celery execution.

The first worker is a separate OS process using the solo pool. It is killed
while a handler owns a committed Attempt, including a variant with a real
FFmpeg child process. After the Attempt lease and Redis visibility timeout
expire, a replacement worker must consume the original redelivered message
without the test publishing a replacement message. The acceptance cases also
cover a real FFmpeg child and a callback accepted before worker termination.
"""
import hashlib
import json
import multiprocessing
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import redis
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding, PrivateFormat, NoEncryption, PublicFormat,
)

from video_streaming import settings
from video_streaming.celery import celery_app
from video_streaming.workflows.repository import (
    AttemptRecord, StageRecord, WorkflowRecord, WorkflowRepository,
)
from video_streaming.execution.termination_receipts import sign_termination_receipt


def _worker_process(
        database_url, broker_url, result_backend, queue, marker_prefix,
        run_ffmpeg=False, webhook_url=None, artifact_dir=None,
):
    """Start a real Celery worker process with an isolated test handler."""
    from unittest.mock import patch

    from video_streaming import settings as child_settings
    from video_streaming.workflows import tasks

    client = redis.Redis.from_url(broker_url)

    def handler(_node, _context):
        invocation = client.incr(marker_prefix + ":invocations")
        if invocation == 1:
            if run_ffmpeg:
                ffmpeg = shutil.which("ffmpeg")
                if not ffmpeg:
                    client.set(marker_prefix + ":ffmpeg_missing", "1", ex=60)
                    raise RuntimeError(
                        "ffmpeg is required for process-recovery acceptance"
                    )
                version = subprocess.run(
                    [ffmpeg, "-version"],
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.splitlines()[0]
                client.set(marker_prefix + ":ffmpeg_version", version, ex=60)
                process = subprocess.Popen(
                    [
                        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                        "-f", "lavfi", "-re", "-i", "testsrc=size=64x64:rate=1",
                        "-t", "120", "-progress", "pipe:1", "-stats_period", "0.1",
                        "-f", "null", "-",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    start_new_session=True,
                )
                client.set(marker_prefix + ":ffmpeg_pid", str(process.pid), ex=60)
                client.set(marker_prefix + ":entered", "1", ex=60)
                for line in process.stdout:
                    if line.startswith("frame="):
                        try:
                            frame = int(line.split("=", 1)[1].strip())
                        except ValueError:
                            continue
                        if frame >= 1:
                            client.set(marker_prefix + ":ffmpeg_frame_seen", "1", ex=60)
                exit_code = process.wait()
                client.set(marker_prefix + ":ffmpeg_exit", str(exit_code), ex=60)
                if exit_code != 0:
                    raise RuntimeError(
                        "ffmpeg child exited unexpectedly: {}".format(exit_code)
                    )
            else:
                client.set(marker_prefix + ":entered", "1", ex=60)
                while not client.exists(marker_prefix + ":release"):
                    time.sleep(0.05)
        return {"validation_report": {"valid": True, "errors": []}}

    if webhook_url:
        from video_streaming.workflows.publication_handlers import (
            build_publication_handlers,
        )
        from video_streaming.workflows.artifact_store import artifact_uri

        class _FileArtifactStore:
            def __init__(self, root):
                self.root = root

            def put_bytes(
                self, payload, logical_key, attempt_id, media_type=None,
                on_chunk=None,
            ):
                relative = os.path.join(attempt_id, *logical_key.split("/"))
                path = os.path.join(self.root, relative)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as target:
                    target.write(payload)
                if payload and on_chunk:
                    on_chunk(len(payload))
                return {
                    "uri": artifact_uri(
                        "artifacts",
                        "{}/{}".format(attempt_id, logical_key),
                    ),
                    "size_bytes": len(payload),
                    "checksum_sha256": hashlib.sha256(payload).hexdigest(),
                    "media_type": media_type,
                }

        def webhook_requester(
            destination, body, connect_timeout, read_timeout,
            allow_loopback, headers,
        ):
            request = urllib.request.Request(
                destination, data=body, headers=headers, method="POST"
            )
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({})
            )
            response = opener.open(request, timeout=read_timeout)
            callback_count = client.incr(marker_prefix + ":callback_requests")
            if callback_count == 1:
                client.set(marker_prefix + ":callback_accepted", "1", ex=60)
                client.set(marker_prefix + ":callback_waiting", "1", ex=60)
                while not client.exists(marker_prefix + ":release"):
                    time.sleep(0.05)
            return response

        def handler_factory(repository, artifact_store):
            handlers = {
                operation: handler
                for operation in __import__(
                    "video_streaming.workflows.execution_plan",
                    fromlist=["PLAN_OPERATIONS"],
                ).PLAN_OPERATIONS
            }
            handlers.update(
                build_publication_handlers(
                    s3_client=object(),
                    repository=repository,
                    artifact_store=artifact_store,
                    webhook_requester=webhook_requester,
                    webhook_secret_resolver=lambda _job_id, _secret_ref: webhook_url,
                )
            )
            return handlers

        artifact_store = _FileArtifactStore(artifact_dir)
    else:
        handlers = {
            operation: handler
            for operation in __import__(
                "video_streaming.workflows.execution_plan",
                fromlist=["PLAN_OPERATIONS"],
            ).PLAN_OPERATIONS
        }
        handler_factory = lambda **_kwargs: handlers
        artifact_store = object()

    repository = WorkflowRepository(
        database_url, create_schema=True, pool_size=2, max_overflow=2
    )
    celery_app.conf.update(
        broker_url=broker_url,
        result_backend=result_backend,
        task_default_queue=queue,
        task_always_eager=False,
        task_ignore_result=False,
        worker_prefetch_multiplier=1,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        broker_transport_options={"visibility_timeout": 2},
    )
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(
                child_settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", True
            ))
            stack.enter_context(patch.object(
                child_settings, "WORKFLOW_ATTEMPT_LEASE_TTL_SECONDS", 2
            ))
            stack.enter_context(patch.object(
                tasks, "get_workflow_repository", return_value=repository
            ))
            stack.enter_context(patch.object(
                tasks, "_build_artifact_store", return_value=artifact_store
            ))
            stack.enter_context(patch.object(
                tasks, "_load_handler_factory", return_value=handler_factory
            ))
            client.set(marker_prefix + ":ready", "1", ex=60)
            celery_app.worker_main([
                "worker", "--pool=solo", "--concurrency=1",
                "--loglevel=WARNING", "--without-gossip", "--without-mingle",
                "--without-heartbeat", "--queues=" + queue,
            ])
    finally:
        repository.close()
        client.close()


@unittest.skipUnless(
    os.environ.get("WORKFLOW_DATABASE_URL")
    and os.environ.get("WORKFLOW_TEST_BROKER_URL")
    and os.environ.get("WORKFLOW_TEST_RESULT_BACKEND"),
    "PostgreSQL and Redis integration URLs are required",
)
class DurableWorkerProcessRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.database_url = os.environ["WORKFLOW_DATABASE_URL"]
        self.broker_url = os.environ["WORKFLOW_TEST_BROKER_URL"]
        self.result_backend = os.environ["WORKFLOW_TEST_RESULT_BACKEND"]
        self.queue = "durable-process-" + uuid.uuid4().hex
        self.marker = "durable-process-test:" + uuid.uuid4().hex
        self.redis = redis.Redis.from_url(self.broker_url)
        self.repository = WorkflowRepository(
            self.database_url, create_schema=True, pool_size=2, max_overflow=2
        )
        celery_app.conf.update(
            broker_url=self.broker_url,
            result_backend=self.result_backend,
            task_default_queue=self.queue,
            task_always_eager=False,
            task_ignore_result=False,
            worker_prefetch_multiplier=1,
            task_acks_late=True,
            task_reject_on_worker_lost=True,
            broker_transport_options={"visibility_timeout": 2},
        )
        self.workers = []
        self.callback_server = None
        self.callback_server_thread = None

    def tearDown(self):
        for process in self.workers:
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
        ffmpeg_pid = self.redis.get(self.marker + ":ffmpeg_pid")
        if ffmpeg_pid:
            try:
                os.killpg(int(ffmpeg_pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        if self.callback_server is not None:
            self.callback_server.shutdown()
            self.callback_server.server_close()
            if self.callback_server_thread is not None:
                self.callback_server_thread.join(timeout=5)
        self.repository.close()
        self.redis.delete(
            self.marker + ":ready", self.marker + ":entered",
            self.marker + ":release", self.marker + ":invocations",
            self.marker + ":ffmpeg_pid", self.marker + ":ffmpeg_exit",
            self.marker + ":ffmpeg_missing", self.marker + ":ffmpeg_version",
            self.marker + ":ffmpeg_frame_seen",
            self.marker + ":callback_requests", self.marker + ":callback_accepted",
            self.marker + ":callback_waiting",
        )
        self.redis.close()

    def _start_worker(
        self, suffix, run_ffmpeg=False, webhook_url=None, artifact_dir=None
    ):
        process = multiprocessing.get_context("spawn").Process(
            target=_worker_process,
            args=(
                self.database_url, self.broker_url, self.result_backend,
                self.queue, self.marker, run_ffmpeg, webhook_url, artifact_dir,
            ),
            name="durable-celery-" + suffix,
        )
        process.start()
        self.workers.append(process)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.redis.exists(self.marker + ":ready"):
                return process
            if not process.is_alive():
                self.fail("Celery worker process exited during startup")
            time.sleep(0.05)
        self.fail("Celery worker process did not become ready")

    def test_killed_worker_process_is_recovered_by_restarted_process(self):
        from video_streaming.workflows.execution_plan import PLAN_OPERATIONS
        from video_streaming.workflows import tasks

        job_id = str(uuid.uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "root",
                "operation": "video.input.check",
                "stage_key": "root",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 0,
                    "max_delay_seconds": 1,
                },
                "resource_profile": "control",
            }],
        }
        snapshot = self.repository.create_job(
            job_id=job_id,
            idempotency_key="process-recovery-" + job_id,
            request_hash="d" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        # create_job returns the accepted Job metadata; fetch immutable plan
        plan_snapshot = self.repository.get_execution_plan(job_id)
        args = (
            job_id, "root", plan_snapshot["workflow_id"],
            plan_snapshot["workflow_version"], plan_snapshot["fingerprint"],
        )

        first_worker = self._start_worker("first")
        first_delivery = tasks.execute_node.apply_async(args=args, queue=self.queue)
        deadline = time.monotonic() + 20
        while (
            time.monotonic() < deadline
            and not self.redis.exists(self.marker + ":entered")
        ):
            if not first_worker.is_alive():
                self.fail("first worker exited before entering the handler")
            time.sleep(0.05)
        self.assertTrue(self.redis.exists(self.marker + ":entered"))

        # This is an actual OS process kill while the DB Attempt is RUNNING.
        os.kill(first_worker.pid, signal.SIGKILL)
        first_worker.join(timeout=10)
        self.assertFalse(first_worker.is_alive())
        self.assertEqual(first_worker.exitcode, -signal.SIGKILL)

        # The test harness acts as the local supervisor: it observed the
        # worker process exit after SIGKILL. Authenticate that observation for
        # the exact Attempt lease before allowing redelivery recovery. This is
        # not kernel cgroup-v2 acceptance; deployed cgroup evidence remains #369.
        with self.repository._session() as session:
            attempt = session.query(AttemptRecord).join(
                StageRecord, StageRecord.id == AttemptRecord.stage_id
            ).join(
                WorkflowRecord, WorkflowRecord.id == StageRecord.workflow_id
            ).filter(
                WorkflowRecord.job_id == job_id,
                StageRecord.stage_key == "root",
            ).one()
            stage = session.get(StageRecord, attempt.stage_id)
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            lease_hash = attempt.lease_token_hash
            lease_owner = attempt.lease_owner
            attempt_id = attempt.id
        private_key = Ed25519PrivateKey.generate()
        private_seed = private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        public_key = private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        proc_stat = os.stat("/proc")
        key_id = "process-recovery-test-supervisor"
        receipt_payload = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "job_id": job_id,
            "workflow_id": workflow.id,
            "stage_id": stage.id,
            "lease_identity_sha256": lease_hash,
            "worker_id": lease_owner,
            "scope_id": "attempt-" + attempt_id,
            "scope_device": max(1, int(proc_stat.st_dev)),
            "scope_inode": max(1, int(proc_stat.st_ino)),
            "boot_id": str(uuid.uuid4()),
            "monotonic_ns": max(1, time.monotonic_ns()),
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "outcome": "SUPERVISOR_RESTART",
            "process_exit_codes": [-int(signal.SIGKILL)],
        }
        receipt = sign_termination_receipt(
            receipt_payload, key_id, private_seed
        )
        self.repository.record_supervisor_termination_receipt(
            receipt, {key_id: public_key}
        )

        # Do not publish a replacement task from the test. The original
        # unacknowledged Redis delivery must become visible after the configured
        # 2s visibility timeout and be consumed by the replacement OS process.
        time.sleep(2.5)
        self.redis.delete(self.marker + ":ready")
        second_worker = self._start_worker("replacement")
        outcome = first_delivery.get(timeout=30)
        self.assertEqual(
            outcome["status"],
            "completed",
            "callback redelivery did not complete; executor outcome={!r}".format(
                outcome
            ),
        )

        deadline = time.monotonic() + 15
        finished = None
        while time.monotonic() < deadline:
            finished = self.repository.get_job_snapshot(job_id)
            if finished and finished["status"] == "FINISHED":
                break
            time.sleep(0.05)
        self.assertIsNotNone(finished)
        self.assertEqual(finished["status"], "FINISHED")
        attempts = finished["stages"][0]["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0]["status"], "RETRYABLE")
        self.assertEqual(attempts[1]["status"], "SUCCEEDED")
        self.assertEqual(int(self.redis.get(self.marker + ":invocations")), 2)
        self.assertTrue(second_worker.is_alive())
        self.redis.set(self.marker + ":release", "1", ex=5)
        second_worker.terminate()
        second_worker.join(timeout=10)

    def test_worker_kill_during_ffmpeg_recovers_after_restart(self):
        from video_streaming.workflows import tasks

        job_id = str(uuid.uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "root",
                "operation": "video.input.check",
                "stage_key": "root",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 0,
                    "max_delay_seconds": 1,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="ffmpeg-process-recovery-" + job_id,
            request_hash="f" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        plan_snapshot = self.repository.get_execution_plan(job_id)
        args = (
            job_id, "root", plan_snapshot["workflow_id"],
            plan_snapshot["workflow_version"], plan_snapshot["fingerprint"],
        )

        first_worker = self._start_worker("ffmpeg-first", run_ffmpeg=True)
        first_delivery = tasks.execute_node.apply_async(args=args, queue=self.queue)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.redis.exists(
            self.marker + ":ffmpeg_frame_seen"
        ):
            if not first_worker.is_alive():
                self.fail("first worker exited before FFmpeg processed a frame")
            time.sleep(0.05)
        self.assertTrue(self.redis.exists(self.marker + ":entered"))
        self.assertTrue(
            self.redis.exists(self.marker + ":ffmpeg_frame_seen"),
            "FFmpeg did not report processing a frame before worker termination",
        )
        self.assertFalse(self.redis.exists(self.marker + ":ffmpeg_missing"))
        ffmpeg_pid_value = self.redis.get(self.marker + ":ffmpeg_pid")
        self.assertIsNotNone(
            ffmpeg_pid_value, "worker did not publish its FFmpeg child PID"
        )
        ffmpeg_pid = int(ffmpeg_pid_value)
        ffmpeg_version = self.redis.get(
            self.marker + ":ffmpeg_version"
        ).decode("utf-8")
        self.assertIn("ffmpeg version", ffmpeg_version.lower())
        print("FFMPEG_PROCESS_RECOVERY_VERSION=" + ffmpeg_version)

        def ffmpeg_is_running(pid):
            try:
                with open("/proc/{}/stat".format(pid), "r", encoding="utf-8") as stream:
                    state = stream.read().split()[2]
                return state not in {"Z", "X"}
            except FileNotFoundError:
                return False

        self.assertTrue(
            ffmpeg_is_running(ffmpeg_pid),
            "FFmpeg child exited before worker kill",
        )

        # Kill the real Celery worker while its handler is blocked in wait() on
        # a separately sessioned FFmpeg child process.
        os.kill(first_worker.pid, signal.SIGKILL)
        first_worker.join(timeout=10)
        self.assertFalse(first_worker.is_alive())
        self.assertEqual(first_worker.exitcode, -signal.SIGKILL)

        # The worker's FFmpeg child is intentionally outside the worker process
        # group. The test supervisor must terminate that process tree before it
        # signs the Attempt-bound termination receipt.
        try:
            os.killpg(ffmpeg_pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and ffmpeg_is_running(ffmpeg_pid):
            time.sleep(0.05)
        self.assertFalse(
            ffmpeg_is_running(ffmpeg_pid),
            "FFmpeg child survived supervisor kill",
        )

        with self.repository._session() as session:
            attempt = session.query(AttemptRecord).join(
                StageRecord, StageRecord.id == AttemptRecord.stage_id
            ).join(
                WorkflowRecord, WorkflowRecord.id == StageRecord.workflow_id
            ).filter(
                WorkflowRecord.job_id == job_id,
                StageRecord.stage_key == "root",
            ).one()
            stage = session.get(StageRecord, attempt.stage_id)
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            lease_hash = attempt.lease_token_hash
            lease_owner = attempt.lease_owner
            attempt_id = attempt.id
        private_key = Ed25519PrivateKey.generate()
        private_seed = private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        public_key = private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        proc_stat = os.stat("/proc")
        key_id = "ffmpeg-process-recovery-supervisor"
        receipt_payload = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "job_id": job_id,
            "workflow_id": workflow.id,
            "stage_id": stage.id,
            "lease_identity_sha256": lease_hash,
            "worker_id": lease_owner,
            "scope_id": "attempt-" + attempt_id,
            "scope_device": max(1, int(proc_stat.st_dev)),
            "scope_inode": max(1, int(proc_stat.st_ino)),
            "boot_id": str(uuid.uuid4()),
            "monotonic_ns": max(1, time.monotonic_ns()),
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "outcome": "SUPERVISOR_RESTART",
            "process_exit_codes": [-int(signal.SIGKILL), None],
        }
        receipt = sign_termination_receipt(receipt_payload, key_id, private_seed)
        self.repository.record_supervisor_termination_receipt(
            receipt, {key_id: public_key}
        )

        # Only the original unacknowledged broker delivery may recover this
        # Attempt; the test does not publish a replacement task.
        time.sleep(2.5)
        self.redis.delete(self.marker + ":ready")
        second_worker = self._start_worker("ffmpeg-replacement")
        outcome = first_delivery.get(timeout=30)
        self.assertEqual(outcome["status"], "completed")

        deadline = time.monotonic() + 15
        finished = None
        while time.monotonic() < deadline:
            finished = self.repository.get_job_snapshot(job_id)
            if finished and finished["status"] == "FINISHED":
                break
            time.sleep(0.05)
        self.assertIsNotNone(finished)
        self.assertEqual(finished["status"], "FINISHED")
        attempts = finished["stages"][0]["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0]["status"], "RETRYABLE")
        self.assertEqual(attempts[1]["status"], "SUCCEEDED")
        self.assertEqual(int(self.redis.get(self.marker + ":invocations")), 2)
        self.assertTrue(second_worker.is_alive())
        second_worker.terminate()
        second_worker.join(timeout=10)

    def test_worker_crash_after_callback_acceptance_retries_same_delivery_key(self):
        from video_streaming.workflows import tasks

        receiver_state = {
            "requests": [],
            "keys": set(),
            "logical_deliveries": 0,
            "duplicate_attempts": 0,
        }
        receiver_lock = threading.Lock()

        class IdempotentReceiver(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = self.rfile.read(length)
                delivery_key = self.headers.get("Idempotency-Key")
                with receiver_lock:
                    receiver_state["requests"].append({
                        "key": delivery_key,
                        "body": payload,
                    })
                    if delivery_key in receiver_state["keys"]:
                        receiver_state["duplicate_attempts"] += 1
                    else:
                        receiver_state["keys"].add(delivery_key)
                        receiver_state["logical_deliveries"] += 1
                self.send_response(202)
                self.send_header("Content-Length", "8")
                self.end_headers()
                self.wfile.write(b"accepted")

            def log_message(self, _format, *_args):
                return

        self.callback_server = ThreadingHTTPServer(
            ("127.0.0.1", 0), IdempotentReceiver
        )
        self.callback_server_thread = threading.Thread(
            target=self.callback_server.serve_forever, daemon=True
        )
        self.callback_server_thread.start()
        callback_url = "http://127.0.0.1:{}/callback".format(
            self.callback_server.server_address[1]
        )
        artifact_directory = tempfile.TemporaryDirectory()
        self.addCleanup(artifact_directory.cleanup)

        job_id = str(uuid.uuid4())
        plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "webhook",
                "operation": "video.webhook.deliver",
                "stage_key": "webhook",
                "depends_on": [],
                "parameters": {
                    "enabled": True,
                    "webhook_secret_ref": "acceptance-webhook-secret",
                },
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 0,
                    "max_delay_seconds": 1,
                },
                "resource_profile": "upload",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="webhook-crash-recovery-" + job_id,
            request_hash="a" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
        )
        plan_snapshot = self.repository.get_execution_plan(job_id)
        args = (
            job_id, "webhook", plan_snapshot["workflow_id"],
            plan_snapshot["workflow_version"], plan_snapshot["fingerprint"],
        )

        first_worker = self._start_worker(
            "callback-first",
            webhook_url=callback_url,
            artifact_dir=artifact_directory.name,
        )
        first_delivery = tasks.execute_node.apply_async(args=args, queue=self.queue)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.redis.exists(
            self.marker + ":callback_waiting"
        ):
            if not first_worker.is_alive():
                self.fail("first worker exited before callback acceptance")
            time.sleep(0.05)
        self.assertTrue(
            self.redis.exists(self.marker + ":callback_waiting"),
            "callback was not accepted before worker termination",
        )
        with receiver_lock:
            self.assertEqual(len(receiver_state["requests"]), 1)
            self.assertEqual(receiver_state["logical_deliveries"], 1)
            first_delivery_key = receiver_state["requests"][0]["key"]
        self.assertTrue(first_delivery_key)

        # The receiver has accepted the callback, but the requester wrapper is
        # blocked before the production handler can persist its success event
        # or receipt artifact. Kill the worker in that exact crash window.
        os.kill(first_worker.pid, signal.SIGKILL)
        first_worker.join(timeout=10)
        self.assertFalse(first_worker.is_alive())
        self.assertEqual(first_worker.exitcode, -signal.SIGKILL)

        with self.repository._session() as session:
            attempt = session.query(AttemptRecord).join(
                StageRecord, StageRecord.id == AttemptRecord.stage_id
            ).join(
                WorkflowRecord, WorkflowRecord.id == StageRecord.workflow_id
            ).filter(
                WorkflowRecord.job_id == job_id,
                StageRecord.stage_key == "webhook",
            ).one()
            stage = session.get(StageRecord, attempt.stage_id)
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            lease_hash = attempt.lease_token_hash
            lease_owner = attempt.lease_owner
            attempt_id = attempt.id
            workflow_id = workflow.id
            stage_id = stage.id
        private_key = Ed25519PrivateKey.generate()
        private_seed = private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        public_key = private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        proc_stat = os.stat("/proc")
        key_id = "callback-crash-recovery-supervisor"
        receipt_payload = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "job_id": job_id,
            "workflow_id": workflow_id,
            "stage_id": stage_id,
            "lease_identity_sha256": lease_hash,
            "worker_id": lease_owner,
            "scope_id": "attempt-" + attempt_id,
            "scope_device": max(1, int(proc_stat.st_dev)),
            "scope_inode": max(1, int(proc_stat.st_ino)),
            "boot_id": str(uuid.uuid4()),
            "monotonic_ns": max(1, time.monotonic_ns()),
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "outcome": "SUPERVISOR_RESTART",
            "process_exit_codes": [-int(signal.SIGKILL)],
        }
        receipt = sign_termination_receipt(receipt_payload, key_id, private_seed)
        self.repository.record_supervisor_termination_receipt(
            receipt, {key_id: public_key}
        )

        time.sleep(2.5)
        self.redis.delete(self.marker + ":ready")
        second_worker = self._start_worker(
            "callback-replacement",
            webhook_url=callback_url,
            artifact_dir=artifact_directory.name,
        )
        outcome = first_delivery.get(timeout=30)
        self.assertEqual(
            outcome["status"],
            "completed",
            "callback redelivery did not complete; executor outcome={!r}".format(
                outcome
            ),
        )

        deadline = time.monotonic() + 15
        finished = None
        while time.monotonic() < deadline:
            finished = self.repository.get_job_snapshot(job_id)
            if finished and finished["status"] == "FINISHED":
                break
            time.sleep(0.05)
        self.assertIsNotNone(finished)
        self.assertEqual(finished["status"], "FINISHED")
        attempts = finished["stages"][0]["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0]["status"], "RETRYABLE")
        self.assertEqual(attempts[1]["status"], "SUCCEEDED")

        with receiver_lock:
            self.assertEqual(len(receiver_state["requests"]), 2)
            self.assertEqual(len(receiver_state["keys"]), 1)
            self.assertEqual(receiver_state["logical_deliveries"], 1)
            self.assertEqual(receiver_state["duplicate_attempts"], 1)
            self.assertEqual(
                receiver_state["requests"][1]["key"], first_delivery_key
            )
        self.assertEqual(
            int(self.redis.get(self.marker + ":callback_requests")), 2
        )

        receipt_artifacts = [
            item for item in finished["stages"][0]["artifacts"]
            if item["type"] == "webhook_receipt"
            and item["logical_name"] == "webhook.delivery_receipt"
        ]
        self.assertEqual(len(receipt_artifacts), 1)
        from video_streaming.workflows.artifact_store import parse_artifact_uri

        artifact_uri = receipt_artifacts[0]["uri"]
        bucket, object_key = parse_artifact_uri(artifact_uri)
        self.assertEqual(bucket, "artifacts")
        artifact_path = os.path.join(
            artifact_directory.name,
            *object_key.split("/"),
        )
        with open(artifact_path, "r", encoding="utf-8") as stream:
            receipt_document = json.load(stream)
        self.assertEqual(receipt_document["status"], "delivered")
        self.assertEqual(receipt_document["delivery_id"], first_delivery_key)
        self.assertTrue(second_worker.is_alive())
        second_worker.terminate()
        second_worker.join(timeout=10)

