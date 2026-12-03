"""Guard the real Celery Beat -> recovery task -> cgroup supervisor path."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]


class SupervisorTaskWiringTests(unittest.TestCase):
    def test_recovery_task_is_periodic_and_cgroup_supervisor_is_opt_in(self):
        settings = (ROOT / "video-streaming/video_streaming/settings.py").read_text()
        tasks = (ROOT / "video-streaming/video_streaming/workflows/tasks.py").read_text()
        circus = (ROOT / ".docker-compose/video-streaming/circus/circus.ini").read_text()

        self.assertIn('"recover-expired-workflow-attempts"', settings)
        self.assertIn('"task": "video_streaming.workflows.recover_expired_attempts"', settings)
        self.assertIn('"schedule": 15.0', settings)
        self.assertIn('ATTEMPT_CGROUP_V2_ENABLED = env_config.get(', settings)
        self.assertIn('default=False, cast=bool', settings)

        self.assertIn('name="video_streaming.workflows.recover_expired_attempts"', tasks)
        self.assertIn('if settings.ATTEMPT_CGROUP_V2_ENABLED:', tasks)
        self.assertIn('reconcile_orphaned_attempt_cgroups(', tasks)
        self.assertIn('"supervisor_termination": supervisor_result', tasks)

        self.assertIn('[watcher:celery-beat]', circus)
        self.assertIn('celery', circus)
        self.assertIn('beat', circus)


if __name__ == "__main__":
    unittest.main()