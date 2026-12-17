"""Small real-broker subset used by the automatic Docker Compose smoke gate.

The full durable Redis/Celery suite remains available in the manual full
acceptance workflow and runs in the main-branch VOD integration matrix.
"""
import unittest

from test_workflow_redis_celery import DurableWorkflowRedisCeleryTests


SMOKE_TEST_NAMES = (
    "test_relay_process_crash_after_real_broker_acceptance_republishes_same_task_id",
    "test_broker_connection_outage_retries_then_recovers_to_real_redis",
    "test_redelivery_recovers_an_expired_attempt_after_worker_loss",
)


def load_tests(loader, standard_tests, pattern):
    """Run only the two broker/lease contracts needed to validate Compose wiring."""
    return unittest.TestSuite(
        DurableWorkflowRedisCeleryTests(name)
        for name in SMOKE_TEST_NAMES
    )
