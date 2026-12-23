"""Vendor-neutral workflow state primitives.

Celery task IDs are execution references only. Job, workflow, stage, attempt and
artifact identities live in the relational store and remain valid when the
execution backend changes.
"""

from enum import Enum


class JobState(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    FINISHED = "FINISHED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class WorkflowState(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    FINISHED = "FINISHED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class StageState(str, Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    VALIDATED = "VALIDATED"
    PUBLISHING = "PUBLISHING"
    RETRY_WAIT = "RETRY_WAIT"
    FINISHED = "FINISHED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class AttemptState(str, Enum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    RETRYABLE = "RETRYABLE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


ALLOWED_STAGE_TRANSITIONS = {
    StageState.PENDING: {
        StageState.PROCESSING, StageState.FAILED, StageState.CANCELLED,
    },
    StageState.PROCESSING: {
        StageState.VALIDATED, StageState.RETRY_WAIT,
        StageState.FAILED, StageState.CANCELLED,
    },
    StageState.VALIDATED: {
        StageState.PUBLISHING, StageState.RETRY_WAIT,
        StageState.FAILED, StageState.CANCELLED,
    },
    StageState.PUBLISHING: {
        StageState.FINISHED, StageState.RETRY_WAIT,
        StageState.FAILED, StageState.CANCELLED,
    },
    StageState.RETRY_WAIT: {
        StageState.PROCESSING, StageState.VALIDATED,
        StageState.FAILED, StageState.CANCELLED,
    },
    StageState.FINISHED: set(),
    StageState.FAILED: set(),
    StageState.CANCELLED: set(),
}


class InvalidStateTransition(RuntimeError):
    """Raised when a workflow stage attempts a forbidden transition."""


class ProviderAdmissionCapacityExceeded(RuntimeError):
    """The provider-wide active Job bound has been reached."""


class CapacityUnavailable(InvalidStateTransition):
    """Durable Attempt admission is temporarily blocked by capacity policy."""

    def __init__(
            self, reason_codes, retry_after_seconds=15,
            stage_version=None, admission_window_marker=None):
        self.reason_codes = tuple(reason_codes or ("CAPACITY_UNAVAILABLE",))
        if (
                isinstance(retry_after_seconds, bool)
                or not isinstance(retry_after_seconds, int)
                or not 1 <= retry_after_seconds <= 300):
            raise ValueError("capacity retry delay must be between 1 and 300 seconds")
        self.retry_after_seconds = retry_after_seconds
        self.stage_version = stage_version
        self.admission_window_marker = admission_window_marker
        super().__init__(
            "capacity admission deferred: {}".format(",".join(self.reason_codes))
        )


class IdempotencyConflict(RuntimeError):
    """Raised when one idempotency key is reused for a different request."""


class StageAlreadyRunning(RuntimeError):
    """Raised when another execution attempt currently owns a workflow stage."""


class AttemptLeaseLost(RuntimeError):
    """Raised when a worker no longer owns a live durable attempt lease."""


class TenantQuotaPolicyMissing(RuntimeError):
    """Admission is enabled but the authenticated tenant has no policy."""


class TenantQuotaExceeded(RuntimeError):
    """The authenticated tenant has reached its active Job limit."""


class TenantSubmissionRateExceeded(TenantQuotaExceeded):
    """The tenant's rolling submission window is full and can be retried later."""
