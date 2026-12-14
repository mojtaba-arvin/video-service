"""Small real-broker subset used by the automatic Docker Compose smoke gate.

The full durable Redis/Celery suite remains available in the manual full
acceptance workflow and runs in the develop VOD integration matrix.
"""
import unittest

from test_workflow_redis_celery import DurableWorkflowRedisCeleryTests


SMOKE_TEST_NAMES = (
    "test_worker_executes_durable_dispatch_with_real_redis_and_postgres",
    "test_worker_reclaims_expired_dispatch_lease_after_process_crash",
)


def load_tests(loader, standard_tests, pattern):
    """Run only the two broker/lease contracts needed to validate Compose wiring."""
    return unittest.TestSuite(
        DurableWorkflowRedisCeleryTests(name)
        for name in SMOKE_TEST_NAMES
    )
