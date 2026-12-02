"""Attempt-scoped cgroup v2 lifecycle and process-launch context."""

from contextlib import contextmanager

logger = logging.getLogger(__name__)
from contextvars import ContextVar
import base64
import logging
import os

from video_streaming.execution.cgroup_v2 import (
    AttemptCgroupV2,
    CgroupV2CleanupError,
)

_CURRENT_ATTEMPT_CGROUP = ContextVar(
    "video_streaming_attempt_cgroup", default=None
)


def current_attempt_cgroup():
    """Return the cgroup owned by the current processing Attempt, if any."""
    return _CURRENT_ATTEMPT_CGROUP.get()


@contextmanager
def attempt_cgroup_scope(attempt_id, receipt_context=None, receipt_sink=None):
    """Own one cgroup for every FFmpeg/FFprobe child in a processing Attempt.

    The feature is opt-in. When enabled, missing delegation/controller support
    fails closed rather than silently running an unbounded process. All child
    processes are terminated and reaped before the cgroup directory is removed.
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
            # Missing/invalid receipt key material never frees capacity. The
            # repository keeps the existing RECONCILE_REQUIRED/manual path.
            key_id = os.environ.get("ATTEMPT_TERMINATION_RECEIPT_KEY_ID")
            private_key_b64 = os.environ.get(
                "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64"
            )
            receipt_persisted = receipt_context is None
            if (
                receipt_context is not None
                and callable(receipt_sink)
                and key_id
                and private_key_b64
            ):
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
                    # Preserve the empty cgroup directory. The periodic
                    # supervisor sweep can then authenticate and persist a
                    # replacement receipt after a transient worker-side DB
                    # failure; deleting the scope here would lose that proof.
                    logger.warning(
                        "attempt termination receipt persistence failed; "
                        "preserving cgroup for supervisor reconciliation (%s)",
                        type(exc).__name__,
                    )
                    receipt_persisted = False
            if receipt_persisted:
                cgroup.cleanup(
                    timeout_seconds=settings.ATTEMPT_CGROUP_V2_CLEANUP_TIMEOUT_SECONDS
                )
        finally:
            _CURRENT_ATTEMPT_CGROUP.reset(token)
