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
from video_streaming.scratch_paths import ScratchPathIdentityError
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

    def test_persistent_registration_precedes_create_and_cleanup_is_audited(self):
        with tempfile.TemporaryDirectory() as root:
            calls = []
            directory_holder = {}

            def register(purpose, root_path, child_name, root_info, boot_id):
                path = os.path.join(root_path, child_name)
                self.assertFalse(os.path.exists(path))
                self.assertEqual(purpose, "media")
                self.assertEqual(root_info.st_dev, os.stat(root_path).st_dev)
                self.assertTrue(boot_id)
                directory_holder["path"] = path
                calls.append(("register", child_name))
                return "scratch-record-1"

            def activate(record_id, child_info):
                self.assertEqual(record_id, "scratch-record-1")
                self.assertTrue(os.path.isdir(directory_holder["path"]))
                self.assertEqual(child_info.st_ino, os.stat(directory_holder["path"]).st_ino)
                calls.append(("activate", record_id))

            def finish(record_id, state, reason=None):
                calls.append((state, reason))
                return True

            context = _Context("attempt-a")
            context.register_scratch = register
            context.activate_scratch = activate
            context.finish_scratch = finish
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with attempt_temporary_directory(context, "media") as path:
                    self.assertEqual(path, directory_holder["path"])
                    Path(path, "payload.bin").write_bytes(b"persisted")
            self.assertFalse(os.path.exists(path))
            self.assertEqual([call[0] for call in calls], [
                "register", "activate", "CLEANED",
            ])

    def test_persistent_attempt_usage_sampler_is_started_and_stopped_before_cleanup(self):
        with tempfile.TemporaryDirectory() as root:
            calls = []
            context = _Context("attempt-a")
            context.register_scratch = lambda *args: calls.append("register") or "record-1"
            context.activate_scratch = lambda *args: calls.append("activate") or True
            context.finish_scratch = lambda *args, **kwargs: calls.append("finish") or True
            context.record_scratch_usage = lambda *args: calls.append(
                ("usage", args)
            ) or True

            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with patch.object(
                    settings, "WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_ENABLED", True
                ):
                    with patch.object(
                        settings,
                        "WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_INTERVAL_SECONDS",
                        0.5,
                    ):
                        with patch(
                            "video_streaming.execution.attempt_scratch.ScratchUsageSampler"
                        ) as sampler_class:
                            sampler = sampler_class.return_value
                            sampler.start.side_effect = lambda: calls.append("sampler_start")
                            sampler.stop.side_effect = lambda: calls.append("sampler_stop")
                            with attempt_temporary_directory(context, "media") as path:
                                self.assertTrue(os.path.isdir(path))
                                scratch_identity = os.stat(path, follow_symlinks=False)
                            self.assertEqual(
                                calls,
                                [
                                    "register", "activate", "sampler_start",
                                    "sampler_stop", "finish",
                                ],
                            )
                            sampler_class.assert_called_once()
                            self.assertEqual(
                                sampler_class.call_args.kwargs["interval_seconds"],
                                0.5,
                            )
                            self.assertEqual(
                                sampler_class.call_args.kwargs["expected_device"],
                                scratch_identity.st_dev,
                            )
                            self.assertEqual(
                                sampler_class.call_args.kwargs["expected_inode"],
                                scratch_identity.st_ino,
                            )
                            recorder = sampler_class.call_args.args[1]
                            recorder(123, "sample-time", 500, None)
                            self.assertEqual(calls[-1][0], "usage")
                            self.assertEqual(
                                calls[-1][1],
                                ("record-1", 123, "sample-time", 500, None),
                            )

    def test_enabled_attempt_accounting_requires_persistent_usage_callback(self):
        with tempfile.TemporaryDirectory() as root:
            context = _Context("attempt-a")
            context.register_scratch = lambda *args: "record-1"
            context.activate_scratch = lambda *args: True
            context.finish_scratch = lambda *args, **kwargs: True
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with patch.object(
                    settings, "WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_ENABLED", True
                ):
                    with self.assertRaisesRegex(ValueError, "persistence callback is missing"):
                        with attempt_temporary_directory(context, "media"):
                            pass
            self.assertEqual(os.listdir(root), [])

    def test_persistent_cleanup_is_deferred_when_process_tree_is_unverified(self):
        with tempfile.TemporaryDirectory() as root:
            calls = []
            context = _Context("attempt-a")
            context.register_scratch = lambda *args: "scratch-record-2"
            context.activate_scratch = lambda *args: True
            context.finish_scratch = lambda record_id, state, reason=None: calls.append(
                (record_id, state, reason)
            ) or True
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with self.assertRaises(ProcessTreeTerminationError):
                    with attempt_temporary_directory(context, "media") as path:
                        Path(path, "still-open.bin").write_bytes(b"keep")
                        raise ProcessTreeTerminationError("scope is still populated")
            self.assertTrue(Path(path, "still-open.bin").is_file())
            self.assertEqual(calls, [
                ("scratch-record-2", "CLEANUP_PENDING", "process_termination_unverified"),
            ])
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

    def test_cleanup_quarantines_symlinks_without_following_them(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            marker = Path(outside, "keep.txt")
            marker.write_text("outside", encoding="utf-8")
            with patch.object(settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", root):
                with self.assertRaises(ScratchPathIdentityError):
                    with attempt_temporary_directory(_Context("attempt-a"), "media") as path:
                        os.symlink(outside, os.path.join(path, "outside-link"))
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_text(encoding="utf-8"), "outside")
            self.assertTrue(os.path.islink(os.path.join(path, "outside-link")))
            self.assertTrue(os.path.isdir(path))
            shutil.rmtree(path)


if __name__ == "__main__":
    unittest.main()
