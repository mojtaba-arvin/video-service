"""Unit tests for fail-closed Attempt cgroup v2 management."""
import os
import tempfile
import unittest
from unittest import mock

from video_streaming.execution.cgroup_v2 import (
    AttemptCgroupV2,
    CgroupV2CleanupError,
    CgroupV2Unavailable,
    _write,
)


class AttemptCgroupV2Tests(unittest.TestCase):
    def _delegated_root(self, root, enabled="cpu memory pids"):
        for name, value in (
            ("cgroup.controllers", "cpu memory pids"),
            ("cgroup.subtree_control", enabled),
        ):
            with open(os.path.join(root, name), "w") as stream:
                stream.write(value)
        return root

    def _remove_fake_cgroup_files(self, attempt):
        for name in os.listdir(attempt.path):
            os.remove(os.path.join(attempt.path, name))

    def _attempt(self, root):
        with mock.patch(
                "video_streaming.execution.cgroup_v2.os.path.exists",
                return_value=True):
            attempt = AttemptCgroupV2(
                root, cpu_max="50000 100000",
                memory_max=256 * 1024 * 1024,
                attempt_id="attempt-123",
            )
        for name, value in (
            ("cgroup.procs", ""),
            ("cgroup.events", "populated 0\nfrozen 0\n"),
            ("cgroup.kill", ""),
            ("cpu.stat", "usage_usec 1250\nuser_usec 1000\nsystem_usec 250\n"),
            ("memory.peak", "4096"),
            ("memory.events", "low 0\nhigh 0\nmax 1\noom 0\noom_kill 0\n"),
            ("pids.current", "0"),
            ("pids.events", "max 0\n"),
        ):
            with open(os.path.join(attempt.path, name), "w") as stream:
                stream.write(value)
        return attempt

    def test_fails_closed_when_required_controller_is_not_enabled(self):
        with tempfile.TemporaryDirectory() as root:
            self._delegated_root(root, enabled="cpu")
            with self.assertRaises(CgroupV2Unavailable):
                AttemptCgroupV2(root, "50000 100000", 1024)

    def test_applies_cpu_memory_and_pid_limits(self):
        with tempfile.TemporaryDirectory() as root:
            self._delegated_root(root)
            with mock.patch(
                    "video_streaming.execution.cgroup_v2.os.path.exists",
                    return_value=True):
                attempt = AttemptCgroupV2(root, "50000 100000", 1024)
            try:
                for name, expected in (
                    ("cpu.max", "50000 100000"),
                    ("memory.max", "1024"),
                    ("pids.max", "64"),
                ):
                    with open(os.path.join(attempt.path, name), "r") as stream:
                        self.assertEqual(stream.read(), expected)
                self.assertIn("pids.max", os.listdir(attempt.path))
            finally:
                self._remove_fake_cgroup_files(attempt)
                os.rmdir(attempt.path)

    def test_usage_exposes_attempt_wide_kernel_counters(self):
        with tempfile.TemporaryDirectory() as root:
            self._delegated_root(root)
            attempt = self._attempt(root)
            usage = attempt.usage()
            self.assertEqual(usage["cpu"]["usage_usec"], 1250)
            self.assertEqual(usage["memory_peak_bytes"], 4096)
            self.assertEqual(usage["memory_events"]["oom_kill"], 0)
            self.assertEqual(usage["pids_current"], 0)
            self.assertEqual(usage["pids_events"]["max"], 0)
            self._remove_fake_cgroup_files(attempt)
            os.rmdir(attempt.path)

    def test_cleanup_refuses_populated_attempt(self):
        with tempfile.TemporaryDirectory() as root:
            self._delegated_root(root)
            attempt = self._attempt(root)
            with mock.patch.object(attempt, "wait_empty", return_value=False):
                with self.assertRaises(CgroupV2CleanupError):
                    attempt.cleanup(timeout_seconds=0.01)
            self.assertTrue(os.path.isdir(attempt.path))
            self._remove_fake_cgroup_files(attempt)
            os.rmdir(attempt.path)

    def test_cleanup_only_removes_empty_attempt(self):
        with tempfile.TemporaryDirectory() as root:
            self._delegated_root(root)
            attempt = self._attempt(root)
            real_rmdir = os.rmdir

            def remove_fake_control_files_then_rmdir(path):
                self._remove_fake_cgroup_files(attempt)
                real_rmdir(path)

            with mock.patch.object(
                    attempt, "wait_empty", return_value=True), mock.patch(
                    "video_streaming.execution.cgroup_v2.os.rmdir",
                    side_effect=remove_fake_control_files_then_rmdir):
                attempt.cleanup()
            self.assertFalse(os.path.exists(attempt.path))
            self.assertTrue(attempt._closed)

    def test_spawn_does_not_pass_receipt_signing_seed_to_media_child(self):
        with tempfile.TemporaryDirectory() as root:
            self._delegated_root(root)
            attempt = self._attempt(root)
            attempt.helper_path = "/trusted/cgroup-exec"
            process = mock.Mock()
            with mock.patch.dict(
                    os.environ,
                    {"ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64": "secret-seed"}):
                with mock.patch(
                        "video_streaming.execution.cgroup_v2.os.path.isfile",
                        return_value=True), mock.patch(
                        "video_streaming.execution.cgroup_v2.os.access",
                        return_value=True), mock.patch(
                        "video_streaming.execution.cgroup_v2.os.open",
                        return_value=91), mock.patch(
                        "video_streaming.execution.cgroup_v2.os.close"), mock.patch(
                        "video_streaming.execution.cgroup_v2.shutil.which",
                        return_value="/usr/bin/ffmpeg"), mock.patch(
                        "video_streaming.execution.cgroup_v2.subprocess.Popen",
                        return_value=process) as popen:
                    attempt.spawn(["ffmpeg", "-version"])
            child_env = popen.call_args.kwargs["env"]
            self.assertNotIn(
                "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64", child_env
            )
            self.assertEqual(popen.call_args.kwargs["pass_fds"], (91,))
            self._remove_fake_cgroup_files(attempt)
            os.rmdir(attempt.path)

    def test_seal_prevents_new_process_admission(self):
        with tempfile.TemporaryDirectory() as root:
            self._delegated_root(root)
            attempt = self._attempt(root)
            attempt.seal()
            with open(os.path.join(attempt.path, "pids.max"), "r") as stream:
                self.assertEqual(stream.read(), "0")
            with self.assertRaises(CgroupV2CleanupError):
                attempt.spawn(["ffmpeg", "-version"])
            self._remove_fake_cgroup_files(attempt)
            os.rmdir(attempt.path)

    def test_failed_kill_write_does_not_claim_cgroup_kill(self):
        with tempfile.TemporaryDirectory() as root:
            self._delegated_root(root)
            attempt = self._attempt(root)
            original_write = _write

            def fail_only_kill(path, value):
                if path.endswith("cgroup.kill"):
                    raise OSError("cgroup.kill unavailable")
                return original_write(path, value)

            with mock.patch(
                    "video_streaming.execution.cgroup_v2._write",
                    side_effect=fail_only_kill):
                with self.assertRaises(OSError):
                    attempt.terminate()
            self.assertTrue(attempt._sealed)
            self.assertFalse(attempt._termination_requested)
            self._remove_fake_cgroup_files(attempt)
            os.rmdir(attempt.path)

if __name__ == "__main__":
    unittest.main()
