import importlib
import importlib.util
import os
import tempfile
import unittest
from unittest.mock import patch

if importlib.util.find_spec("celery"):
    from video_streaming import settings
    from video_streaming.workflows import tasks
    from video_streaming.workflows import tracing
    from video_streaming.ffmpeg.tasks.upload_file import (
        _cleanup_local_scratch_file,
        _publish_leased_file,
    )
else:
    settings = None
    tasks = None
    tracing = None
    _cleanup_local_scratch_file = None
    _publish_leased_file = None


@unittest.skipUnless(
    importlib.util.find_spec("celery"),
    "Celery is installed only in the integration runtime",
)
class WorkflowTaskConsumerTests(unittest.TestCase):
    def test_output_revoke_scratch_cleanup_is_best_effort(self):
        with tempfile.NamedTemporaryFile(delete=False) as scratch:
            scratch_path = scratch.name
            scratch.write(b"temporary output")
        self.assertTrue(os.path.exists(scratch_path))

        _cleanup_local_scratch_file(scratch_path)
        self.assertFalse(os.path.exists(scratch_path))
        # A retry after cleanup must tolerate an already-missing file.
        _cleanup_local_scratch_file(scratch_path)

    def _run_publication_revoke_case(self, revoke_during_validation):
        from types import SimpleNamespace
        from unittest.mock import patch

        class Repository:
            def claim_publication_attempt(self, **_kwargs):
                return ("publication-id", 1, "lease-token", None)

            def start_publishing(self, *_args, **_kwargs):
                return True

            def cancel_attempt(self, *args, **kwargs):
                self.cancel_args = args
                self.cancel_kwargs = kwargs
                return True

        class Heartbeat:
            def __init__(self, *_args, **_kwargs):
                pass

            def assert_owned(self):
                return None

        class Meter:
            def start(self):
                return self

            def stop(self):
                return {}

        class UploadCallback:
            def __init__(self, **_kwargs):
                self.file_progress = lambda *_args: None

        class Storage:
            def upload_file_by_path(self, **_kwargs):
                return None

            def head(self, **_kwargs):
                callback = getattr(self, "on_head", None)
                if callback is not None:
                    callback()
                return {"ContentLength": 4}

            def read_range(self, **_kwargs):
                return b"x"

        class Task:
            request = SimpleNamespace(hostname="worker", id="task-id")
            output_status = SimpleNamespace(UPLOADING="UPLOADING")

            def __init__(self):
                self.s3_service = Storage()
                self.output_revoked = False

            @staticmethod
            def is_forced_to_stop(_job_id):
                return False

            def is_output_forced_to_stop(self, _job_id, _output_id):
                return not revoke_during_validation or self.output_revoked

            @staticmethod
            def save_output_status(*_args):
                return None

            @staticmethod
            def raise_revoke_output(_job_id, _output_id):
                return RuntimeError("output revoked")

        repository = Repository()
        task = Task()
        if revoke_during_validation:
            # Model the revoke arriving while the uploaded object is being
            # validated by the storage HEAD/read-back checks.
            task.s3_service.on_head = lambda: setattr(
                task, "output_revoked", True
            )
        with tempfile.NamedTemporaryFile(delete=False) as scratch:
            scratch_path = scratch.name
            scratch.write(b"data")
        upload_module = importlib.import_module(
            "video_streaming.ffmpeg.tasks.upload_file"
        )
        patches = (
            patch.object(upload_module, "AttemptLeaseHeartbeat", Heartbeat),
            patch.object(upload_module, "ProcessResourceMeter", Meter),
            patch.object(upload_module, "S3UploadCallback", UploadCallback),
            patch.object(upload_module, "configured_pricing", return_value=None),
            patch.object(upload_module, "attempt_scoped_object_key", return_value="attempt-key"),
        )
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            with self.assertRaisesRegex(RuntimeError, "output revoked"):
                _publish_leased_file(
                    task,
                    repository,
                    scratch_path,
                    4,
                    "vod/output.mp4",
                    "output-bucket",
                    "job-id",
                    "output-a",
                    "processing-attempt",
                    {},
                )
        self.assertFalse(os.path.exists(scratch_path))
        self.assertTrue(repository.cancel_kwargs["output_only"])

    def test_output_revoke_before_publication_cleans_scratch_file(self):
        self._run_publication_revoke_case(revoke_during_validation=False)

    def test_output_revoke_during_storage_validation_cleans_scratch_file(self):
        self._run_publication_revoke_case(revoke_during_validation=True)

    def test_dispatch_is_disabled_by_default_and_fails_closed(self):
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", False
        ):
            with self.assertRaisesRegex(RuntimeError, "disabled"):
                tasks.dispatch_plan.run(
                    "job", "workflow", "1", "a" * 64
                )

    def test_outbox_relay_is_disabled_with_the_durable_feature_gate(self):
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", False
        ):
            self.assertEqual(
                tasks.relay_workflow_outbox.run(),
                {"status": "disabled"},
            )

    def test_dispatch_rejects_plan_identity_mismatch_before_fanout(self):
        class Repository:
            def get_execution_plan(self, job_id):
                return {
                    "workflow_id": "workflow-actual",
                    "workflow_version": "1",
                    "fingerprint": "b" * 64,
                    "plan": {"nodes": [{
                        "node_id": "root",
                        "stage_key": "root-stage",
                    }]},
                }

        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            tasks._assert_dispatch_identity(
                Repository(), "job", "workflow-expected", "1", "a" * 64
            )

    def test_dispatch_fans_out_only_repository_ready_nodes(self):
        class Repository:
            def get_execution_plan(self, job_id):
                return {
                    "workflow_id": "workflow",
                    "workflow_version": "1",
                    "fingerprint": "a" * 64,
                    "plan": {"nodes": [
                        {"node_id": "root"},
                        {"node_id": "blocked-child"},
                    ]},
                }

            def get_ready_node_ids(self, job_id):
                return ["root"]

        with patch.object(
                settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", True):
            with patch.object(
                    tasks, "get_workflow_repository",
                    return_value=Repository()):
                with patch.object(tasks, "_build_executor"):
                    with patch.object(
                            tasks.execute_node, "apply_async") as publish:
                        result = tasks.dispatch_plan.run(
                            "job", "workflow", "1", "a" * 64
                        )

        self.assertEqual(result, {"status": "dispatched", "nodes": 1})
        publish.assert_called_once_with(
            args=("job", "root", "workflow", "1", "a" * 64)
        )

    def test_capacity_deferred_node_commits_durable_retry_intent_without_broker_countdown(self):
        class Repository:
            def get_execution_plan(self, job_id):
                return {
                    "workflow_id": "workflow",
                    "workflow_version": "1",
                    "fingerprint": "a" * 64,
                    "plan": {"nodes": [{
                        "node_id": "root",
                        "stage_key": "root-stage",
                    }]},
                }

            def record_capacity_admission_outcome(
                    self, job_id, stage_key, reason_codes,
                    retryable, max_deferrals, expected_stage_version,
                    dry_run=False, retry_after_seconds=15, admission_window_marker=None):
                if not hasattr(self, "capacity_outcomes"):
                    self.capacity_outcomes = []
                self.capacity_outcomes.append((
                    job_id, stage_key, tuple(reason_codes), retryable,
                    max_deferrals, expected_stage_version, dry_run,
                    retry_after_seconds,
                ))
                return True

        class Executor:
            def execute(self, job_id, node_id):
                return {
                    "status": "capacity_deferred",
                    "node_id": node_id,
                    "stage_version": 4,
                    "reason_codes": ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
                    "retry_after_seconds": 15,
                }

        repository = Repository()
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", True
        ), patch.object(
            tasks, "get_workflow_repository", return_value=repository
        ), patch.object(
            tasks, "_build_executor", return_value=Executor()
        ), patch.object(
            tasks.execute_node, "apply_async"
        ) as publish:
            result = tasks.execute_node.run(
                "job", "root", "workflow", "1", "a" * 64
            )

        self.assertEqual(result["status"], "capacity_deferred")
        self.assertEqual(
            repository.capacity_outcomes,
            [
                ("job", "root-stage", ("GLOBAL_CPU_CAPACITY_EXHAUSTED",), True, 20, 4, False, 15),
            ],
        )
        publish.assert_not_called()

    def test_capacity_retry_database_failure_requeues_late_acked_delivery(self):
        from celery.exceptions import Reject

        class Repository:
            def get_execution_plan(self, job_id):
                return {
                    "workflow_id": "workflow",
                    "workflow_version": "1",
                    "fingerprint": "a" * 64,
                    "plan": {"nodes": [{
                        "node_id": "root",
                        "stage_key": "root-stage",
                    }]},
                }

            def record_capacity_admission_outcome(
                    self, job_id, stage_key, reason_codes,
                    retryable, max_deferrals, expected_stage_version,
                    dry_run=False, retry_after_seconds=15, admission_window_marker=None):
                self.arguments = (
                    job_id, stage_key, tuple(reason_codes), retryable,
                    max_deferrals, expected_stage_version, retry_after_seconds,
                )
                raise RuntimeError("database unavailable")

        class Executor:
            def execute(self, job_id, node_id):
                return {
                    "status": "capacity_deferred",
                    "node_id": node_id,
                    "stage_version": 4,
                    "reason_codes": ["GLOBAL_CPU_CAPACITY_EXHAUSTED"],
                    "retry_after_seconds": 15,
                }

        repository = Repository()
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", True
        ), patch.object(
            tasks, "get_workflow_repository", return_value=repository
        ), patch.object(
            tasks, "_build_executor", return_value=Executor()
        ), patch.object(tasks.execute_node, "apply_async") as publish:
            with self.assertRaises(Reject) as rejected:
                tasks.execute_node.run(
                    "job", "root", "workflow", "1", "a" * 64
                )
        self.assertTrue(rejected.exception.requeue)
        publish.assert_not_called()
        self.assertEqual(
            repository.arguments,
            (
                "job", "root-stage", ("GLOBAL_CPU_CAPACITY_EXHAUSTED",),
                True, 20, 4, 15,
            ),
        )

    def test_cgroup_enabled_attempts_use_stable_per_host_lease_owner(self):
        with patch.object(
            settings, "ATTEMPT_CGROUP_V2_ENABLED", True
        ), patch.object(
            settings, "ATTEMPT_CGROUP_V2_WORKER_ID", "worker-host-a"
        ), patch.object(tasks, "WorkflowNodeExecutor") as executor:
            tasks._build_executor()
        self.assertEqual(
            executor.call_args.kwargs["worker_id"], "worker-host-a"
        )

    def test_capacity_deferred_reconciler_is_feature_gated_and_bounded(self):
        class Repository:
            def reconcile_capacity_deferred_stages(
                    self, limit, publish_loss_grace_seconds):
                self.arguments = (limit, publish_loss_grace_seconds)
                return {"reconciled": 2, "candidates": 3}

        repository = Repository()
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", False
        ), patch.object(
            tasks, "get_workflow_repository", return_value=repository
        ):
            self.assertEqual(
                tasks.reconcile_capacity_deferred_workflow_stages.run(),
                {"status": "disabled", "reconciled": 0, "candidates": 0},
            )
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", True
        ), patch.object(
            tasks, "get_workflow_repository", return_value=repository
        ):
            self.assertEqual(
                tasks.reconcile_capacity_deferred_workflow_stages.run(),
                {"status": "reconciled", "reconciled": 2, "candidates": 3},
            )
        self.assertEqual(repository.arguments, (100, 60))

    def test_expired_lease_recovery_sweep_runs_cancel_only_when_dispatch_is_off(self):
        class Repository:
            def mark_expired_capacity_reservations_for_reconciliation(self, limit):
                self.quarantine_limit = limit
                return 4

            def recover_expired_attempts(
                    self, limit, cancel_only, require_termination_evidence):
                self.arguments = (
                    limit, cancel_only, require_termination_evidence
                )
                return 2

        repository = Repository()
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", False
        ), patch.object(
            settings, "ATTEMPT_CGROUP_V2_ENABLED", True
        ), patch.object(
            settings, "WORKFLOW_DATABASE_URL", "postgresql://test"
        ), patch.object(
            tasks, "get_workflow_repository", return_value=repository
        ) as get_repository:
            result = tasks.recover_expired_workflow_attempts.run()

        self.assertEqual(
            result,
            {
                "status": "capacity_quarantine_and_cancellation_recovery_only",
                "recovered": 2,
                "capacity_reservations_quarantined": 4,
            },
        )
        self.assertEqual(repository.arguments, (100, True, True))
        self.assertEqual(repository.quarantine_limit, 100)
        get_repository.assert_called_once_with(required=True)

    def test_attempt_recovery_runs_when_capacity_sweep_fails(self):
        class Repository:
            def mark_expired_capacity_reservations_for_reconciliation(self, limit):
                self.quarantine_limit = limit
                raise RuntimeError("capacity sweep unavailable")

            def recover_expired_attempts(
                    self, limit, cancel_only, require_termination_evidence):
                self.recovery_arguments = (
                    limit, cancel_only, require_termination_evidence
                )
                return 2

        repository = Repository()
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", False
        ), patch.object(
            settings, "ATTEMPT_CGROUP_V2_ENABLED", False
        ), patch.object(
            settings, "WORKFLOW_DATABASE_URL", "postgresql://test"
        ), patch.object(
            tasks, "get_workflow_repository", return_value=repository
        ):
            # The traced Celery task intentionally redacts exception text;
            # assert propagation without requiring the private failure message.
            with self.assertRaises(RuntimeError):
                tasks.recover_expired_workflow_attempts.run()

        self.assertEqual(repository.quarantine_limit, 100)
        self.assertEqual(repository.recovery_arguments, (100, True, False))

    def test_expired_lease_recovery_sweep_runs_full_recovery_when_enabled(self):
        class Repository:
            def mark_expired_capacity_reservations_for_reconciliation(self, limit):
                self.quarantine_limit = limit
                return 5

            def recover_expired_attempts(
                    self, limit, cancel_only, require_termination_evidence):
                self.arguments = (
                    limit, cancel_only, require_termination_evidence
                )
                return 3

        repository = Repository()
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", True
        ), patch.object(
            settings, "ATTEMPT_CGROUP_V2_ENABLED", True
        ), patch.object(
            settings, "WORKFLOW_DATABASE_URL", "postgresql://test"
        ), patch.object(
            tasks, "get_workflow_repository", return_value=repository
        ):
            result = tasks.recover_expired_workflow_attempts.run()

        self.assertEqual(result, {
            "status": "recovered",
            "recovered": 3,
            "capacity_reservations_quarantined": 5,
        })
        self.assertEqual(repository.arguments, (100, False, True))
        self.assertEqual(repository.quarantine_limit, 100)

    def test_expired_lease_recovery_sweep_is_disabled_without_database(self):
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", False
        ), patch.object(
            settings, "WORKFLOW_DATABASE_URL", ""
        ):
            with patch.object(tasks, "get_workflow_repository") as repository:
                self.assertEqual(
                    tasks.recover_expired_workflow_attempts.run(),
                    {
                        "status": "disabled",
                        "recovered": 0,
                        "capacity_reservations_quarantined": 0,
                    },
                )
                repository.assert_not_called()

    def test_expired_attempt_reconciler_is_disabled_by_default(self):
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", False
        ):
            with patch.object(tasks, "get_workflow_repository") as repository:
                self.assertEqual(
                    tasks.reconcile_expired_workflow_attempts.run(),
                    {"status": "disabled", "jobs": 0, "dispatched": 0},
                )
                repository.assert_not_called()

    def test_expired_attempt_reconciler_redispatches_only_jobs_with_ready_nodes(self):
        class Repository:
            def list_jobs_with_expired_attempts(self, limit):
                self.asserted_limit = limit
                return ["expired-job", "terminal-job"]

            def get_execution_plan(self, job_id):
                if job_id == "terminal-job":
                    return None
                return {
                    "workflow_id": "workflow",
                    "workflow_version": "1",
                    "fingerprint": "a" * 64,
                    "plan": {"nodes": []},
                }

            def get_ready_node_ids(self, job_id):
                return ["root"] if job_id == "expired-job" else []

        repository = Repository()
        with patch.object(
            settings, "WORKFLOW_DURABLE_DISPATCH_ENABLED", True
        ):
            with patch.object(
                tasks, "get_workflow_repository", return_value=repository
            ):
                with patch.object(tasks.dispatch_plan, "apply_async") as publish:
                    result = tasks.reconcile_expired_workflow_attempts.run()

        self.assertEqual(result, {
            "status": "reconciled", "jobs": 2, "dispatched": 1,
        })
        self.assertEqual(repository.asserted_limit, 100)
        publish.assert_called_once_with(
            args=("expired-job", "workflow", "1", "a" * 64),
            expires=45,
        )

    def test_handler_factory_is_mandatory_and_explicit(self):
        with patch.object(settings, "WORKFLOW_HANDLER_FACTORY", ""):
            with self.assertRaisesRegex(RuntimeError, "module:callable"):
                tasks._load_handler_factory()

    def test_capacity_retry_reconciler_span_name_is_allowlisted(self):
        self.assertIn(
            "workflow.reconcile_capacity_deferred_stages",
            tracing._ALLOWED_SPAN_NAMES,
        )

if __name__ == "__main__":
    unittest.main()
