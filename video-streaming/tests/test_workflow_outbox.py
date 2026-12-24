"""Transactional outbox persistence, lease fencing and replay tests."""

import multiprocessing
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4
from unittest.mock import patch

from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError

from video_streaming.workflows.domain import ProviderAdmissionCapacityExceeded
from video_streaming.workflows.repository import (
    JobRecord,
    OutboxRecord,
    WorkflowRecord,
    WorkflowRepository,
    _enqueue_durable_dispatch,
    utcnow,
)


def _claim_outbox_in_process(database_url, owner, barrier, result_queue):
    repository = WorkflowRepository(database_url)
    try:
        barrier.wait(timeout=10)
        claimed = repository.claim_outbox_batch(
            owner=owner,
            lease_ttl_seconds=30,
            limit=1,
        )
        result_queue.put({
            "owner": owner,
            "ids": [item["id"] for item in claimed],
        })
    finally:
        repository.close()


class WorkflowOutboxRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            future=True,
        )
        self.repository = WorkflowRepository(
            None, engine=self.engine, create_schema=True
        )

    def tearDown(self):
        self.repository.close()

    @staticmethod
    def plan(job_id):
        return {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "probe-input",
                "operation": "video.input.analyze",
                "stage_key": "probe-input",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 60,
                },
                "resource_profile": "probe",
            }],
        }

    def create_job(self, job_id=None, key=None, dedupe=None):
        job_id = job_id or str(uuid4())
        return self.repository.create_job(
            job_id=job_id,
            idempotency_key=key or "idem-" + str(uuid4()),
            request_hash="a" * 64,
            execution_plan=self.plan(job_id),
            enqueue_dispatch=True,
            outbox_dedupe_key=dedupe,
        )

    def outbox_id(self, job_id):
        with self.repository._session() as session:
            row = session.execute(
                select(OutboxRecord).where(OutboxRecord.job_id == job_id)
            ).scalar_one()
            return row.id

    def test_job_plan_and_dispatch_intent_are_committed_atomically(self):
        job_id = str(uuid4())
        self.assertEqual(self.create_job(job_id=job_id), (job_id, True))
        snapshot = self.repository.get_outbox_snapshot(self.outbox_id(job_id))
        self.assertEqual(snapshot["state"], "PENDING")
        self.assertEqual(snapshot["job_id"], job_id)
        self.assertEqual(snapshot["event_type"], "WORKFLOW_PLAN_DISPATCH")
        self.assertEqual(snapshot["plan_version"], "1")
        self.assertEqual(len(snapshot["plan_fingerprint"]), 64)
        with self.repository._session() as session:
            row = session.get(OutboxRecord, self.outbox_id(job_id))
            self.assertEqual(
                set(row.payload_json),
                {"schema_version", "job_id", "workflow_version", "plan_fingerprint"},
            )
            self.assertNotIn("task", row.payload_json)

    def test_provider_global_active_job_limit_bounds_admission_and_releases(self):
        first_job = str(uuid4())
        idempotency_key = "provider-global-" + str(uuid4())
        metadata = {"provider_contract_version": "v1"}
        self.assertEqual(
            self.repository.create_job(
                job_id=first_job,
                idempotency_key=idempotency_key,
                request_hash="e" * 64,
                execution_plan=self.plan(first_job),
                enqueue_dispatch=True,
                metadata=metadata,
                global_active_job_limit=1,
            ),
            (first_job, True),
        )
        self.assertEqual(
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key=idempotency_key,
                request_hash="e" * 64,
                execution_plan=self.plan(str(uuid4())),
                enqueue_dispatch=True,
                metadata=metadata,
                global_active_job_limit=1,
            )[1],
            False,
        )
        second_job = str(uuid4())
        with self.assertRaises(ProviderAdmissionCapacityExceeded):
            self.repository.create_job(
                job_id=second_job,
                idempotency_key="provider-global-second-" + str(uuid4()),
                request_hash="f" * 64,
                execution_plan=self.plan(second_job),
                enqueue_dispatch=True,
                metadata=metadata,
                global_active_job_limit=1,
            )
        with self.repository._session.begin() as session:
            first = session.get(JobRecord, first_job)
            first.state = "FINISHED"
        self.assertEqual(
            self.repository.create_job(
                job_id=second_job,
                idempotency_key="provider-global-recovered-" + str(uuid4()),
                request_hash="f" * 64,
                execution_plan=self.plan(second_job),
                enqueue_dispatch=True,
                metadata=metadata,
                global_active_job_limit=1,
            ),
            (second_job, True),
        )

    def test_valid_trace_context_is_persisted_without_other_headers(self):
        job_id = str(uuid4())
        traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        with patch.dict(os.environ, {"WORKFLOW_TRACING_ENABLED": "true"}):
            self.repository.create_job(
                job_id=job_id,
                idempotency_key="trace-" + str(uuid4()),
                request_hash="c" * 64,
                execution_plan=self.plan(job_id),
                enqueue_dispatch=True,
                metadata={
                    "trace_context": {
                        "traceparent": traceparent,
                        "tracestate": "vendor=must-not-persist",
                        "baggage": "secret=must-not-persist",
                    },
                },
            )
        with self.repository._session() as session:
            row = session.execute(
                select(OutboxRecord).where(OutboxRecord.job_id == job_id)
            ).scalar_one()
            self.assertEqual(
                row.payload_json["trace_context"],
                {"traceparent": traceparent},
            )

    def test_invalid_trace_context_is_not_persisted(self):
        job_id = str(uuid4())
        with patch.dict(os.environ, {"WORKFLOW_TRACING_ENABLED": "true"}):
            self.repository.create_job(
                job_id=job_id,
                idempotency_key="trace-invalid-" + str(uuid4()),
                request_hash="d" * 64,
                execution_plan=self.plan(job_id),
                enqueue_dispatch=True,
                metadata={
                    "trace_context": {
                        "traceparent": "not-a-traceparent",
                        "authorization": "Bearer never-persist",
                    },
                },
            )
        with self.repository._session() as session:
            row = session.execute(
                select(OutboxRecord).where(OutboxRecord.job_id == job_id)
            ).scalar_one()
            self.assertNotIn("trace_context", row.payload_json)

    def test_followup_dispatch_preserves_validated_job_trace_context(self):
        job_id = str(uuid4())
        traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
        with patch.dict(os.environ, {"WORKFLOW_TRACING_ENABLED": "true"}):
            self.repository.create_job(
                job_id=job_id,
                idempotency_key="trace-followup-" + str(uuid4()),
                request_hash="a" * 64,
                execution_plan=self.plan(job_id),
                execution_backend="durable_vod_v1",
                enqueue_dispatch=True,
                metadata={
                    "provider_contract_version": "v1",
                    "trace_context": {"traceparent": traceparent},
                },
            )
            with self.repository._session.begin() as session:
                workflow = session.execute(
                    select(WorkflowRecord).where(
                        WorkflowRecord.job_id == job_id
                    )
                ).scalar_one()
                outbox_id = _enqueue_durable_dispatch(
                    session,
                    workflow,
                    job_id,
                    attempt_id=None,
                    stage_id=None,
                    available_at=utcnow(),
                    reason="retry",
                    event_type="WORKFLOW_DISPATCH_RETRY",
                    dedupe_identity="trace-follow-up-test",
                )
        with self.repository._session() as session:
            row = session.get(OutboxRecord, outbox_id)
        self.assertEqual(
            row.payload_json["trace_context"],
            {"traceparent": traceparent},
        )


    def test_outbox_unique_conflict_rolls_back_job_and_workflow(self):
        self.create_job(dedupe="dispatch-dedupe-conflict")
        second_job = str(uuid4())
        with self.assertRaises(IntegrityError):
            self.create_job(
                job_id=second_job,
                dedupe="dispatch-dedupe-conflict",
            )
        with self.repository._session() as session:
            self.assertIsNone(session.get(JobRecord, second_job))
            persisted = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.dedupe_key == "dispatch-dedupe-conflict"
                )
            ).scalars().all()
            self.assertEqual(len(persisted), 1)

    def test_dispatch_requires_a_persisted_execution_plan(self):
        with self.assertRaisesRegex(ValueError, "immutable execution plan"):
            self.repository.create_job(
                job_id=str(uuid4()),
                idempotency_key="without-plan-" + str(uuid4()),
                request_hash="b" * 64,
                enqueue_dispatch=True,
            )

    def test_idempotent_job_replay_does_not_create_a_second_dispatch(self):
        job_id = str(uuid4())
        key = "stable-idempotency-key-" + str(uuid4())
        self.assertEqual(self.create_job(job_id=job_id, key=key), (job_id, True))
        replay_id = str(uuid4())
        self.assertEqual(
            self.repository.create_job(
                job_id=replay_id,
                idempotency_key=key,
                request_hash="a" * 64,
                execution_plan=self.plan(replay_id),
                enqueue_dispatch=True,
            ),
            (job_id, False),
        )
        with self.repository._session() as session:
            rows = session.execute(
                select(OutboxRecord).where(OutboxRecord.job_id == job_id)
            ).scalars().all()
            self.assertEqual(len(rows), 1)
            self.assertIsNone(session.get(JobRecord, replay_id))

    def test_claim_lease_prevents_parallel_claim_and_fences_stale_owner(self):
        job_id = str(uuid4())
        self.create_job(job_id=job_id)
        outbox_id = self.outbox_id(job_id)
        now = utcnow() + timedelta(seconds=1)
        first = self.repository.claim_outbox_batch(
            owner="relay-a", lease_ttl_seconds=10, limit=1, now=now
        )
        self.assertEqual(len(first), 1)
        with self.repository._session() as session:
            leased_row = session.get(OutboxRecord, outbox_id)
            self.assertEqual(len(leased_row.lock_token_hash), 64)
            self.assertNotEqual(
                leased_row.lock_token_hash, first[0]["lease_token"]
            )
        self.assertIn(
            "OUTBOX_CLAIMED",
            [event["type"] for event in self.repository.get_job_snapshot(job_id)["events"]],
        )
        self.assertEqual(
            self.repository.claim_outbox_batch(
                owner="relay-b", lease_ttl_seconds=10, limit=1, now=now
            ),
            [],
        )

        expired_at = now + timedelta(seconds=11)
        second = self.repository.claim_outbox_batch(
            owner="relay-b",
            lease_ttl_seconds=10,
            limit=1,
            now=expired_at,
        )
        self.assertEqual(len(second), 1)
        self.assertFalse(self.repository.mark_outbox_published(
            outbox_id, first[0]["lease_token"], now=expired_at
        ))
        self.assertTrue(self.repository.mark_outbox_published(
            outbox_id, second[0]["lease_token"], now=expired_at
        ))
        self.assertEqual(
            self.repository.get_outbox_snapshot(outbox_id)["state"],
            "PUBLISHED",
        )

    def test_repeated_relay_crashes_dead_letter_after_attempt_limit(self):
        job_id = str(uuid4())
        self.create_job(job_id=job_id)
        outbox_id = self.outbox_id(job_id)
        first_claim_at = utcnow() + timedelta(seconds=1)
        first = self.repository.claim_outbox_batch(
            owner="relay-crash-1",
            lease_ttl_seconds=2,
            limit=1,
            now=first_claim_at,
            max_attempts=1,
        )
        self.assertEqual(len(first), 1)

        # Simulate a process crash: no retry_outbox() call is made. The next
        # relay must dead-letter the expired row rather than claim it forever.
        recovered_at = first_claim_at + timedelta(seconds=3)
        recovered = self.repository.claim_outbox_batch(
            owner="relay-crash-2",
            lease_ttl_seconds=2,
            limit=1,
            now=recovered_at,
            max_attempts=1,
        )
        self.assertEqual(recovered, [])
        snapshot = self.repository.get_outbox_snapshot(outbox_id)
        self.assertEqual(snapshot["state"], "DEAD")
        self.assertEqual(snapshot["attempts"], 1)
        self.assertEqual(snapshot["last_error"], "lease_expired_retry_limit")
        self.assertFalse(self.repository.mark_outbox_published(
            outbox_id, first[0]["lease_token"], now=recovered_at
        ))
        self.assertIn(
            "OUTBOX_DEAD_LETTERED",
            [event["type"] for event in self.repository.get_job_snapshot(job_id)["events"]],
        )

    def test_claim_rejects_invalid_attempt_budget(self):
        with self.assertRaisesRegex(ValueError, "max_attempts"):
            self.repository.claim_outbox_batch(
                owner="relay",
                max_attempts=0,
            )

    def test_retry_is_bounded_and_dead_letters_after_attempt_limit(self):
        job_id = str(uuid4())
        self.create_job(job_id=job_id)
        outbox_id = self.outbox_id(job_id)
        now = utcnow() + timedelta(seconds=1)
        claim = self.repository.claim_outbox_batch(
            owner="relay", lease_ttl_seconds=10, limit=1, now=now
        )[0]
        self.assertFalse(self.repository.retry_outbox(
            outbox_id,
            claim["lease_token"],
            "BrokerUnavailable",
            delay_seconds=0,
            max_attempts=1,
            now=now,
        ))
        snapshot = self.repository.get_outbox_snapshot(outbox_id)
        self.assertEqual(snapshot["state"], "DEAD")
        self.assertEqual(snapshot["attempts"], 1)
        self.assertEqual(snapshot["last_error"], "BrokerUnavailable")
        self.assertEqual(
            self.repository.claim_outbox_batch(
                owner="relay-again",
                lease_ttl_seconds=10,
                limit=1,
                now=now + timedelta(seconds=1),
            ),
            [],
        )


