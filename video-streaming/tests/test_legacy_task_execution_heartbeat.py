"""Tests for process-local legacy execution lease renewal."""
import threading
import time
import unittest

from video_streaming.workflows.domain import AttemptLeaseLost
from video_streaming.workflows.lease import LegacyTaskExecutionHeartbeat


class FakeClock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class FakeRepository:
    def __init__(self):
        self.renewals = []
        self.failure = None
        self.renewed_event = threading.Event()

    def renew_legacy_task_execution(
            self, execution_id, lease_token, lease_ttl_seconds=300):
        if self.failure:
            raise self.failure
        self.renewals.append((execution_id, lease_token, lease_ttl_seconds))
        self.renewed_event.set()
        return True


class LegacyTaskExecutionHeartbeatTests(unittest.TestCase):
    def test_progress_renews_only_after_the_interval(self):
        repository = FakeRepository()
        clock = FakeClock()
        heartbeat = LegacyTaskExecutionHeartbeat(
            repository,
            "execution-1",
            "secret-token",
            lease_ttl_seconds=60,
            renew_interval_seconds=20,
            monotonic=clock,
        )

        self.assertFalse(heartbeat.on_progress(1024))
        clock.advance(19)
        self.assertFalse(heartbeat.on_progress(2048))
        clock.advance(1)
        self.assertTrue(heartbeat.on_progress(3072))
        self.assertEqual(
            repository.renewals,
            [("execution-1", "secret-token", 60)],
        )

    def test_assert_owned_forces_a_renewal(self):
        repository = FakeRepository()
        heartbeat = LegacyTaskExecutionHeartbeat(
            repository, "execution-2", "secret-token"
        )

        self.assertTrue(heartbeat.assert_owned())
        self.assertEqual(len(repository.renewals), 1)

    def test_failed_renewal_fences_future_progress(self):
        repository = FakeRepository()
        repository.failure = RuntimeError("database unavailable")
        heartbeat = LegacyTaskExecutionHeartbeat(
            repository, "execution-3", "secret-token"
        )

        with self.assertRaises(AttemptLeaseLost):
            heartbeat.assert_owned()
        self.assertTrue(heartbeat.lost)
        with self.assertRaises(AttemptLeaseLost):
            heartbeat.on_progress()

    def test_background_renewal_runs_without_progress_and_stops_cleanly(self):
        repository = FakeRepository()
        heartbeat = LegacyTaskExecutionHeartbeat(
            repository,
            "execution-background",
            "secret-token",
            lease_ttl_seconds=10,
            renew_interval_seconds=0.01,
        )

        heartbeat.start_background_renewal()
        self.assertTrue(repository.renewed_event.wait(timeout=1))
        heartbeat.stop_background_renewal()

        self.assertTrue(repository.renewals)
        renewals_after_stop = len(repository.renewals)
        time.sleep(0.05)
        self.assertEqual(len(repository.renewals), renewals_after_stop)

    def test_heartbeat_cannot_be_serialized(self):
        heartbeat = LegacyTaskExecutionHeartbeat(
            FakeRepository(), "execution-4", "secret-token"
        )
        with self.assertRaises(TypeError):
            heartbeat.__reduce__()

    def test_invalid_ttl_and_interval_are_rejected(self):
        with self.assertRaises(ValueError):
            LegacyTaskExecutionHeartbeat(
                FakeRepository(), "execution-5", "secret-token",
                lease_ttl_seconds=5,
            )
        with self.assertRaises(ValueError):
            LegacyTaskExecutionHeartbeat(
                FakeRepository(), "execution-6", "secret-token",
                lease_ttl_seconds=60,
                renew_interval_seconds=60,
            )


if __name__ == "__main__":
    unittest.main()
