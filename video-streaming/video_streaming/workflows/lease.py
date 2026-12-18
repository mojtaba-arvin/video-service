"""Process-local heartbeat support for durable workflow attempt leases.

The raw lease capability must remain inside the worker process. This helper is
intentionally not serializable and never writes lease material to logs/events.
Long-running supervised operations call :meth:`on_usage` or
:meth:`on_progress`; state mutations call :meth:`assert_owned` immediately
before committing their result.
"""

import math
import threading
import time

from .domain import AttemptLeaseLost


class AttemptLeaseHeartbeat:
    """Renew one attempt lease from a worker-local progress callback."""

    __slots__ = (
        "_repository",
        "_job_id",
        "_stage_key",
        "_attempt_id",
        "_token",
        "_ttl_seconds",
        "_renew_interval",
        "_monotonic",
        "_last_renewed",
        "_lost",
        "_lock",
    )

    def __init__(
            self,
            repository,
            job_id,
            stage_key,
            attempt_id,
            lease_token,
            lease_ttl_seconds=60,
            renew_interval_seconds=None,
            monotonic=time.monotonic):
        if not lease_token or not isinstance(lease_token, str):
            raise ValueError("A process-local lease token is required")
        ttl = repository._validated_lease_ttl(lease_ttl_seconds)
        if isinstance(renew_interval_seconds, bool):
            raise ValueError("Heartbeat interval must be a numeric duration")
        interval = (
            float(renew_interval_seconds)
            if renew_interval_seconds is not None else ttl / 3.0
        )
        if not math.isfinite(interval) or interval <= 0 or interval >= ttl:
            raise ValueError(
                "Heartbeat interval must be positive and shorter than the lease TTL"
            )

        self._repository = repository
        self._job_id = job_id
        self._stage_key = stage_key
        self._attempt_id = attempt_id
        self._token = lease_token
        self._ttl_seconds = ttl
        self._renew_interval = interval
        self._monotonic = monotonic
        self._last_renewed = monotonic()
        self._lost = False
        self._lock = threading.Lock()

    def __reduce__(self):
        raise TypeError(
            "AttemptLeaseHeartbeat is process-local and cannot be serialized"
        )

    def __repr__(self):
        return (
            "AttemptLeaseHeartbeat(job_id={!r}, stage_key={!r}, "
            "attempt_id={!r}, token=<redacted>, lost={!r})"
        ).format(
            self._job_id, self._stage_key, self._attempt_id, self._lost
        )

    @property
    def lost(self):
        with self._lock:
            return self._lost

    def _renew(self):
        if self._lost:
            raise AttemptLeaseLost("Attempt lease is no longer owned")
        try:
            self._repository.renew_attempt_lease(
                self._job_id,
                self._stage_key,
                self._attempt_id,
                self._token,
                lease_ttl_seconds=self._ttl_seconds,
            )
        except Exception:
            # A failed renewal is fail-closed: the caller must stop the
            # supervised operation rather than continue with uncertain ownership.
            self._lost = True
            raise
        self._last_renewed = self._monotonic()
        return True

    def on_progress(self, *_args, **_kwargs):
        """Callback adapter for SDK/transfer progress callbacks."""
        with self._lock:
            if self._lost:
                raise AttemptLeaseLost("Attempt lease is no longer owned")
            if self._monotonic() - self._last_renewed >= self._renew_interval:
                return self._renew()
            return False

    def on_usage(self, _metrics):
        """Callback adapter for process-tree usage samples."""
        return self.on_progress()

    def assert_owned(self):
        """Force a DB renewal before a validation or state mutation boundary."""
        with self._lock:
            return self._renew()

