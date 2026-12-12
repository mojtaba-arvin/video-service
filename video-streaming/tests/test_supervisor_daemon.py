"""Standalone cgroup supervisor stays scoped to one configured worker host."""

import unittest
from unittest.mock import patch

from video_streaming import settings
from video_streaming.execution import supervisor_daemon


class SupervisorDaemonTests(unittest.TestCase):

    def test_disabled_supervisor_does_not_open_database(self):
        with patch.object(settings, "ATTEMPT_CGROUP_V2_ENABLED", False), patch(
            "video_streaming.execution.supervisor_daemon.get_workflow_repository"
        ) as get_repository:
            result = supervisor_daemon.run_once()
        self.assertEqual(result["status"], "disabled")
        get_repository.assert_not_called()

    def test_enabled_supervisor_passes_local_host_identity_and_keys(self):
        repository = object()
        with patch.object(settings, "ATTEMPT_CGROUP_V2_ENABLED", True), patch.object(
            settings, "ATTEMPT_CGROUP_V2_ROOT", "/sys/fs/cgroup/video-service"
        ), patch.object(
            settings, "ATTEMPT_CGROUP_V2_WORKER_ID", "worker-host-a"
        ), patch.object(
            settings, "ATTEMPT_CGROUP_V2_CLEANUP_TIMEOUT_SECONDS", 7.0
        ), patch(
            "video_streaming.execution.supervisor_daemon.get_workflow_repository",
            return_value=repository,
        ), patch(
            "video_streaming.execution.supervisor_daemon.reconcile_orphaned_attempt_cgroups",
            return_value={"status": "reconciled", "scanned": 2, "receipts": 1, "failed": 0},
        ) as reconcile, patch.dict("os.environ", {
            "ATTEMPT_TERMINATION_RECEIPT_KEY_ID": "key-2026",
            "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64": "private",
            "ATTEMPT_TERMINATION_RECEIPT_PUBLIC_KEYS_JSON": "public",
        }, clear=False):
            result = supervisor_daemon.run_once(limit=17)

        self.assertEqual(result["receipts"], 1)
        reconcile.assert_called_once_with(
            repository,
            "/sys/fs/cgroup/video-service",
            "key-2026",
            "private",
            "public",
            worker_id="worker-host-a",
            limit=17,
            cleanup_timeout_seconds=7.0,
        )

    def test_database_startup_failure_is_redacted(self):
        with patch.object(
            settings, "ATTEMPT_CGROUP_V2_ENABLED", True
        ), patch.object(
            settings, "ATTEMPT_CGROUP_V2_WORKER_ID", "worker-host-a"
        ), patch(
            "video_streaming.execution.supervisor_daemon.get_workflow_repository",
            side_effect=RuntimeError("postgres://secret-password"),
        ):
            result = supervisor_daemon.run_once()

        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["error_code"], "RuntimeError")
        self.assertNotIn("secret-password", repr(result))

    def test_supervisor_loop_bounds_are_validated(self):
        with self.assertRaisesRegex(ValueError, "interval_seconds"):
            supervisor_daemon.run_forever(interval_seconds=0)
        with self.assertRaisesRegex(ValueError, "limit"):
            supervisor_daemon.run_forever(interval_seconds=15, limit=501)


if __name__ == "__main__":
    unittest.main()
