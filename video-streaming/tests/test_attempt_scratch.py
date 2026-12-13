"""Tests for private per-Attempt temporary scratch roots."""
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from types import SimpleNamespace
from contextlib import ExitStack
from unittest.mock import patch

from video_streaming import settings
from video_streaming.execution.attempt_scratch import attempt_temporary_directory
from video_streaming.execution.process_control import ProcessTreeTerminationError


class _Context:
    def __init__(self, attempt_id):
        self.attempt_id = attempt_id


class AttemptScratchTests(unittest.TestCase):
    def test_concurrent_attempts_get_distinct_private_roots_and_cleanup(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "scratch")
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with ExitStack() as stack:
                    first = stack.enter_context(
                        attempt_temporary_directory(_Context("attempt-a"), "media")
                    )
                    second = stack.enter_context(
                        attempt_temporary_directory(_Context("attempt-b"), "media")
                    )
                    self.assertNotEqual(first, second)
                    self.assertTrue(os.path.isdir(root))
                    canonical_root = os.path.realpath(root)
                    for path in (first, second):
                        self.assertEqual(
                            os.path.commonpath((canonical_root, os.path.realpath(path))),
                            canonical_root,
                        )
                        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700)
                    Path(first, "private.bin").write_bytes(b"attempt-a")
                    self.assertFalse(Path(second, "private.bin").exists())
                self.assertFalse(os.path.exists(first))
                self.assertFalse(os.path.exists(second))

    def test_unverified_process_tree_defers_scratch_cleanup(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "scratch")
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with self.assertRaises(ProcessTreeTerminationError):
                    with attempt_temporary_directory(
                        _Context("attempt-a"), "media"
                    ) as path:
                        marker = Path(path, "still-open.bin")
                        marker.write_bytes(b"keep until process termination is verified")
                        raise ProcessTreeTerminationError(
                            "Attempt cgroup remained populated"
                        )
            self.assertTrue(marker.is_file())
            self.assertEqual(
                marker.read_bytes(),
                b"keep until process termination is verified",
            )
            shutil.rmtree(path)

    def test_rejects_invalid_attempt_ids(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                for attempt_id in ("", "../escape", "attempt/one", "x" * 129, None):
                    with self.subTest(attempt_id=attempt_id):
                        with self.assertRaises(ValueError):
                            with attempt_temporary_directory(
                                _Context(attempt_id), "media"
                            ):
                                pass

    def test_rejects_invalid_purpose(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                for purpose in ("", "../escape", "Media", "a" * 33):
                    with self.subTest(purpose=purpose):
                        with self.assertRaises(ValueError):
                            with attempt_temporary_directory(
                                _Context("attempt-a"), purpose
                            ):
                                pass

    def test_rejects_world_writable_non_sticky_ancestor(self):
        with tempfile.TemporaryDirectory() as parent:
            shared = os.path.join(parent, "shared")
            os.mkdir(shared)
            os.chmod(shared, 0o777)
            root = os.path.join(shared, "worker-scratch")
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with self.assertRaisesRegex(ValueError, "writable by other users"):
                    with attempt_temporary_directory(
                        _Context("attempt-a"), "media"
                    ):
                        pass
            self.assertFalse(os.path.exists(root))

    def test_rejects_sticky_ancestor_owned_by_untrusted_user(self):
        with tempfile.TemporaryDirectory() as parent:
            shared = os.path.join(parent, "shared")
            os.mkdir(shared)
            os.chmod(shared, 0o1777)
            root = os.path.join(shared, "worker-scratch")
            real_lstat = os.lstat

            def untrusted_owner(path, *args, **kwargs):
                info = real_lstat(path, *args, **kwargs)
                if path == shared:
                    return SimpleNamespace(
                        st_mode=info.st_mode, st_uid=os.geteuid() + 1
                    )
                return info

            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with patch(
                    "video_streaming.execution.attempt_scratch.os.lstat",
                    side_effect=untrusted_owner,
                ):
                    with self.assertRaisesRegex(ValueError, "owned by the worker or root"):
                        with attempt_temporary_directory(
                            _Context("attempt-a"), "media"
                        ):
                            pass

    def test_rejects_untrusted_owned_scratch_root(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "worker-scratch")
            os.mkdir(root, 0o700)
            real_lstat = os.lstat

            def untrusted_owner(path, *args, **kwargs):
                info = real_lstat(path, *args, **kwargs)
                if path == root:
                    return SimpleNamespace(
                        st_mode=info.st_mode, st_uid=os.geteuid() + 1
                    )
                return info

            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with patch(
                    "video_streaming.execution.attempt_scratch.os.lstat",
                    side_effect=untrusted_owner,
                ):
                    with self.assertRaisesRegex(ValueError, "owned by the worker or root"):
                        with attempt_temporary_directory(
                            _Context("attempt-a"), "media"
                        ):
                            pass

    def test_allows_root_owned_sticky_ancestor(self):
        with tempfile.TemporaryDirectory() as parent:
            shared = os.path.join(parent, "shared")
            os.mkdir(shared)
            os.chmod(shared, 0o1777)
            root = os.path.join(shared, "worker-scratch")
            real_lstat = os.lstat

            def trusted_root_owner(path, *args, **kwargs):
                info = real_lstat(path, *args, **kwargs)
                if path == shared:
                    return SimpleNamespace(st_mode=info.st_mode, st_uid=0)
                return info

            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with patch(
                    "video_streaming.execution.attempt_scratch.os.lstat",
                    side_effect=trusted_root_owner,
                ):
                    with attempt_temporary_directory(
                        _Context("attempt-a"), "media"
                    ) as path:
                        self.assertTrue(os.path.isdir(path))

    def test_allows_sticky_shared_ancestor(self):
        with tempfile.TemporaryDirectory() as parent:
            shared = os.path.join(parent, "shared")
            os.mkdir(shared)
            os.chmod(shared, 0o1777)
            root = os.path.join(shared, "worker-scratch")
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with attempt_temporary_directory(
                    _Context("attempt-a"), "media"
                ) as path:
                    self.assertTrue(os.path.isdir(path))
                    self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700)

    def test_rejects_world_writable_root_without_sticky_bit(self):
        with tempfile.TemporaryDirectory() as root:
            os.chmod(root, 0o777)
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with self.assertRaisesRegex(ValueError, "writable by other users"):
                    with attempt_temporary_directory(
                        _Context("attempt-a"), "media"
                    ):
                        pass

    def test_rejects_percent_in_scratch_root_before_creation(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, "scratch%d")
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with self.assertRaisesRegex(ValueError, "must not contain '%'"):
                    with attempt_temporary_directory(_Context("attempt-a"), "package"):
                        pass
            self.assertFalse(os.path.exists(root))

    def test_rejects_relative_configured_root(self):
        with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", "relative/path"):
            with self.assertRaisesRegex(ValueError, "absolute path"):
                with attempt_temporary_directory(_Context("attempt-a"), "media"):
                    pass

    def test_cleanup_does_not_follow_symlinks_outside_attempt_root(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            marker = Path(outside, "keep.txt")
            marker.write_text("outside", encoding="utf-8")
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with attempt_temporary_directory(_Context("attempt-a"), "media") as path:
                    os.symlink(outside, os.path.join(path, "outside-link"))
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_text(encoding="utf-8"), "outside")


if __name__ == "__main__":
    unittest.main()