class LegacyTaskExecutionHeartbeat:
    """Renew one process-local legacy Celery execution lease."""

    __slots__ = (
        "_repository",
        "_execution_id",
        "_token",
        "_ttl_seconds",
        "_renew_interval",
        "_monotonic",
        "_last_renewed",
        "_lost",
        "_lock",
        "_lifecycle_lock",
        "_renewal_stop",
        "_renewal_thread",
    )

    def __init__(
            self,
            repository,
            execution_id,
            lease_token,
            lease_ttl_seconds=300,
            renew_interval_seconds=None,
            monotonic=time.monotonic):
        if not lease_token or not isinstance(lease_token, str):
            raise ValueError("A process-local legacy execution token is required")
        try:
            ttl = int(lease_ttl_seconds)
        except (TypeError, ValueError):
            raise ValueError("Legacy execution lease TTL must be an integer")
        if not 10 <= ttl <= 3600:
            raise ValueError("Legacy execution lease TTL must be between 10 and 3600 seconds")
        if isinstance(renew_interval_seconds, bool):
            raise ValueError("Heartbeat interval must be a numeric duration")
        interval = (
            float(renew_interval_seconds)
            if renew_interval_seconds is not None else ttl / 3.0
        )
        if not math.isfinite(interval) or interval <= 0 or interval >= ttl:
            raise ValueError(
                "Heartbeat interval must be positive and shorter than the lease TTL"
            )

        self._repository = repository
        self._execution_id = str(execution_id)
        self._token = lease_token
        self._ttl_seconds = ttl
        self._renew_interval = interval
        self._monotonic = monotonic
        self._last_renewed = monotonic()
        self._lost = False
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._renewal_stop = None
        self._renewal_thread = None

    def __reduce__(self):
        raise TypeError(
            "LegacyTaskExecutionHeartbeat is process-local and cannot be serialized"
        )

    def __repr__(self):
        return (
            "LegacyTaskExecutionHeartbeat(execution_id={!r}, "
            "token=<redacted>, lost={!r})"
        ).format(self._execution_id, self._lost)

    @property
    def lost(self):
        with self._lock:
            return self._lost

    def _renew(self):
        if self._lost:
            raise AttemptLeaseLost(
                "Legacy task execution lease is no longer owned"
            )
        try:
            self._repository.renew_legacy_task_execution(
                self._execution_id,
                self._token,
                lease_ttl_seconds=self._ttl_seconds,
            )
        except Exception as exc:
            self._lost = True
            raise AttemptLeaseLost(
                "Legacy task execution lease renewal failed"
            ) from exc
        self._last_renewed = self._monotonic()
        return True

    def on_progress(self, *_args, **_kwargs):
        """Callback adapter for S3 transfer progress."""
        with self._lock:
            if self._lost:
                raise AttemptLeaseLost(
                    "Legacy task execution lease is no longer owned"
                )
            if self._monotonic() - self._last_renewed >= self._renew_interval:
                return self._renew()
            return False

    def assert_owned(self):
        """Renew immediately before a durable handoff or terminal mutation."""
        with self._lock:
            return self._renew()

    def start_background_renewal(self):
        """Keep the lease alive while a task reads or processes its input."""
        with self._lifecycle_lock:
            if self._renewal_thread is not None and self._renewal_thread.is_alive():
                return False
            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._renew_in_background,
                args=(stop_event,),
                name="legacy-task-lease-{}".format(self._execution_id[:8]),
                daemon=True,
            )
            self._renewal_stop = stop_event
            self._renewal_thread = thread
            thread.start()
        return True

    def _renew_in_background(self, stop_event):
        while not stop_event.wait(self._renew_interval):
            try:
                self.assert_owned()
            except AttemptLeaseLost:
                return

    def stop_background_renewal(self):
        """Stop the worker-local renewer after durable finalization."""
        with self._lifecycle_lock:
            stop_event = self._renewal_stop
            thread = self._renewal_thread
            if stop_event is not None:
                stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, min(5.0, self._renew_interval)))
        with self._lifecycle_lock:
            if (
                    self._renewal_thread is thread
                    and (thread is None or not thread.is_alive())):
                self._renewal_stop = None
                self._renewal_thread = None

