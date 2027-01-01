"""PostgreSQL concurrency and rollback acceptance for PlanOutputs v3.

These tests are skipped in the fast SQLite suite and run explicitly by the
PostgreSQL durable-repository CI job.
"""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from video_streaming.workflows.repository import (
    CapacityReservationRecord,
    JobRecord,
    OutboxRecord,
    StageRecord,
    WorkflowRecord,
    WorkflowRepository,
)

try:
    from test_plan_outputs_v3_repository import execution_plan, owner, plan_document
except ImportError:
    from video_streaming.tests.test_plan_outputs_v3_repository import (
        execution_plan, owner, plan_document,
    )


@unittest.skipUnless(
    os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
    "requires the PostgreSQL durable-repository CI database",
)
class PlanOutputsV3PostgresAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repository = WorkflowRepository(
            os.environ["WORKFLOW_DATABASE_URL"], create_schema=False
        )

    @classmethod
    def tearDownClass(cls):
        cls.repository.close()

    def persist(self, tenant_id, request_key=None):
        return self.repository.persist_plan_outputs_v3(
            tenant_id=tenant_id,
            source_ref_sha256=uuid4().hex + uuid4().hex,
            request_key=request_key or "pg-" + uuid4().hex,
            request_hash=uuid4().hex + uuid4().hex,
            document=plan_document(),
        )

    def test_concurrent_duplicate_request_replays_one_immutable_record(self):
        tenant_id = "plan-v3-concurrency-" + uuid4().hex
        request_key = "pg-concurrent-" + uuid4().hex
        source_digest = uuid4().hex + uuid4().hex
        request_hash = uuid4().hex + uuid4().hex
        document = plan_document()
        barrier = Barrier(2)

        def persist_once():
            barrier.wait(timeout=10)
            return self.repository.persist_plan_outputs_v3(
                tenant_id=tenant_id,
                source_ref_sha256=source_digest,
                request_key=request_key,
                request_hash=request_hash,
                document=document,
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(persist_once)
            second = executor.submit(persist_once)
            results = [first.result(timeout=30), second.result(timeout=30)]

        self.assertEqual(results[0]["id"], results[1]["id"])
        self.assertEqual(results[0]["plan_digest"], results[1]["plan_digest"])
        self.assertEqual(sorted(result["created"] for result in results), [False, True])
        loaded = self.repository.get_plan_outputs_v3(
            results[0]["id"], tenant_id
        )
        self.assertEqual(loaded["document"], document)

    def test_failed_job_stage_insert_rolls_back_job_workflow_and_outbox(self):
        tenant_id = "plan-v3-rollback-" + uuid4().hex
        saved = self.persist(tenant_id)
        job_id = str(uuid4())
        suffix = uuid4().hex
        function_name = "reject_plan_v3_stage_" + suffix
        trigger_name = "reject_plan_v3_stage_" + suffix

        with self.repository.engine.begin() as connection:
            connection.execute(text(
                f"""
                CREATE FUNCTION {function_name}() RETURNS trigger
                LANGUAGE plpgsql AS $$
                DECLARE
                    target_job_id TEXT;
                BEGIN
                    SELECT job_id INTO target_job_id
                    FROM workflow_workflows
                    WHERE id = NEW.workflow_id;
                    IF target_job_id = '${job_id}' THEN
                        RAISE EXCEPTION 'injected PlanOutputs v3 rollback test';
                    END IF;
                    RETURN NEW;
                END;
                $$
                """
            ))
            connection.execute(text(
                f"""
                CREATE TRIGGER {trigger_name}
                BEFORE INSERT ON workflow_stages
                FOR EACH ROW EXECUTE FUNCTION {function_name}()
                """
            ))

        try:
            with self.assertRaisesRegex(SQLAlchemyError, "injected PlanOutputs v3 rollback test"):
                self.repository.create_job(
                    job_id=job_id,
                    idempotency_key="pg-plan-v3-rollback-" + job_id,
                    request_hash=uuid4().hex + uuid4().hex,
                    workflow_name="video.vod",
                    execution_plan=execution_plan(job_id),
                    owner_principal=owner(tenant_id),
                    metadata={"provider_contract_version": "v3"},
                    plan_outputs_v3_id=saved["id"],
                    selected_plan_id=saved["document"]["plans"][0]["plan_id"],
                    selected_plan_digest=saved["plan_digest"],
                    execution_backend="durable_vod_v1",
                    enqueue_dispatch=True,
                    outbox_dedupe_key="pg-plan-v3-rollback-" + job_id,
                )
        finally:
            with self.repository.engine.begin() as connection:
                connection.execute(text(
                    f"DROP TRIGGER IF EXISTS {trigger_name} ON workflow_stages"
                ))
                connection.execute(text(
                    f"DROP FUNCTION IF EXISTS {function_name}()"
                ))

        self.assertIsNone(self.repository.get_job_snapshot(job_id))
        with self.repository._session() as session:
            for model in (
                JobRecord, WorkflowRecord, StageRecord,
                OutboxRecord, CapacityReservationRecord,
            ):
                statement = select(func.count()).select_from(model)
                if model is JobRecord:
                    statement = statement.where(JobRecord.id == job_id)
                elif model is StageRecord:
                    statement = statement.join(
                        WorkflowRecord,
                        StageRecord.workflow_id == WorkflowRecord.id,
                    ).where(WorkflowRecord.job_id == job_id)
                else:
                    statement = statement.where(model.job_id == job_id)
                count = session.scalar(statement)
                self.assertEqual(count, 0, model.__tablename__)
        self.assertIsNotNone(
            self.repository.get_plan_outputs_v3(saved["id"], tenant_id)
        )


if __name__ == "__main__":
    unittest.main()
