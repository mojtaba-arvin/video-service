"""Real Redis-broker/Celery-worker acceptance tests for durable node dispatch.

These tests run only in the integration CI job, which provisions Redis and
PostgreSQL. They exercise duplicate delivery and retry after an external
side-effect acceptance using the real broker/worker path.
"""

# CI path contract: this suite must run in both Python runtime lanes.
import importlib.util
import json
import logging
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
import os
import threading
import traceback
import time
import unittest
from datetime import timedelta
import uuid
from unittest.mock import patch

from secret_canary_assertions import assert_canary_absent
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding, PrivateFormat, NoEncryption, PublicFormat,
)


if importlib.util.find_spec("celery") and importlib.util.find_spec("redis"):
    from celery.contrib.testing.worker import start_worker
    from video_streaming import settings
    from video_streaming.celery import celery_app
    from video_streaming.workflows import tasks
    from video_streaming.workflows.domain import ProviderAdmissionCapacityExceeded
    from video_streaming.workflows.execution_plan import PLAN_OPERATIONS
    from video_streaming.workflows.repository import (
        AttemptRecord,
        StageRecord,
        WorkflowRecord,
        JobRecord,
        OutboxRecord,
        WorkflowEventRecord,
        WorkflowRepository,
        utcnow,
    )
    from video_streaming.workflows.relay import WorkflowOutboxRelay
    from video_streaming.execution.termination_receipts import sign_termination_receipt
    from video_streaming.workflows.tracing import traced_task

    WORKER_LOG_SECRET_CANARY = "CALLBACK_SECRET_CANARY_worker_exception"

    @celery_app.task(name="video_streaming.tests.secret_canary_failure")
    @traced_task("workflow.execute_node")
    def _secret_canary_failure():
        raise RuntimeError(WORKER_LOG_SECRET_CANARY)
else:
    start_worker = None
    settings = None
    celery_app = None
    tasks = None
    PLAN_OPERATIONS = None
    WorkflowRepository = None
    _secret_canary_failure = None
    WORKER_LOG_SECRET_CANARY = None


def _relay_publish_then_exit(database_url, broker_url, outbox_id, queue, publish_ids_key):
    """Publish to real Redis, record the accepted task ID, then SIGKILL-equivalent exit."""
    import redis

    repository = WorkflowRepository(database_url)
    celery_app.conf.update(
        broker_url=broker_url,
        result_backend=os.environ["WORKFLOW_TEST_RESULT_BACKEND"],
        task_publish_retry=False,
    )
    redis_client = redis.Redis.from_url(broker_url)

    class PublishThenExit:
        def send_task(self, task_name, **kwargs):
            celery_app.send_task(task_name, **kwargs)
            redis_client.rpush(publish_ids_key, kwargs["task_id"])
            os._exit(73)

    relay = WorkflowOutboxRelay(
        repository=repository,
        publisher=PublishThenExit(),
        owner="relay-crash-after-broker-acceptance",
        queue=queue,
        lease_ttl_seconds=1,
        batch_size=1,
    )
    relay.run_once()
    os._exit(74)

def _api_process_create_job_then_pause(
        database_url, broker_url, job_id, marker_key, pause_before_commit):
    """Create one durable Job, then block at the requested API commit boundary."""
    import redis
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from video_streaming.workflows.repository import WorkflowRepository

    client = redis.Redis.from_url(broker_url)
    repository = WorkflowRepository(
        database_url, create_schema=True, pool_size=2, max_overflow=2
    )

    if pause_before_commit:
        def pause_before_commit_handler(session):
            bind = session.get_bind()
            if getattr(bind, "engine", bind) is repository.engine:
                client.set(marker_key, "1", ex=60)
                while not client.exists(marker_key + ":release"):
                    time.sleep(0.05)

        event.listen(Session, "before_commit", pause_before_commit_handler)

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
    repository.create_job(
        job_id=job_id,
        idempotency_key="api-crash-" + job_id,
        request_hash="f" * 64,
        execution_plan=plan,
        execution_backend="durable_vod_v1",
        enqueue_dispatch=True,
    )

    if not pause_before_commit:
        client.set(marker_key, "1", ex=60)
        while not client.exists(marker_key + ":release"):
            time.sleep(0.05)

    # The parent test kills this API process at the selected boundary.
    os._exit(73)

