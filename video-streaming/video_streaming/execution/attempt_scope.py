"""Attempt-scoped cgroup v2 lifecycle and process-launch context."""

import base64
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar

from video_streaming.execution.cgroup_v2 import (
    AttemptCgroupV2,
    CgroupV2CleanupError,
)

logger = logging.getLogger(__name__)


_CURRENT_ATTEMPT_CGROUP = ContextVar(
    "video_streaming_attempt_cgroup", default=None
)


def current_attempt_cgroup():
    """Return the cgroup owned by the current processing Attempt, if any."""
    return _CURRENT_ATTEMPT_CGROUP.get()


@contextmanager
def attempt_cgroup_scope(attempt_id, receipt_context=None, receipt_sink=None):
    """Own one cgroup and retain it until termination evidence is durable.

    The feature is opt-in. When a receipt context is supplied, cleanup is
    deferred unless a signed receipt is successfully persisted. The independent
    host supervisor can then inspect the still-present empty cgroup after a
    transient worker-side database failure.
    """
    # Import settings only when a task explicitly enters the opt-in scope.
    # Process supervisors are also used by isolated FFmpeg helpers that do not
    # have a project .env file loaded.
    from video_streaming import settings

    if not settings.ATTEMPT_CGROUP_V2_ENABLED:
        yield None
        return

    cgroup = AttemptCgroupV2(
        delegated_root=settings.ATTEMPT_CGROUP_V2_ROOT,
        cpu_max=settings.ATTEMPT_CGROUP_V2_CPU_MAX,
        memory_max=settings.ATTEMPT_CGROUP_V2_MEMORY_MAX_BYTES,
        pids_max=settings.ATTEMPT_CGROUP_V2_PIDS_MAX,
        helper_path=settings.ATTEMPT_CGROUP_V2_EXECUTABLE,
        attempt_id=attempt_id,
    )
    token = _CURRENT_ATTEMPT_CGROUP.set(cgroup)
    try:
        yield cgroup
    finally:
        try:
            if not cgroup.wait_empty(0.05):
                cgroup.terminate()
                if not cgroup.wait_empty(
                        settings.ATTEMPT_CGROUP_V2_CLEANUP_TIMEOUT_SECONDS):
                    raise CgroupV2CleanupError(
                        "Attempt cgroup remained populated after termination"
                    )
            receipt_persisted = receipt_context is None
            key_id = os.environ.get("ATTEMPT_TERMINATION_RECEIPT_KEY_ID")
            private_key_b64 = os.environ.get(
                "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64"
            )
            if (
                    receipt_context is not None
                    and callable(receipt_sink)
                    and key_id
                    and private_key_b64):
                try:
                    from video_streaming.execution.termination_receipts import (
                        sign_termination_receipt,
                    )
                    private_key = base64.b64decode(
                        private_key_b64, validate=True
                    )
                    payload = cgroup.termination_receipt_payload(
                        receipt_context
                    )
                    receipt_sink(sign_termination_receipt(
                        payload, key_id, private_key
                    ))
                    receipt_persisted = True
                except Exception as exc:
                    logger.warning(
                        "attempt termination receipt persistence failed; "
                        "preserving cgroup for supervisor reconciliation (%s)",
                        type(exc).__name__,
                    )
                    receipt_persisted = False
            elif receipt_context is not None:
                logger.warning(
                    "attempt termination receipt signing is not configured; "
                    "preserving cgroup for supervisor reconciliation"
                )
            if not receipt_persisted:
                raise CgroupV2CleanupError(
                    "Attempt termination evidence is not durable; "
                    "cgroup cleanup is pending supervisor reconciliation"
                )
            if receipt_persisted:
                cgroup.cleanup(
                    timeout_seconds=settings.ATTEMPT_CGROUP_V2_CLEANUP_TIMEOUT_SECONDS
                )
        finally:
            _CURRENT_ATTEMPT_CGROUP.reset(token)
