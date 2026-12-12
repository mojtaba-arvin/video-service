"""Guard the real Celery Beat -> recovery task -> cgroup supervisor path."""
from pathlib import Path
import shlex
import unittest


ROOT = Path(__file__).resolve().parents[2]


class SupervisorTaskWiringTests(unittest.TestCase):
    def test_recovery_task_is_periodic_and_cgroup_supervisor_is_opt_in(self):
        settings = (ROOT / "video-streaming/video_streaming/settings.py").read_text()
        tasks = (ROOT / "video-streaming/video_streaming/workflows/tasks.py").read_text()
        circus = (ROOT / ".docker-compose/video-streaming/circus/circus.ini").read_text()
        supervisor_daemon = (
            ROOT / "video-streaming/video_streaming/execution/supervisor_daemon.py"
        ).read_text()

        self.assertIn('"recover-expired-workflow-attempts"', settings)
        self.assertIn('"task": "video_streaming.workflows.recover_expired_attempts"', settings)
        self.assertIn('"schedule": 15.0', settings)
        self.assertIn('ATTEMPT_CGROUP_V2_ENABLED = env_config.get(', settings)
        self.assertIn('default=False, cast=bool', settings)

        self.assertIn('name="video_streaming.workflows.recover_expired_attempts"', tasks)
        self.assertNotIn('reconcile_orphaned_attempt_cgroups(', tasks)
        self.assertNotIn('"supervisor_termination": supervisor_result', tasks)
        self.assertIn('reconcile_orphaned_attempt_cgroups(', supervisor_daemon)
        self.assertIn('def run_forever(', supervisor_daemon)

        beat_section = circus.split("[watcher:celery-beat]", 1)[1].split("[env]", 1)[0]
        command_line = next(
            line.split("=", 1)[1].strip()
            for line in beat_section.splitlines()
            if line.strip().startswith("cmd")
        )
        argument_line = next(
            line.split("=", 1)[1].strip()
            for line in beat_section.splitlines()
            if line.strip().startswith("args")
        )
        self.assertTrue(command_line.endswith("celery"))
        self.assertNotIn("worker", command_line)
        beat_args = shlex.split(argument_line)
        self.assertIn("beat", beat_args)
        self.assertNotIn("worker", beat_args)
        beat_index = beat_args.index("beat")
        self.assertEqual(beat_args[beat_index + 1:beat_index + 3], ["-l", "info"])


if __name__ == "__main__":
    unittest.main()