@unittest.skipUnless(
    os.environ.get("WORKFLOW_DATABASE_URL"),
    "PostgreSQL concurrency test requires WORKFLOW_DATABASE_URL",
)
class PostgreSQLWorkflowOutboxConcurrencyTests(unittest.TestCase):
    """Exercise SKIP LOCKED with two independent PostgreSQL connections."""

    def test_locked_outbox_row_is_skipped_by_a_concurrent_relay(self):
        database_url = os.environ["WORKFLOW_DATABASE_URL"]
        repository = WorkflowRepository(database_url)
        competing_repository = WorkflowRepository(database_url)
        job_id = str(uuid4())
        plan = WorkflowOutboxRepositoryTests.plan(job_id)
        repository.create_job(
            job_id=job_id,
            idempotency_key="pg-outbox-" + job_id,
            request_hash="c" * 64,
            execution_plan=plan,
            enqueue_dispatch=True,
        )
        with repository._session() as session:
            outbox_id = session.execute(
                select(OutboxRecord.id).where(
                    OutboxRecord.job_id == job_id
                )
            ).scalar_one()

        try:
            # Hold the row lock on an explicitly checked-out PostgreSQL
            # connection. Using a Session here obscured the lock lifetime in
            # this concurrency test; the relay must observe this independent
            # transaction and skip the locked row.
            with repository.engine.connect() as lock_connection:
                # The executor must outlive the transaction, not the other
                # way around: a timeout first unwinds the transaction and
                # releases its row locks, then executor shutdown may wait for
                # the competing worker without holding those locks.
                with ThreadPoolExecutor(max_workers=1) as executor:
                    with lock_connection.begin():
                        # claim_outbox_batch is intentionally global. Lock
                        # every row that can become eligible during this short
                        # test, including fixtures left by earlier test classes,
                        # so the competing relay cannot claim an unrelated row.
                        locked_ids = set(lock_connection.execute(
                            text(
                                "SELECT id FROM workflow_outbox "
                                "WHERE available_at <= "
                                "CURRENT_TIMESTAMP + INTERVAL '1 minute' "
                                "AND (state = 'PENDING' OR "
                                "(state = 'PROCESSING' AND lease_expires_at <= "
                                "CURRENT_TIMESTAMP + INTERVAL '1 minute')) "
                                "FOR UPDATE"
                            )
                        ).scalars().all())
                        self.assertIn(outbox_id, locked_ids)
                        future = executor.submit(
                            competing_repository.claim_outbox_batch,
                            "relay-concurrent",
                            30,
                            1,
                        )
                        self.assertEqual(future.result(timeout=10), [])
        finally:
            with repository._session.begin() as session:
                job = session.get(JobRecord, job_id)
                if job is not None:
                    session.delete(job)
            competing_repository.close()
            repository.close()

    def test_two_independent_relays_claim_disjoint_rows_concurrently(self):
        database_url = os.environ["WORKFLOW_DATABASE_URL"]
        first_repository = WorkflowRepository(database_url)
        second_repository = WorkflowRepository(database_url)
        job_ids = [str(uuid4()), str(uuid4())]
        outbox_ids = set()
        try:
            # claim_outbox_batch is intentionally global. Defer unrelated
            # fixtures from earlier PostgreSQL suites so this test owns the
            # only due rows and can prove the two relay claims are disjoint.
            isolated_now = utcnow()
            with first_repository._session.begin() as session:
                session.query(OutboxRecord).filter(
                    OutboxRecord.state == "PENDING"
                ).update(
                    {OutboxRecord.available_at: isolated_now + timedelta(days=1)},
                    synchronize_session=False,
                )
                session.query(OutboxRecord).filter(
                    OutboxRecord.state == "PROCESSING"
                ).update(
                    {OutboxRecord.lease_expires_at: isolated_now + timedelta(days=1)},
                    synchronize_session=False,
                )
            for index, job_id in enumerate(job_ids):
                first_repository.create_job(
                    job_id=job_id,
                    idempotency_key="pg-relay-pair-{}-{}".format(index, job_id),
                    request_hash="d" * 64,
                    execution_plan=WorkflowOutboxRepositoryTests.plan(job_id),
                    enqueue_dispatch=True,
                )
            with first_repository._session() as session:
                rows = session.execute(
                    select(OutboxRecord).where(
                        OutboxRecord.job_id.in_(job_ids)
                    )
                ).scalars().all()
                outbox_ids = {row.id for row in rows}
                for row in rows:
                    row.available_at = isolated_now - timedelta(seconds=1)
            self.assertEqual(len(outbox_ids), 2)

            context = multiprocessing.get_context("spawn")
            start = context.Barrier(2)
            result_queue = context.Queue()
            processes = [
                context.Process(
                    target=_claim_outbox_in_process,
                    args=(database_url, owner, start, result_queue),
                )
                for owner in ("independent-relay-a", "independent-relay-b")
            ]
            try:
                for process in processes:
                    process.start()
                for process in processes:
                    process.join(timeout=20)
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                        process.join(timeout=5)
                    self.assertFalse(process.is_alive())
                    self.assertEqual(process.exitcode, 0)
                outcomes = [
                    result_queue.get(timeout=5)
                    for _process in processes
                ]
            finally:
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                        process.join(timeout=5)
                result_queue.close()
                result_queue.join_thread()

            self.assertEqual(
                {outcome["owner"] for outcome in outcomes},
                {"independent-relay-a", "independent-relay-b"},
            )
            self.assertTrue(all(len(outcome["ids"]) == 1 for outcome in outcomes))
            claimed_ids = {
                outbox_id
                for outcome in outcomes
                for outbox_id in outcome["ids"]
            }
            self.assertEqual(claimed_ids, outbox_ids)
            with first_repository._session() as session:
                rows = session.execute(
                    select(OutboxRecord).where(
                        OutboxRecord.id.in_(outbox_ids)
                    )
                ).scalars().all()
            self.assertEqual({row.state for row in rows}, {"PROCESSING"})
            self.assertEqual(
                {row.locked_by for row in rows},
                {"independent-relay-a", "independent-relay-b"},
            )
        finally:
            with first_repository._session.begin() as session:
                for job_id in job_ids:
                    job = session.get(JobRecord, job_id)
                    if job is not None:
                        session.delete(job)
            second_repository.close()
            first_repository.close()


if __name__ == "__main__":
    unittest.main()
