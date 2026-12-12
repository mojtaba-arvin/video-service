"""Integration contract tests for cgroup-aware process supervision."""
import subprocess
import sys
import unittest

from video_streaming.execution.cgroup_v2 import CgroupV2CleanupError
from video_streaming.execution.process_control import (
    ProcessTreeTerminationError,
    run_cancellable_process,
    run_streaming_process,
    terminate_process_tree,
)


class FakeAttemptCgroup:
    def __init__(self):
        self.spawn_calls = 0
        self.terminated = False
        self.usage_calls = 0

    def spawn(self, command, stdin, stdout, stderr, env=None):
        self.spawn_calls += 1
        process = subprocess.Popen(
            command, stdin=stdin, stdout=stdout, stderr=stderr,
            env=env, start_new_session=True, bufsize=0,
        )
        process._video_service_process_group = True
        process._video_service_cgroup = self
        return process

    def usage(self):
        self.usage_calls += 1
        raise AssertionError(
            "Attempt-wide cgroup counters must not enter per-process callbacks"
        )

    def terminate(self):
        self.terminated = True

    def wait_empty(self, timeout_seconds):
        return True


class FailingSealCgroup(FakeAttemptCgroup):
    def spawn(self, command, stdin, stdout, stderr, env=None):
        process = super().spawn(command, stdin, stdout, stderr, env=env)
        self.process = process
        return process

    def terminate(self):
        self.terminated = True
        self.process.kill()
        raise CgroupV2CleanupError("admission seal failed after cgroup.kill")


class CgroupProcessSupervisorTests(unittest.TestCase):
    def test_launcher_is_reaped_when_cgroup_seal_fails_after_kill(self):
        cgroup = FailingSealCgroup()
        process = cgroup.spawn(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        with self.assertRaises(ProcessTreeTerminationError):
            terminate_process_tree(process, grace_period=0.5)

        self.assertTrue(cgroup.terminated)
        self.assertIsNotNone(process.returncode)
        process.communicate()

    def test_cancellable_runner_launches_inside_attempt_cgroup(self):
        cgroup = FakeAttemptCgroup()
        samples = []
        run_cancellable_process(
            [sys.executable, "-c", "pass"],
            timeout_seconds=2,
            on_usage=samples.append,
            attempt_cgroup=cgroup,
        )
        self.assertEqual(cgroup.spawn_calls, 1)
        self.assertEqual(cgroup.usage_calls, 0)
        self.assertTrue(samples)
        self.assertTrue(samples[-1]["process_id"])
        self.assertEqual(samples[-1]["process_pid"] > 0, True)

    def test_streaming_runner_launches_inside_attempt_cgroup(self):
        cgroup = FakeAttemptCgroup()
        samples = []
        lines = []
        run_streaming_process(
            [sys.executable, "-c", "print('bounded')"],
            timeout_seconds=2,
            on_line=lambda line, process: lines.append(line),
            on_usage=samples.append,
            attempt_cgroup=cgroup,
        )
        self.assertEqual(cgroup.spawn_calls, 1)
        self.assertEqual(cgroup.usage_calls, 0)
        self.assertEqual(lines, ["bounded"])
        self.assertTrue(samples)
        self.assertTrue(samples[-1]["process_id"])
        self.assertEqual(samples[-1]["process_pid"] > 0, True)


if __name__ == "__main__":
    unittest.main()