@unittest.skipUnless(
    importlib.util.find_spec("celery") and importlib.util.find_spec("redis"),
    "Celery and Redis are installed only in the integration environment",
)
class DurableWorkflowRedisCeleryTests(unittest.TestCase):
    def setUp(self):
        database_url = os.environ.get("WORKFLOW_DATABASE_URL")
        broker_url = os.environ.get("WORKFLOW_TEST_BROKER_URL")
        result_backend = os.environ.get("WORKFLOW_TEST_RESULT_BACKEND")
        if not database_url or not broker_url or not result_backend:
            self.skipTest("PostgreSQL and Redis integration URLs are required")

        self.repository = WorkflowRepository(
            database_url, create_schema=True, pool_size=2, max_overflow=2
        )
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
        import redis
        self.redis = redis.Redis.from_url(broker_url)
        self.broker_url = broker_url
        self.queue = "durable-vod-test-{}".format(uuid.uuid4().hex)
        celery_app.conf.update(
            broker_url=broker_url,
            result_backend=result_backend,
            task_default_queue=self.queue,
            task_always_eager=False,
            task_ignore_result=False,
            task_store_eager_result=True,
            worker_prefetch_multiplier=1,
            task_acks_late=True,
        )
        self.worker = start_worker(
            celery_app,
            pool="threads",
            concurrency=2,
            queues=[self.queue],
            perform_ping_check=False,
        )
        self.worker.__enter__()
        self._patches = [
            patch.object(settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", True),
            patch.object(tasks, "get_workflow_repository",
                         return_value=self.repository),
            patch.object(tasks, "_build_artifact_store", return_value=object()),
        ]
        for item in self._patches:
            item.start()
        self.factory_patch = patch.object(
            tasks,
            "_load_handler_factory",
            return_value=lambda **_kwargs: self.handlers,
        )
        self.factory_patch.start()

    def tearDown(self):
        if hasattr(self, "factory_patch"):
            self.factory_patch.stop()
        for item in getattr(self, "_patches", []):
            item.stop()
        if hasattr(self, "worker"):
            self.worker.__exit__(None, None, None)
        if hasattr(self, "redis"):
            self.redis.close()
        if hasattr(self, "repository"):
            self.repository.close()

    def _create_job(
            self, retry_delay=0.2, parameters=None, job_id=None,
            metadata=None, global_active_job_limit=None):
        job_id = job_id or str(uuid.uuid4())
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
                "parameters": dict(parameters or {}),
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": retry_delay,
                    "max_delay_seconds": 1,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="redis-celery-" + job_id,
            request_hash="c" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            metadata=metadata,
            global_active_job_limit=global_active_job_limit,
        )
        return job_id, self.repository.get_execution_plan(job_id)

    def _wait_for_finished(self, job_id, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            snapshot = self.repository.get_job_snapshot(job_id)
            if snapshot and snapshot["status"] == "FINISHED":
                return snapshot
            time.sleep(0.05)
        self.fail("durable Job did not finish before timeout")

    def _record_test_termination_receipt(self, attempt_id):
        """Authenticate worker death before exercising lease recovery/redelivery."""
        with self.repository._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            stage = session.get(StageRecord, attempt.stage_id)
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            lease_hash = attempt.lease_token_hash
            worker_id = attempt.lease_owner
        private_key = Ed25519PrivateKey.generate()
        private_seed = private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        public_key = private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        payload = {
            "schema_version": 1,
            "attempt_id": attempt_id,
            "job_id": workflow.job_id,
            "workflow_id": workflow.id,
            "stage_id": stage.id,
            "lease_identity_sha256": lease_hash,
            "worker_id": worker_id,
            "scope_id": "attempt-" + attempt_id,
            "scope_device": 1,
            "scope_inode": 2,
            "boot_id": str(uuid.uuid4()),
            "monotonic_ns": 123456789,
            "observed_at": utcnow().isoformat(),
            "outcome": "CGROUP_KILL",
            "process_exit_codes": [-9],
        }
        envelope = sign_termination_receipt(
            payload, "redis-test-supervisor-key", private_seed
        )
        self.repository.record_supervisor_termination_receipt(
            envelope, {"redis-test-supervisor-key": public_key}
        )

    def _create_dispatch_job(self):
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
            idempotency_key="redis-dispatch-" + job_id,
            request_hash="e" * 64,
            execution_plan=plan,
            execution_backend="durable_vod_v1",
            enqueue_dispatch=True,
        )
        with self.repository._session() as session:
            outbox_id = session.query(OutboxRecord.id).filter_by(
                job_id=job_id
            ).scalar()
        return job_id, self.repository.get_execution_plan(job_id), outbox_id

    def _kill_api_process_at_marker(self, process, marker_key):
        process.start()
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if self.redis.exists(marker_key):
                    break
                if not process.is_alive():
                    break
                time.sleep(0.05)
            self.assertTrue(
                self.redis.exists(marker_key),
                "API process did not reach crash boundary; exitcode={!r}".format(
                    process.exitcode
                ),
            )
        finally:
            if process.is_alive():
                process.kill()
                process.join(timeout=10)
        self.assertFalse(process.is_alive())
        self.assertEqual(process.exitcode, -9)

    def test_api_process_crash_before_commit_leaves_no_accepted_job(self):
        job_id = str(uuid.uuid4())
        marker_key = "api-before-commit-" + uuid.uuid4().hex
        process = multiprocessing.get_context("fork").Process(
            target=_api_process_create_job_then_pause,
            args=(
                os.environ["WORKFLOW_DATABASE_URL"],
                self.broker_url,
                job_id,
                marker_key,
                True,
            ),
        )
        self._kill_api_process_at_marker(process, marker_key)

        deadline = time.monotonic() + 5
        snapshot = self.repository.get_job_snapshot(job_id)
        while snapshot is not None and time.monotonic() < deadline:
            time.sleep(0.05)
            snapshot = self.repository.get_job_snapshot(job_id)
        self.assertIsNone(snapshot)
        with self.repository._session() as session:
            self.assertEqual(
                session.query(OutboxRecord).filter_by(job_id=job_id).count(), 0
            )
        self.redis.delete(marker_key, marker_key + ":release")

    def test_api_process_crash_after_commit_before_publish_is_recovered_by_relay(self):
        job_id = str(uuid.uuid4())
        marker_key = "api-after-commit-" + uuid.uuid4().hex
        process = multiprocessing.get_context("fork").Process(
            target=_api_process_create_job_then_pause,
            args=(
                os.environ["WORKFLOW_DATABASE_URL"],
                self.broker_url,
                job_id,
                marker_key,
                False,
            ),
        )
        self._kill_api_process_at_marker(process, marker_key)

        snapshot = self.repository.get_job_snapshot(job_id)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["status"], "QUEUED")
        with self.repository._session() as session:
            outbox_id = session.query(OutboxRecord.id).filter_by(
                job_id=job_id
            ).scalar()
        self.assertIsNotNone(outbox_id)
        self.assertEqual(
            self.repository.get_outbox_snapshot(outbox_id)["state"], "PENDING"
        )

        self.handlers = {
            operation: (
                lambda _node, _context: {
                    "validation_report": {"valid": True, "errors": []}
                }
            )
            for operation in PLAN_OPERATIONS
        }
        relay = WorkflowOutboxRelay(
            repository=self.repository,
            publisher=celery_app,
            owner="api-crash-outbox-recovery",
            queue=self.queue,
            lease_ttl_seconds=30,
            batch_size=1,
        )
        result = relay.run_once()
        self.assertEqual(result["published"], 1)
        task_id = "workflow-plan-" + outbox_id
        celery_app.AsyncResult(task_id).get(timeout=30)
        finished = self._wait_for_finished(job_id, timeout=30)
        self.assertEqual(finished["status"], "FINISHED")
        self.assertEqual(len(finished["stages"][0]["attempts"]), 1)
        self.assertEqual(len(finished["stages"][0]["artifacts"]), 1)
        self.assertEqual(
            self.repository.get_outbox_snapshot(outbox_id)["state"], "PUBLISHED"
        )
        self.redis.delete(marker_key, marker_key + ":release")

    def test_relay_process_crash_after_real_broker_acceptance_republishes_same_task_id(self):
        job_id, _snapshot, outbox_id = self._create_dispatch_job()
        self.handlers = {
            operation: (
                lambda _node, _context: {
                    "validation_report": {"valid": True, "errors": []}
                }
            )
            for operation in PLAN_OPERATIONS
        }
        publish_ids_key = "relay-crash-publish-ids-" + uuid.uuid4().hex
        # The acceptance runner may execute unittest from stdin; spawn cannot
        # re-import that <stdin> main module in its child process. This
        # Linux-only Redis/Celery integration suite uses fork for the relay
        # crash simulation so the child reaches its deliberate exit point.
        context = multiprocessing.get_context("fork")
        process = context.Process(
            target=_relay_publish_then_exit,
            args=(
                os.environ["WORKFLOW_DATABASE_URL"],
                self.broker_url,
                outbox_id,
                self.queue,
                publish_ids_key,
            ),
        )
        process.start()
        process.join(timeout=15)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
        self.assertFalse(process.is_alive())
        self.assertEqual(process.exitcode, 73)
        self.assertEqual(self.redis.lrange(publish_ids_key, 0, -1), [
            ("workflow-plan-" + outbox_id).encode("utf-8")
        ])
        self.assertEqual(
            self.repository.get_outbox_snapshot(outbox_id)["state"],
            "PROCESSING",
        )

        # The dead relay's one-second lease expires; the recovery relay must
        # republish the same task ID, not invent a replacement identity.
        time.sleep(1.2)

        class CountingPublisher:
            def send_task(inner_self, task_name, **kwargs):
                result = celery_app.send_task(task_name, **kwargs)
                self.redis.rpush(publish_ids_key, kwargs["task_id"])
                return result

        recovery = WorkflowOutboxRelay(
            repository=self.repository,
            publisher=CountingPublisher(),
            owner="relay-crash-recovery",
            queue=self.queue,
            lease_ttl_seconds=30,
            batch_size=1,
        )
        result = recovery.run_once()
        self.assertEqual(result["published"], 1)
        task_id = "workflow-plan-" + outbox_id
        self.assertEqual(
            self.redis.lrange(publish_ids_key, 0, -1),
            [task_id.encode("utf-8"), task_id.encode("utf-8")],
        )
        self.assertEqual(
            self.repository.get_outbox_snapshot(outbox_id)["state"],
            "PUBLISHED",
        )

        final = self._wait_for_finished(job_id, timeout=30)
        self.assertEqual(len(final["stages"][0]["attempts"]), 1)
        self.assertEqual(len(final["stages"][0]["artifacts"]), 1)
        self.redis.delete(publish_ids_key)

    def test_broker_connection_outage_retries_then_recovers_to_real_redis(self):
        """A refused broker connection is retried and later published to Redis."""
        _job_id, _snapshot, outbox_id = self._create_dispatch_job()
        relay_queue = "broker-recovery-" + uuid.uuid4().hex
        import socket

        class RefusedBrokerPublisher:
            attempted = False

            def send_task(self, _task_name, **_kwargs):
                self.attempted = True
                # Port 1 has no listener in the isolated acceptance container.
                # This is a real refused TCP connection, with no client retry loop.
                connection = socket.create_connection(
                    ("127.0.0.1", 1),
                    timeout=1,
                )
                connection.close()

        unavailable = RefusedBrokerPublisher()
        relay = WorkflowOutboxRelay(
            repository=self.repository,
            publisher=unavailable,
            owner="redis-outage-test",
            queue=relay_queue,
            batch_size=1,
            retry_base_seconds=1,
            max_attempts=3,
        )
        first = relay.run_once()
        self.assertTrue(unavailable.attempted)
        self.assertEqual(first["claimed"], 1, msg="relay result={!r}".format(first))
        self.assertEqual(
            first["retried"],
            1,
            msg="relay result={!r}; outbox={!r}".format(
                first, self.repository.get_outbox_snapshot(outbox_id)
            ),
        )
        self.assertEqual(
            self.repository.get_outbox_snapshot(outbox_id)["state"],
            "PENDING",
        )

        with self.repository._session.begin() as session:
            row = session.get(OutboxRecord, outbox_id)
            row.available_at = utcnow() - timedelta(seconds=1)

        relay.publisher = celery_app
        second = relay.run_once()
        self.assertEqual(second["published"], 1)
        self.assertEqual(
            self.repository.get_outbox_snapshot(outbox_id)["state"],
            "PUBLISHED",
        )
        self.assertEqual(self.redis.llen(relay_queue), 1)
        self.redis.delete(relay_queue)

    def test_cancelled_job_is_suppressed_before_real_broker_publish(self):
        job_id, _snapshot, outbox_id = self._create_dispatch_job()
        relay_queue = "cancel-before-publish-" + uuid.uuid4().hex
        with self.repository._session.begin() as session:
            session.get(JobRecord, job_id).state = "CANCELLED"

        relay = WorkflowOutboxRelay(
            repository=self.repository,
            publisher=celery_app,
            owner="redis-cancel-before-test",
            queue=relay_queue,
        )
        result = relay.run_once()
        self.assertEqual(result["cancelled"], 1)
        self.assertEqual(result["published"], 0)
        self.assertEqual(
            self.repository.get_outbox_snapshot(outbox_id)["state"],
            "CANCELLED",
        )
        self.assertEqual(self.redis.llen(relay_queue), 0)

    def test_cancellation_racing_after_relay_check_is_suppressed_by_consumer(self):
        job_id, snapshot, outbox_id = self._create_dispatch_job()
        self.handlers = {
            operation: (
                lambda _node, _context: {
                    "validation_report": {"valid": True, "errors": []}
                }
            )
            for operation in PLAN_OPERATIONS
        }
        original_check = self.repository.cancel_outbox_if_job_cancelled

        def cancel_after_relay_check(row_id, lease_token, **kwargs):
            outcome = original_check(row_id, lease_token, **kwargs)
            if outcome == "NOT_CANCELLED":
                with self.repository._session.begin() as session:
                    session.get(JobRecord, job_id).state = "CANCELLED"
            return outcome

        relay = WorkflowOutboxRelay(
            repository=self.repository,
            publisher=celery_app,
            owner="redis-cancel-race-test",
            queue=self.queue,
        )
        with patch.object(
            self.repository,
            "cancel_outbox_if_job_cancelled",
            side_effect=cancel_after_relay_check,
        ):
            result = relay.run_once()

        self.assertEqual(result["published"], 1)
        task_result = celery_app.AsyncResult(
            "workflow-plan-{}".format(outbox_id)
        ).get(timeout=15)
        self.assertEqual(task_result, {"status": "dispatched", "nodes": 0})
        final = self.repository.get_job_snapshot(job_id)
        self.assertEqual(final["status"], "CANCELLED")
        self.assertEqual(final["stages"][0]["attempts"], [])
        self.assertEqual(final["stages"][0]["artifacts"], [])

    def test_poison_dispatch_isolated_and_manual_replay_is_audited(self):
        poison_job, _poison_plan, poison_id = self._create_dispatch_job()
        healthy_job, _healthy_plan, healthy_id = self._create_dispatch_job()
        relay_queue = "poison-isolation-" + uuid.uuid4().hex
        with self.repository._session.begin() as session:
            session.get(OutboxRecord, poison_id).event_type = "UNSUPPORTED_EVENT"

        relay = WorkflowOutboxRelay(
            repository=self.repository,
            publisher=celery_app,
            owner="redis-poison-test",
            queue=relay_queue,
            batch_size=1,
            max_attempts=1,
        )
        poison_result = relay.run_once()
        self.assertEqual(poison_result["dead"], 1)
        self.assertEqual(
            self.repository.get_outbox_snapshot(poison_id)["state"],
            "DEAD",
        )
        healthy_result = relay.run_once()
        self.assertEqual(healthy_result["published"], 1)
        self.assertEqual(
            self.repository.get_outbox_snapshot(healthy_id)["state"],
            "PUBLISHED",
        )
        self.assertEqual(self.redis.llen(relay_queue), 1)

        replay_job, _replay_plan, replay_id = self._create_dispatch_job()
        claim = self.repository.claim_outbox_batch(
            owner="operator-replay-test",
            lease_ttl_seconds=30,
            limit=1,
            max_attempts=1,
        )
        self.assertEqual(len(claim), 1)
        self.assertEqual(claim[0]["id"], replay_id)
        self.assertFalse(self.repository.retry_outbox(
            replay_id,
            claim[0]["lease_token"],
            error_code="SyntheticPoison",
            delay_seconds=1,
            max_attempts=1,
        ))
        self.assertEqual(
            self.repository.get_outbox_snapshot(replay_id)["state"],
            "DEAD",
        )
        self.assertTrue(self.repository.replay_dead_outbox(
            replay_id,
            operator_id="ci-operator@example.invalid",
            reason="Issue #239 synthetic audited replay acceptance",
        ))
        with self.repository._session() as session:
            event = session.query(WorkflowEventRecord).filter_by(
                event_type="OUTBOX_MANUAL_REPLAY_REQUESTED",
                job_id=replay_job,
            ).one()
        self.assertEqual(
            event.payload_json["operator_id"],
            "ci-operator@example.invalid",
        )
        self.assertIn("Issue #239", event.payload_json["reason"])

        replay_result = relay.run_once()
        self.assertEqual(replay_result["published"], 1)
        self.assertEqual(
            self.repository.get_outbox_snapshot(replay_id)["state"],
            "PUBLISHED",
        )
        self.assertEqual(self.redis.llen(relay_queue), 2)
        self.redis.delete(relay_queue)

    def test_outbox_republishes_when_broker_accepts_but_db_ack_fails(self):
        """A real Redis publish followed by a lost DB ack must replay safely."""
        # The integration suite reuses one ephemeral PostgreSQL database.
        # The relay claims all due rows, not only rows for this test Job, so
        # remove prior test deliveries to make the injected first-ack failure
        # apply to the one row whose state this test asserts.
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)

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
                "parameters": {
                    "webhook_secret_ref": "opaque-callback-ref-" + job_id,
                    "webhook_signing_secret_ref": "opaque-signing-ref-" + job_id,
                },
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 10,
                },
                "resource_profile": "control",
            }],
        }
        self.repository.create_job(
            job_id=job_id,
            idempotency_key="outbox-redis-" + job_id,
            request_hash="d" * 64,
            execution_plan=plan,
            enqueue_dispatch=True,
        )
        with self.repository._session() as session:
            outbox_id = session.query(OutboxRecord.id).filter_by(
                job_id=job_id
            ).scalar()

        relay_queue = "outbox-ack-loss-" + uuid.uuid4().hex
        accepted = []
        send_task = celery_app.send_task

        def publish(name, **kwargs):
            # This invokes the configured Celery producer and publishes to
            # the real Redis broker. No worker consumes this isolated queue.
            accepted.append((name, dict(kwargs)))
            return send_task(name, **kwargs)

        mark_published = self.repository.mark_outbox_published
        ack_attempts = []

        def fail_first_database_ack(row_id, lease_token, **kwargs):
            ack_attempts.append(row_id)
            if len(ack_attempts) == 1:
                raise ConnectionError("simulated PostgreSQL ack interruption")
            return mark_published(row_id, lease_token, **kwargs)

        relay = WorkflowOutboxRelay(
            repository=self.repository,
            publisher=type(
                "RedisPublisher", (), {"send_task": staticmethod(publish)}
            )(),
            owner="redis-outbox-test",
            queue=relay_queue,
            retry_base_seconds=1,
        )
        with patch.object(
                self.repository,
                "mark_outbox_published",
                side_effect=fail_first_database_ack):
            first = relay.run_once()
            self.assertEqual(first["claimed"], 1)
            self.assertEqual(first["retried"], 1)
            self.assertEqual(
                self.repository.get_outbox_snapshot(outbox_id)["state"],
                "PENDING",
            )

            with self.repository._session.begin() as session:
                row = session.get(OutboxRecord, outbox_id)
                row.available_at = utcnow() - timedelta(seconds=1)

            second = relay.run_once()

        self.assertEqual(second["published"], 1)
        self.assertEqual(len(accepted), 2)
        self.assertEqual(accepted[0][0], accepted[1][0])
        self.assertEqual(
            accepted[0][1]["task_id"],
            accepted[1][1]["task_id"],
        )
        self.assertEqual(
            accepted[0][1]["args"],
            accepted[1][1]["args"],
        )
        self.assertEqual(accepted[0][1]["queue"], relay_queue)
        self.assertEqual(
            self.repository.get_outbox_snapshot(outbox_id)["state"],
            "PUBLISHED",
        )

        # Inspect the actual Kombu/Redis message, not only the publisher call.
        # Neither the immutable plan nor opaque secret references belong in the
        # broker payload; the worker reloads the plan from PostgreSQL.
        import redis

        broker = redis.Redis.from_url(
            os.environ["WORKFLOW_TEST_BROKER_URL"]
        )
        messages = broker.lrange(relay_queue, 0, -1)
        self.assertTrue(messages, "the real Redis queue must contain the publish")
        wire_payload = b"\\n".join(messages)
        for marker in (
            "opaque-callback-ref-" + job_id,
            "opaque-signing-ref-" + job_id,
            "callback-plaintext-canary-" + job_id,
            "signing-plaintext-canary-" + job_id,
        ):
            assert_canary_absent(self, marker, wire_payload, "Redis broker message")

    def test_celery_result_backend_does_not_store_plan_secret_material(self):
        job_id = str(uuid.uuid4())
        callback_ref = "opaque-callback-ref-" + job_id
        signing_ref = "opaque-signing-ref-" + job_id
        callback_canary = "callback-plaintext-canary-" + job_id
        signing_canary = "signing-plaintext-canary-" + job_id
        def handler(_node, _context):
            # Synthetic plaintext exists only in worker memory. It must not
            # be copied into Celery's durable result metadata.
            self.assertTrue(callback_canary)
            self.assertTrue(signing_canary)
            return {"validation_report": {"valid": True, "errors": []}}

        self.handlers = {
            operation: handler for operation in PLAN_OPERATIONS
        }
        created_job_id, snapshot = self._create_job(
            job_id=job_id,
            parameters={
                "webhook_secret_ref": callback_ref,
                "webhook_signing_secret_ref": signing_ref,
            }
        )
        dispatch = tasks.dispatch_plan.apply_async(
            args=(
                created_job_id,
                snapshot["workflow_id"],
                snapshot["workflow_version"],
                snapshot["fingerprint"],
            ),
            queue=self.queue,
        )
        dispatch.get(timeout=10)
        self._wait_for_finished(created_job_id)

        # Read through Celery's configured Redis result backend so this
        # assertion covers its real serialization/deserialization path.
        metadata = celery_app.backend.get_task_meta(dispatch.id)
        encoded_metadata = repr(metadata)
        for marker in (
            callback_ref,
            signing_ref,
            callback_canary,
            signing_canary,
        ):
            assert_canary_absent(
                self, marker, encoded_metadata, "Celery result backend"
            )

    def test_worker_logs_and_result_backend_redact_task_exception(self):
        logger = logging.getLogger("celery.app.trace")
        records = []
        log_seen = threading.Event()

        class WorkerLogCapture(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.ERROR:
                    records.append(record)
                    log_seen.set()

        handler = WorkerLogCapture()
        previous_level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.ERROR)
        try:
            result = _secret_canary_failure.apply_async(queue=self.queue)
            with self.assertRaises(RuntimeError) as raised:
                result.get(timeout=10, propagate=True)
            # The worker stores the result before its logging handler is
            # guaranteed to finish. Wait for the same-process worker thread's
            # error record instead of closing assertLogs at result.get().
            self.assertTrue(
                log_seen.wait(timeout=5),
                "Celery worker did not emit the expected error record",
            )
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous_level)

        self.assertEqual(raised.exception.args, ("RuntimeError",))
        rendered_logs = "\\n".join(
            record.getMessage()
            + (
                "".join(traceback.format_exception(*record.exc_info))
                if record.exc_info else ""
            )
            for record in records
        )
        assert_canary_absent(
            self, WORKER_LOG_SECRET_CANARY, rendered_logs, "Celery worker logs"
        )
        metadata = celery_app.backend.get_task_meta(result.id)
        backend_exception = metadata.get("result")
        if isinstance(backend_exception, BaseException):
            # Celery decodes exception results into exception objects. Assert
            # their redacted payload before converting to JSON for the canary
            # scan; json.dumps cannot serialize exception instances directly.
            self.assertEqual(backend_exception.args, ("RuntimeError",))
            metadata = dict(
                metadata,
                result={
                    "exception_type": type(backend_exception).__name__,
                    "exception_args": list(backend_exception.args),
                },
            )
        assert_canary_absent(
            self,
            WORKER_LOG_SECRET_CANARY,
            json.dumps(metadata, sort_keys=True),
            "Celery result backend",
        )

    def test_trace_context_propagates_through_real_redis_celery_tasks(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )
        from video_streaming.workflows import tracing

        tracing.reset_tracing_for_tests()
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        tracing._PROVIDER = provider
        try:
            with patch.dict(os.environ, {"WORKFLOW_TRACING_ENABLED": "true"}):
                self.handlers = {
                    operation: (
                        lambda _node, _context: {
                            "validation_report": {"valid": True, "errors": []}
                        }
                    )
                    for operation in PLAN_OPERATIONS
                }
                job_id, _snapshot, outbox_id = self._create_dispatch_job()
                relay = WorkflowOutboxRelay(
                    repository=self.repository,
                    publisher=celery_app,
                    owner="trace-propagation-integration",
                    queue=self.queue,
                )
                # Only allowlisted span names are exported. Use the
                # generic workflow.operation name for this test root.
                with tracing.workflow_span("workflow.operation"):
                    result = relay.run_once()
                self.assertEqual(result["published"], 1)
                self._wait_for_finished(job_id, timeout=30)

            # The Job may be marked FINISHED just before the Celery task
            # wrapper exits and exports its execute-node span. Poll the in-memory
            # exporter for the complete ancestry chain with a bounded deadline;
            # do not replace this with a fixed sleep or weaken parent matching.
            deadline = time.monotonic() + 5
            root = None
            publish_matches = []
            dispatch_matches = []
            execution_matches = []
            stage_matches = []

            while time.monotonic() < deadline:
                finished_spans = exporter.get_finished_spans()
                root = next(
                    (
                        span for span in finished_spans
                        if span.name == "workflow.operation" and span.parent is None
                    ),
                    None,
                )

                def child_spans(name, parent):
                    if parent is None:
                        return []
                    return [
                        span for span in finished_spans
                        if span.name == name
                        and span.parent is not None
                        and span.parent.span_id == parent.context.span_id
                        and root is not None
                        and span.context.trace_id == root.context.trace_id
                    ]

                publish_matches = child_spans("workflow.outbox.publish", root)
                publish = publish_matches[0] if publish_matches else None
                dispatch_matches = child_spans("workflow.dispatch_plan", publish)
                # A plan may be re-dispatched after node completion. Select the
                # dispatch span that actually owns the execute-node span rather
                # than assuming the first span with this name is the initial one.
                execution_matches = [
                    (dispatch, execute)
                    for dispatch in dispatch_matches
                    for execute in child_spans("workflow.execute_node", dispatch)
                ]
                stage_matches = [
                    (execute, stage)
                    for _dispatch, execute in execution_matches
                    for stage in child_spans("workflow.stage.execute", execute)
                ]
                if execution_matches and stage_matches:
                    break
                time.sleep(0.05)

            self.assertIsNotNone(root, "missing workflow root span")
            self.assertTrue(publish_matches, "missing outbox publish child of root")
            self.assertTrue(dispatch_matches, "missing plan dispatch child of publish")
            self.assertTrue(
                execution_matches,
                "missing execute-node child of every dispatch span",
            )
            self.assertTrue(
                stage_matches,
                "missing stage-execute child of every execute-node span",
            )
            execute, stage = stage_matches[0]
            dispatch = next(
                dispatch for dispatch, candidate in execution_matches
                if candidate.context.span_id == execute.context.span_id
            )
            self.assertEqual(
                execute.parent.span_id, dispatch.context.span_id
            )
            self.assertEqual(
                stage.parent.span_id, execute.context.span_id
            )
            self.assertEqual(stage.attributes["job.id"], job_id)
            self.assertIn("attempt.id", stage.attributes)
        finally:
            tracing.reset_tracing_for_tests()

    def test_outbox_retry_cancellation_and_celery_survive_exporter_modes(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )
        from opentelemetry.sdk.trace.export import SpanExporter
        from video_streaming.workflows import tracing

        class FailingExporter(SpanExporter):
            def __init__(self):
                self.called = threading.Event()

            def export(self, spans):
                self.called.set()
                raise RuntimeError("synthetic exporter outage")

        def percentile(values, fraction):
            ordered = sorted(values)
            index = max(0, int((fraction * len(ordered) + 0.999999)) - 1)
            return ordered[index]

        report = {}
        self.handlers = {
            operation: (
                lambda _node, _context: {
                    "validation_report": {"valid": True, "errors": []}
                }
            )
            for operation in PLAN_OPERATIONS
        }

        for mode in ("disabled", "healthy", "failing"):
            tracing.reset_tracing_for_tests()
            exporter = None
            enabled = mode != "disabled"
            with patch.dict(
                os.environ,
                {"WORKFLOW_TRACING_ENABLED": "true" if enabled else "false"},
            ):
                if mode == "healthy":
                    exporter = InMemorySpanExporter()
                elif mode == "failing":
                    exporter = FailingExporter()
                if exporter is not None:
                    provider = TracerProvider()
                    provider.add_span_processor(
                        tracing._BoundedBatchSpanProcessor(
                            exporter,
                            schedule_delay_millis=20,
                            max_queue_size=64,
                            max_export_batch_size=16,
                        )
                    )
                    tracing._PROVIDER = provider

                elapsed_ms = []
                # Three samples per mode keep the real-broker acceptance bounded
                # while still reporting a reproducible diagnostic p50/p95.
                for index in range(3):
                    job_id, _plan, outbox_id = self._create_dispatch_job()
                    relay = WorkflowOutboxRelay(
                        repository=self.repository,
                        publisher=celery_app,
                        owner="trace-stress-{}-{}".format(mode, index),
                        queue=self.queue,
                        batch_size=1,
                    )
                    started = time.perf_counter()
                    if mode == "failing" and index == 0:
                        class FailOncePublisher:
                            def send_task(self, _task_name, **_kwargs):
                                raise RuntimeError("synthetic broker publish failure")

                        relay.publisher = FailOncePublisher()
                        failed = relay.run_once()
                        self.assertEqual(failed["retried"], 1)
                        with self.repository._session.begin() as session:
                            row = session.get(OutboxRecord, outbox_id)
                            row.available_at = utcnow() - timedelta(seconds=1)
                        relay.publisher = celery_app
                        published = relay.run_once()
                    else:
                        published = relay.run_once()
                    self.assertEqual(published["published"], 1)
                    final = self._wait_for_finished(job_id, timeout=30)
                    elapsed_ms.append((time.perf_counter() - started) * 1000.0)
                    self.assertEqual(final["status"], "FINISHED")
                    self.assertEqual(
                        self.repository.get_outbox_snapshot(outbox_id)["state"],
                        "PUBLISHED",
                    )

                if mode == "failing":
                    cancelled_job, _plan, cancelled_outbox = self._create_dispatch_job()
                    with self.repository._session.begin() as session:
                        session.get(JobRecord, cancelled_job).state = "CANCELLED"
                    relay = WorkflowOutboxRelay(
                        repository=self.repository,
                        publisher=celery_app,
                        owner="trace-stress-cancelled",
                        queue=self.queue,
                        batch_size=1,
                    )
                    cancelled = relay.run_once()
                    self.assertEqual(cancelled["cancelled"], 1)
                    self.assertEqual(cancelled["published"], 0)
                    self.assertEqual(
                        self.repository.get_outbox_snapshot(cancelled_outbox)["state"],
                        "CANCELLED",
                    )

                report[mode] = {
                    "samples_ms": elapsed_ms,
                    "p50_ms": percentile(elapsed_ms, 0.50),
                    "p95_ms": percentile(elapsed_ms, 0.95),
                }
                if mode == "failing":
                    self.assertTrue(exporter.called.wait(2))
                tracing.shutdown_tracing()

        print("WORKFLOW_TRACING_LATENCY_REPORT=" + json.dumps(report, sort_keys=True))

    def test_duplicate_delivery_uses_one_attempt_owner(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def handler(_node, _context):
            calls.append(1)
            entered.set()
            if not release.wait(10):
                raise TimeoutError("test handler release timed out")
            return {"validation_report": {"valid": True, "errors": []}}

        self.handlers = {
            operation: handler for operation in PLAN_OPERATIONS
        }
        job_id, snapshot = self._create_job()
        args = (
            job_id,
            snapshot["workflow_id"],
            snapshot["workflow_version"],
            snapshot["fingerprint"],
        )

        dispatch = tasks.dispatch_plan.apply_async(args=args, queue=self.queue)
        dispatch.get(timeout=10)
        self.assertTrue(entered.wait(10), "first node did not enter its handler")

        duplicate = tasks.execute_node.apply_async(
            args=(job_id, "root") + args[1:],
            queue=self.queue,
        )
        duplicate_result = duplicate.get(timeout=10)
        self.assertEqual(duplicate_result["status"], "already_running")
        self.assertEqual(len(calls), 1)

        release.set()
        snapshot = self._wait_for_finished(job_id)
        self.assertEqual(snapshot["stages"][0]["status"], "FINISHED")
        self.assertEqual(len(snapshot["stages"][0]["attempts"]), 1)
        self.assertEqual(len(calls), 1)

    def test_retry_after_external_acceptance_reuses_idempotency_key(self):
        accepted_effects = set()
        handler_keys = []

        def handler(_node, context):
            handler_keys.append(context.idempotency_key)
            if context.idempotency_key not in accepted_effects:
                accepted_effects.add(context.idempotency_key)
                # Simulate a worker-side failure after the external system
                # accepted the idempotent effect but before DB completion.
                raise RuntimeError("simulated worker interruption")
            return {"validation_report": {"valid": True, "errors": []}}

        self.handlers = {
            operation: handler for operation in PLAN_OPERATIONS
        }
        job_id, snapshot = self._create_job()
        dispatch = tasks.dispatch_plan.apply_async(
            args=(
                job_id,
                snapshot["workflow_id"],
                snapshot["workflow_version"],
                snapshot["fingerprint"],
            ),
            queue=self.queue,
        )
        dispatch.get(timeout=10)
        finished = self._wait_for_finished(job_id)
        attempts = finished["stages"][0]["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(handler_keys), 2)
        self.assertEqual(len(set(handler_keys)), 1)
        self.assertEqual(len(accepted_effects), 1)


    def test_redelivery_recovers_an_expired_attempt_after_worker_loss(self):
        """A redelivered node task must fence an abandoned lease and retry."""
        calls = []

        def handler(_node, _context):
            calls.append(1)
            return {"validation_report": {"valid": True, "errors": []}}

        self.handlers = {
            operation: handler for operation in PLAN_OPERATIONS
        }
        provider_metadata = {"provider_contract_version": "v1"}
        # Other integration tests may leave provider-v1 Jobs in this shared
        # PostgreSQL database. Measure the baseline instead of assuming it
        # starts empty, then reserve exactly one additional global slot.
        active_provider_jobs_before = (
            self.repository.count_active_provider_jobs()
        )
        global_active_job_limit = active_provider_jobs_before + 1
        job_id, snapshot = self._create_job(
            retry_delay=0,
            metadata=provider_metadata,
            global_active_job_limit=global_active_job_limit,
        )
        self.assertEqual(
            self.repository.count_active_provider_jobs(),
            active_provider_jobs_before + 1,
        )
        # Model abrupt worker loss after the database claim committed but
        # before the handler could begin. The original broker delivery is
        # assumed lost; a later delivery must recover the expired lease.
        attempt_id, _number, _token, _expiry = (
            self.repository.claim_node_attempt(
                job_id,
                "root",
                lease_owner="worker-that-was-killed",
                lease_ttl_seconds=30,
            )
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = utcnow() - timedelta(seconds=1)
        self._record_test_termination_receipt(attempt_id)

        # The expired/retrying Attempt still belongs to one active provider
        # Job. Recovery must not release its global slot or double-count it.
        with self.assertRaises(ProviderAdmissionCapacityExceeded):
            self._create_job(
                retry_delay=0,
                metadata=provider_metadata,
                global_active_job_limit=global_active_job_limit,
            )
        self.assertEqual(
            self.repository.count_active_provider_jobs(),
            active_provider_jobs_before + 1,
        )

        result = tasks.execute_node.apply_async(
            args=(
                job_id,
                "root",
                snapshot["workflow_id"],
                snapshot["workflow_version"],
                snapshot["fingerprint"],
            ),
            queue=self.queue,
        ).get(timeout=15)

        self.assertEqual(result["status"], "completed")
        finished = self._wait_for_finished(job_id)
        attempts = finished["stages"][0]["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0]["status"], "RETRYABLE")
        self.assertEqual(attempts[1]["status"], "SUCCEEDED")
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            self.repository.count_active_provider_jobs(),
            active_provider_jobs_before,
        )


    def test_concurrent_redeliveries_recover_expired_attempt_once(self):
        """Concurrent deliveries must serialize recovery and create one retry."""
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def handler(_node, _context):
            calls.append(1)
            entered.set()
            if not release.wait(10):
                raise TimeoutError("test handler release timed out")
            return {"validation_report": {"valid": True, "errors": []}}

        self.handlers = {
            operation: handler for operation in PLAN_OPERATIONS
        }
        job_id, snapshot = self._create_job(retry_delay=0)
        attempt_id, _number, _token, _expiry = (
            self.repository.claim_node_attempt(
                job_id,
                "root",
                lease_owner="worker-that-was-lost",
                lease_ttl_seconds=30,
            )
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = utcnow() - timedelta(seconds=1)
        self._record_test_termination_receipt(attempt_id)

        args = (
            job_id,
            "root",
            snapshot["workflow_id"],
            snapshot["workflow_version"],
            snapshot["fingerprint"],
        )
        deliveries = [
            tasks.execute_node.apply_async(args=args, queue=self.queue)
            for _ in range(2)
        ]

        try:
            self.assertTrue(
                entered.wait(10),
                "no redelivered worker entered the recovered Attempt",
            )
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not any(
                    delivery.ready() for delivery in deliveries):
                time.sleep(0.02)
            ready = [delivery for delivery in deliveries if delivery.ready()]
            self.assertEqual(
                len(ready), 1,
                "the competing delivery should finish while the sole handler is blocked",
            )
            self.assertEqual(ready[0].get(timeout=1)["status"], "already_running")
        finally:
            release.set()

        outcomes = [delivery.get(timeout=15)["status"] for delivery in deliveries]
        self.assertIn("completed", outcomes)
        self.assertIn("already_running", outcomes)
        finished = self._wait_for_finished(job_id)
        attempts = finished["stages"][0]["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0]["status"], "RETRYABLE")
        self.assertEqual(attempts[1]["status"], "SUCCEEDED")
        self.assertEqual(len(calls), 1)


    def test_concurrent_claims_recover_expired_attempt_once(self):
        """Concurrent claimers must not create two successors to one lease."""
        job_id, _snapshot = self._create_job(retry_delay=0)
        attempt_id, _number, _token, _expiry = (
            self.repository.claim_node_attempt(
                job_id,
                "root",
                lease_owner="worker-that-was-lost",
                lease_ttl_seconds=30,
            )
        )
        with self.repository._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            attempt.lease_expires_at = utcnow() - timedelta(seconds=1)
        self._record_test_termination_receipt(attempt_id)

        start = threading.Barrier(2)

        def claim(worker_name):
            start.wait(timeout=5)
            try:
                claimed_id, number, _token, _expiry = (
                    self.repository.claim_node_attempt(
                        job_id,
                        "root",
                        lease_owner=worker_name,
                        lease_ttl_seconds=30,
                    )
                )
                return ("claimed", claimed_id, number)
            except Exception as exc:
                return ("rejected", type(exc).__name__)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, ("recovery-worker-a", "recovery-worker-b")))

        winners = [item for item in results if item[0] == "claimed"]
        losers = [item for item in results if item[0] == "rejected"]
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(len(losers), 1, results)
        self.assertEqual(losers[0][1], "StageAlreadyRunning")

        snapshot = self.repository.get_stage_snapshot(job_id, "root")
        self.assertEqual(len(snapshot["attempts"]), 2)
        self.assertEqual(snapshot["attempts"][0]["status"], "RETRYABLE")
        self.assertEqual(snapshot["attempts"][1]["status"], "RUNNING")


if __name__ == "__main__":
    unittest.main()
