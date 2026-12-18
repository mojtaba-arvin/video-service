"""Host-local LegacyTask scratch reaper safety and lifecycle tests."""
import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from video_streaming import settings
from video_streaming.execution.legacy_task_scratch_reaper import (
    LegacyTaskScratchReaper,
    _build_reaper,
)
from video_streaming.scratch_paths import ScratchPathIdentityError


class _FakeRepository:
    def __init__(self, claim):
        self.claim_result = {"claims": [claim], "quarantined": 0}
        self.completed = []
        self.released = []
        self.expired_results = 0

    def delete_expired_legacy_task_consumer_results(self, **_kwargs):
        return self.expired_results

    def claim_legacy_task_scratch_cleanup(self, **_kwargs):
        return self.claim_result

    def release_legacy_task_scratch_cleanup_claim(self, **kwargs):
        self.released.append(kwargs)
        return self.claim_result["claims"][0]["state"]

    def complete_legacy_task_scratch_cleanup(self, **kwargs):
        self.completed.append(kwargs)
        return {
            "CLEANED": "CLEANED",
            "MISSING": "MISSING",
            "QUARANTINED": "QUARANTINED",
            "RETRY": "CLEANUP_PENDING",
        }[kwargs["outcome"]]


class LegacyTaskScratchReaperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "scratch"
        self.root.mkdir(mode=0o700)
        self.child_name = "legacy-task-12345678-1234-1234-1234-123456789abc-finalize"
        self.child = self.root / self.child_name
        self.child.mkdir(mode=0o700)
        self.child_info = os.stat(str(self.child))
        self.root_info = os.stat(str(self.root))
        self.claim = {
            "record_id": "record-1",
            "execution_id": "12345678-1234-1234-1234-123456789abc",
            "owner_state": "CANCELLED",
            "purpose": "finalize",
            "root_path": str(self.root.resolve()),
            "root_device": self.root_info.st_dev,
            "root_inode": self.root_info.st_ino,
            "child_name": self.child_name,
            "child_device": self.child_info.st_dev,
            "child_inode": self.child_info.st_ino,
            "worker_id": "host-a",
            "boot_id": "boot-a",
            "process_pid": 4242,
            "process_start_ticks": 123456,
            "pid_namespace_inode": 55,
            "state": "ACTIVE",
            "claim_token": "claim-token-0123456789-abcdefghijk",
        }
        self.repository = _FakeRepository(self.claim)
        self.reaper = LegacyTaskScratchReaper(
            repository=self.repository,
            root_path=str(self.root),
            worker_id="host-a",
            boot_id="boot-a",
            pid_namespace_inode=55,
        )

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def _identity(start_ticks=123456, state="S", pid_namespace_inode=55):
        return {
            "pid": 4242,
            "start_ticks": start_ticks,
            "pid_namespace_inode": pid_namespace_inode,
            "current_pid_namespace_inode": 55,
            "state": state,
        }

    def _run_with_identity(self, identity):
        with patch(
            "video_streaming.execution.ingestion_scratch_reaper.read_process_identity",
            return_value=identity,
        ):
            return self.reaper.run_once()

    def test_expired_prepared_results_are_cleaned_in_bounded_pass(self):
        self.repository.expired_results = 3
        result = self._run_with_identity(None)
        self.assertEqual(result["result_records_expired"], 3)
        self.assertEqual(result["cleaned"], 1)

    def test_live_owner_releases_claim_without_deleting_or_spending_retry(self):
        result = self._run_with_identity(self._identity())
        self.assertEqual(result["deferred"], 1)
        self.assertEqual(result["cleaned"], 0)
        self.assertTrue(self.child.is_dir())
        self.assertEqual(len(self.repository.released), 1)
        self.assertEqual(self.repository.completed, [])

    def test_exited_owner_is_cleaned(self):
        result = self._run_with_identity(None)
        self.assertEqual(result["cleaned"], 1)
        self.assertFalse(self.child.exists())
        self.assertEqual(self.repository.completed[0]["outcome"], "CLEANED")

    def test_reused_pid_is_terminal_and_can_be_cleaned(self):
        result = self._run_with_identity(self._identity(start_ticks=999999))
        self.assertEqual(result["cleaned"], 1)
        self.assertFalse(self.child.exists())

    def test_zombie_owner_is_terminal_and_can_be_cleaned(self):
        result = self._run_with_identity(self._identity(state="Z"))
        self.assertEqual(result["cleaned"], 1)
        self.assertFalse(self.child.exists())

    def test_unreadable_process_identity_is_quarantined_without_deletion(self):
        with patch(
            "video_streaming.execution.ingestion_scratch_reaper.read_process_identity",
            side_effect=ScratchPathIdentityError(
                "process_identity_unavailable", "permission denied"
            ),
        ):
            result = self.reaper.run_once()
        self.assertEqual(result["quarantined"], 1)
        self.assertTrue(self.child.is_dir())
        self.assertEqual(self.repository.completed[0]["outcome"], "QUARANTINED")
        self.assertEqual(
            self.repository.completed[0]["reason"],
            "process_identity_unavailable",
        )

    def test_process_namespace_mismatch_is_quarantined(self):
        result = self._run_with_identity(
            self._identity(pid_namespace_inode=56)
        )
        self.assertEqual(result["quarantined"], 1)
        self.assertTrue(self.child.is_dir())

    def test_path_traversal_child_name_is_quarantined_without_deletion(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir(mode=0o700)
        marker = outside / "keep.txt"
        marker.write_text("preserve", encoding="utf-8")
        self.claim["child_name"] = "../outside"

        result = self._run_with_identity(None)

        self.assertEqual(result["quarantined"], 1)
        self.assertTrue(self.child.is_dir())
        self.assertEqual(marker.read_text(encoding="utf-8"), "preserve")
        self.assertEqual(
            self.repository.completed[0]["reason"],
            "child_name_invalid",
        )

    def test_foreign_worker_owner_is_quarantined_without_deletion(self):
        self.claim["worker_id"] = "host-b"

        result = self._run_with_identity(None)

        self.assertEqual(result["quarantined"], 1)
        self.assertTrue(self.child.is_dir())
        self.assertEqual(
            self.repository.completed[0]["reason"],
            "worker_or_boot_identity_mismatch",
        )

    def test_foreign_boot_owner_is_quarantined_without_deletion(self):
        self.claim["boot_id"] = "boot-b"

        result = self._run_with_identity(None)

        self.assertEqual(result["quarantined"], 1)
        self.assertTrue(self.child.is_dir())
        self.assertEqual(
            self.repository.completed[0]["reason"],
            "worker_or_boot_identity_mismatch",
        )

    def test_symlink_root_is_quarantined_without_following_target(self):
        real_root = self.root.with_name("scratch-real")
        self.root.rename(real_root)
        self.root.symlink_to(real_root, target_is_directory=True)

        result = self._run_with_identity(None)

        self.assertEqual(result["quarantined"], 1)
        self.assertTrue(self.root.is_symlink())
        self.assertTrue((real_root / self.child_name).is_dir())

    def test_root_replacement_is_quarantined(self):
        old_root = self.root.with_name("scratch-old")
        self.root.rename(old_root)
        self.root.mkdir(mode=0o700)
        result = self._run_with_identity(None)
        self.assertEqual(result["quarantined"], 1)
        self.assertTrue((old_root / self.child_name).is_dir())
        self.assertFalse((self.root / self.child_name).exists())

    def test_child_replacement_is_quarantined(self):
        child_fd = os.open(str(self.child), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            self.child.rmdir()
            self.child.mkdir(mode=0o700)
            result = self._run_with_identity(None)
        finally:
            os.close(child_fd)
        self.assertEqual(result["quarantined"], 1)
        self.assertTrue(self.child.is_dir())

    def test_symlink_child_is_quarantined_without_following_target(self):
        target = Path(self.temp.name) / "outside"
        target.mkdir(mode=0o700)
        self.child.rmdir()
        self.child.symlink_to(target, target_is_directory=True)
        result = self._run_with_identity(None)
        self.assertEqual(result["quarantined"], 1)
        self.assertTrue(self.child.is_symlink())
        self.assertTrue(target.is_dir())

    def test_allocating_row_without_child_is_marked_missing(self):
        self.child.rmdir()
        self.claim["state"] = "ALLOCATING"
        self.claim["child_device"] = None
        self.claim["child_inode"] = None
        result = self._run_with_identity(None)
        self.assertEqual(result["missing"], 1)
        self.assertEqual(self.repository.completed[0]["outcome"], "MISSING")

    def test_allocating_row_with_unrecorded_child_is_quarantined(self):
        self.claim["state"] = "ALLOCATING"
        self.claim["child_device"] = None
        self.claim["child_inode"] = None
        result = self._run_with_identity(None)
        self.assertEqual(result["quarantined"], 1)
        self.assertTrue(self.child.is_dir())

    def test_transient_filesystem_error_uses_bounded_retry(self):
        with patch(
            "video_streaming.execution.ingestion_scratch_reaper.read_process_identity",
            return_value=None,
        ), patch(
            "video_streaming.execution.ingestion_scratch_reaper.remove_private_scratch_directory",
            side_effect=OSError(errno.EBUSY, "busy"),
        ):
            result = self.reaper.run_once()
        self.assertEqual(result["retry"], 1)
        self.assertEqual(self.repository.completed[0]["outcome"], "RETRY")
        self.assertTrue(self.child.is_dir())

    def test_reaper_feature_is_independent_of_cgroup_v2(self):
        identity = {
            "pid": os.getpid(),
            "start_ticks": 1,
            "pid_namespace_inode": 55,
            "current_pid_namespace_inode": 55,
            "state": "S",
        }
        with patch.object(settings, "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED", True), \
             patch.object(settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ROOT", str(self.root)), \
             patch.object(settings, "WORKFLOW_HOST_WORKER_ID", "host-a"), \
             patch.object(settings, "ATTEMPT_CGROUP_V2_WORKER_ID", ""), \
             patch.object(settings, "ATTEMPT_CGROUP_V2_ENABLED", False), \
             patch(
                 "video_streaming.execution.legacy_task_scratch_reaper.read_boot_id",
                 return_value="boot-a",
             ), patch(
                 "video_streaming.execution.legacy_task_scratch_reaper.read_process_identity",
                 return_value=identity,
             ), patch(
                 "video_streaming.execution.legacy_task_scratch_reaper.get_workflow_repository",
                 return_value=self.repository,
             ):
            reaper = _build_reaper()
        self.assertIsInstance(reaper, LegacyTaskScratchReaper)
        self.assertFalse(settings.ATTEMPT_CGROUP_V2_ENABLED)

    def test_disabled_reaper_fails_closed(self):
        with patch.object(settings, "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED", False):
            with self.assertRaisesRegex(RuntimeError, "is false"):
                _build_reaper()


if __name__ == "__main__":
    unittest.main()
