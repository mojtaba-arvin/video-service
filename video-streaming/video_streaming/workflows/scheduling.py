"""Deterministic, explainable workload admission and capacity selection.

This module is a provider-neutral policy core. It does not provision workers,
reserve database capacity, or claim that measured economics exist. Callers must
supply an authoritative tenant usage/budget snapshot and measured pool
observations. Missing measurements remain unknown; they are never treated as
zero. Production dispatch must pair this policy with an atomic reservation.
"""

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from enum import Enum
from math import isfinite
from typing import Optional, Tuple

from .workload import WorkloadClass


class CapacityKind(str, Enum):
    CPU = "cpu"
    GPU = "gpu"
    SPOT = "spot"


class AdmissionStatus(str, Enum):
    ADMITTED = "admitted"
    DEFERRED = "deferred"
    REJECTED_BUDGET = "rejected_budget"
    REJECTED_TENANT_CONCURRENCY = "rejected_tenant_concurrency"
    REJECTED_CPU_CAPACITY = "rejected_cpu_capacity"
    NO_COMPATIBLE_CAPACITY = "no_compatible_capacity"


def _aware(value, name):
    if value is not None and (
            not isinstance(value, datetime)
            or value.tzinfo is None or value.utcoffset() is None):
        raise ValueError("{} must be timezone-aware".format(name))


def _positive_int(value, name, allow_zero=False):
    minimum = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError("{} must be an integer >= {}".format(name, minimum))


def _decimal(value, name):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as err:
        raise ValueError("{} must be a finite decimal".format(name)) from err
    if not result.is_finite() or result < 0:
        raise ValueError("{} must be a finite non-negative decimal".format(name))
    return result


@dataclass(frozen=True)
class WorkloadRequirements:
    workload_class: str
    cpu_units: int = 1
    memory_bytes: Optional[int] = None
    disk_bytes: Optional[int] = None
    capabilities: frozenset = field(default_factory=frozenset)
    gpu_required: bool = False
    locality: Optional[str] = None
    privacy_level: str = "standard"
    enqueued_at: Optional[datetime] = None
    deadline_at: Optional[datetime] = None
    expected_runtime_seconds: Optional[float] = None
    max_cost: Optional[Decimal] = None
    cost_currency: str = "USD"

    def __post_init__(self):
        allowed_classes = {item.value for item in WorkloadClass}
        if self.workload_class not in allowed_classes:
            raise ValueError("workload_class is not a registered workload class")
        _positive_int(self.cpu_units, "cpu_units")
        for name in ("memory_bytes", "disk_bytes"):
            value = getattr(self, name)
            if value is not None:
                _positive_int(value, name, allow_zero=True)
        if not isinstance(self.capabilities, (set, frozenset)):
            raise TypeError("capabilities must be a set")
        if not isinstance(self.gpu_required, bool):
            raise TypeError("gpu_required must be a boolean")
        if not isinstance(self.privacy_level, str) or not self.privacy_level.strip():
            raise ValueError("privacy_level is required")
        _aware(self.enqueued_at, "enqueued_at")
        _aware(self.deadline_at, "deadline_at")
        if self.expected_runtime_seconds is not None and (
                isinstance(self.expected_runtime_seconds, bool)
                or not isfinite(float(self.expected_runtime_seconds))
                or self.expected_runtime_seconds <= 0):
            raise ValueError("expected_runtime_seconds must be finite and positive")
        if self.max_cost is not None:
            object.__setattr__(self, "max_cost", _decimal(self.max_cost, "max_cost"))
        if not isinstance(self.cost_currency, str) or len(self.cost_currency) != 3:
            raise ValueError("cost_currency must be a three-letter code")


@dataclass(frozen=True)
class PoolEconomics:
    """Measured cohort results; hourly instance price is deliberately absent."""

    cost_per_successful_output: Decimal
    p50_latency_seconds: float
    p95_latency_seconds: float
    successful_outputs: int
    corpus_id: str
    measured_at: datetime
    currency: str = "USD"

    def __post_init__(self):
        object.__setattr__(
            self, "cost_per_successful_output",
            _decimal(self.cost_per_successful_output, "cost_per_successful_output"),
        )
        _positive_int(self.successful_outputs, "successful_outputs")
        if (
                not isfinite(float(self.p50_latency_seconds))
                or not isfinite(float(self.p95_latency_seconds))
                or self.p50_latency_seconds < 0
                or self.p95_latency_seconds < self.p50_latency_seconds):
            raise ValueError("latency percentiles must be finite, non-negative and ordered")
        if not isinstance(self.corpus_id, str) or not self.corpus_id.strip():
            raise ValueError("corpus_id is required for measured economics")
        _aware(self.measured_at, "measured_at")
        if not isinstance(self.currency, str) or len(self.currency) != 3:
            raise ValueError("currency must be a three-letter code")


@dataclass(frozen=True)
class CapacityPool:
    pool_id: str
    kind: CapacityKind
    workload_classes: frozenset
    capabilities: frozenset
    locality: str
    privacy_levels: frozenset
    cpu_capacity_units: int
    available_cpu_units: int
    memory_bytes: Optional[int] = None
    disk_bytes: Optional[int] = None
    startup_delay_seconds: float = 0.0
    economics: Optional[PoolEconomics] = None
    adapter_enabled: bool = False
    recovery_contract_verified: bool = False
    supports_idempotency: bool = False
    supports_checkpoints: bool = False
    supports_recovery: bool = False

    def __post_init__(self):
        if not isinstance(self.pool_id, str) or not self.pool_id.strip():
            raise ValueError("pool_id is required")
        if not isinstance(self.kind, CapacityKind):
            object.__setattr__(self, "kind", CapacityKind(self.kind))
        _positive_int(self.cpu_capacity_units, "cpu_capacity_units")
        _positive_int(self.available_cpu_units, "available_cpu_units", allow_zero=True)
        if self.available_cpu_units > self.cpu_capacity_units:
            raise ValueError("available_cpu_units cannot exceed pool capacity")
        for name in ("memory_bytes", "disk_bytes"):
            value = getattr(self, name)
            if value is not None:
                _positive_int(value, name, allow_zero=True)
        if (
                not isfinite(float(self.startup_delay_seconds))
                or self.startup_delay_seconds < 0):
            raise ValueError("startup_delay_seconds must be finite and non-negative")
        if not isinstance(self.workload_classes, (set, frozenset)):
            raise TypeError("workload_classes must be a set")
        if not isinstance(self.capabilities, (set, frozenset)):
            raise TypeError("capabilities must be a set")
        if not isinstance(self.privacy_levels, (set, frozenset)):
            raise TypeError("privacy_levels must be a set")


@dataclass(frozen=True)
class TenantConcurrencyBudget:
    max_concurrent_attempts: int
    max_cpu_units: int

    def __post_init__(self):
        _positive_int(
            self.max_concurrent_attempts, "max_concurrent_attempts",
            allow_zero=True,
        )
        _positive_int(self.max_cpu_units, "max_cpu_units", allow_zero=True)


@dataclass(frozen=True)
class TenantConcurrencyUsage:
    active_attempts: int = 0
    reserved_cpu_units: int = 0

    def __post_init__(self):
        _positive_int(self.active_attempts, "active_attempts", allow_zero=True)
        _positive_int(self.reserved_cpu_units, "reserved_cpu_units", allow_zero=True)


@dataclass(frozen=True)
class SchedulingDecision:
    status: AdmissionStatus
    pool_id: Optional[str]
    reason_codes: Tuple[str, ...]
    queue_age_seconds: Optional[float] = None
    estimated_cost_per_successful_output: Optional[Decimal] = None
    expected_finish_at: Optional[datetime] = None


def _pool_compatibility_reasons(requirements, pool):
    reasons = []
    if requirements.workload_class not in pool.workload_classes:
        reasons.append("WORKLOAD_CLASS_UNSUPPORTED")
    if not requirements.capabilities.issubset(pool.capabilities):
        reasons.append("CAPABILITY_MISMATCH")
    if requirements.locality and pool.locality != requirements.locality:
        reasons.append("LOCALITY_MISMATCH")
    if requirements.privacy_level not in pool.privacy_levels:
        reasons.append("PRIVACY_POLICY_MISMATCH")
    if requirements.memory_bytes is not None and (
            pool.memory_bytes is None or pool.memory_bytes < requirements.memory_bytes):
        reasons.append("MEMORY_CAPACITY_INSUFFICIENT")
    if requirements.disk_bytes is not None and (
            pool.disk_bytes is None or pool.disk_bytes < requirements.disk_bytes):
        reasons.append("DISK_CAPACITY_INSUFFICIENT")
    if pool.available_cpu_units < requirements.cpu_units:
        reasons.append("POOL_CPU_CAPACITY_EXHAUSTED")

    if not pool.adapter_enabled:
        reasons.append("PROVIDER_ADAPTER_DISABLED")
    if requirements.gpu_required and (
            pool.kind == CapacityKind.CPU or "gpu" not in pool.capabilities):
        reasons.append("GPU_REQUIRED")
    if pool.kind == CapacityKind.GPU and not requirements.gpu_required:
        reasons.append("CPU_ONLY_WORKLOAD")
    if pool.kind in (CapacityKind.GPU, CapacityKind.SPOT):
        if not pool.adapter_enabled:
            reasons.append("PROVIDER_ADAPTER_DISABLED")
        if not pool.recovery_contract_verified:
            reasons.append("RECOVERY_CONTRACT_UNVERIFIED")
        if not (
                pool.supports_idempotency
                and pool.supports_checkpoints
                and pool.supports_recovery):
            reasons.append("INTERRUPTION_GUARANTEES_INCOMPLETE")
    return reasons


def _utc(value):
    return value.astimezone(timezone.utc) if value is not None else None


def _queue_age(requirements, now):
    enqueued_at = _utc(requirements.enqueued_at)
    if enqueued_at is None:
        return None
    return max(0.0, (now - enqueued_at).total_seconds())


def _finish_time(requirements, pool, now):
    if pool.economics is not None:
        runtime = pool.economics.p95_latency_seconds
    else:
        runtime = requirements.expected_runtime_seconds
    if runtime is None:
        return None
    return now + timedelta(seconds=pool.startup_delay_seconds + runtime)


def select_capacity(
        requirements, pools, tenant_budget, tenant_usage,
        global_available_cpu_units, now=None):
    """Select a compatible pool and return a bounded, auditable explanation.

    The default safe path is CPU-only. GPU and Spot pools require an explicitly
    enabled adapter plus verified idempotency, checkpoint and recovery support.
    A hard cost budget cannot be evaluated from hourly price or missing data.
    """
    now = now or datetime.now(timezone.utc)
    _aware(now, "now")
    now = _utc(now)
    _positive_int(global_available_cpu_units, "global_available_cpu_units", allow_zero=True)
    age = _queue_age(requirements, now)

    if tenant_usage.active_attempts >= tenant_budget.max_concurrent_attempts:
        return SchedulingDecision(
            AdmissionStatus.REJECTED_TENANT_CONCURRENCY, None,
            ("TENANT_CONCURRENCY_LIMIT",), age,
        )
    if tenant_usage.reserved_cpu_units + requirements.cpu_units > tenant_budget.max_cpu_units:
        return SchedulingDecision(
            AdmissionStatus.REJECTED_CPU_CAPACITY, None,
            ("TENANT_CPU_BUDGET_EXHAUSTED",), age,
        )
    compatible_pool_capacities = [
        pool.cpu_capacity_units
        for pool in pools
        if not [
            reason for reason in _pool_compatibility_reasons(requirements, pool)
            if reason != "POOL_CPU_CAPACITY_EXHAUSTED"
        ]
    ]
    if (
            compatible_pool_capacities
            and requirements.cpu_units > max(compatible_pool_capacities)):
        return SchedulingDecision(
            AdmissionStatus.NO_COMPATIBLE_CAPACITY,
            None,
            ("CPU_DEMAND_EXCEEDS_POOL_CAPACITY",),
            age,
        )
    if requirements.cpu_units > global_available_cpu_units:
        return SchedulingDecision(
            AdmissionStatus.DEFERRED, None, ("GLOBAL_CPU_CAPACITY_EXHAUSTED",), age,
        )

    compatible = []
    rejected_reasons = set()
    compatible_cpu_exhausted = False
    for pool in pools:
        reasons = _pool_compatibility_reasons(requirements, pool)
        cpu_exhausted = "POOL_CPU_CAPACITY_EXHAUSTED" in reasons
        non_capacity_reasons = [
            reason for reason in reasons
            if reason != "POOL_CPU_CAPACITY_EXHAUSTED"
        ]
        if non_capacity_reasons:
            rejected_reasons.update(reasons)
            continue
        economics = pool.economics
        if economics is not None and economics.currency != requirements.cost_currency:
            rejected_reasons.add("COST_ESTIMATE_UNAVAILABLE")
            continue
        if requirements.max_cost is not None:
            if economics is None:
                rejected_reasons.add("COST_ESTIMATE_UNAVAILABLE")
                continue
            if economics.cost_per_successful_output > requirements.max_cost:
                rejected_reasons.add("COST_BUDGET_EXCEEDED")
                continue
        finish_at = _finish_time(requirements, pool, now)
        if requirements.deadline_at is not None:
            if finish_at is None:
                rejected_reasons.add("DEADLINE_ESTIMATE_UNAVAILABLE")
                continue
            if finish_at > _utc(requirements.deadline_at):
                rejected_reasons.add("DEADLINE_AT_RISK")
                continue
        if cpu_exhausted:
            # Defer only pools that satisfy every non-capacity constraint.
            rejected_reasons.add("POOL_CPU_CAPACITY_EXHAUSTED")
            compatible_cpu_exhausted = True
            continue
        economics = pool.economics
        cost = (
            economics.cost_per_successful_output
            if economics is not None else None
        )
        compatible.append((
            cost is None, cost if cost is not None else Decimal("0"),
            finish_at or datetime.max.replace(tzinfo=timezone.utc),
            pool.startup_delay_seconds, pool.pool_id, pool, finish_at,
        ))

    if not compatible:
        if compatible_cpu_exhausted or "GLOBAL_CPU_CAPACITY_EXHAUSTED" in rejected_reasons:
            status = AdmissionStatus.DEFERRED
        elif "COST_BUDGET_EXCEEDED" in rejected_reasons:
            status = AdmissionStatus.REJECTED_BUDGET
        elif "DEADLINE_AT_RISK" in rejected_reasons or "COST_ESTIMATE_UNAVAILABLE" in rejected_reasons or "DEADLINE_ESTIMATE_UNAVAILABLE" in rejected_reasons:
            status = AdmissionStatus.DEFERRED
        else:
            status = AdmissionStatus.NO_COMPATIBLE_CAPACITY
        return SchedulingDecision(
            status, None, tuple(sorted(rejected_reasons or {"NO_COMPATIBLE_POOL"})), age,
        )

    compatible.sort(key=lambda item: item[:5])
    _, _, _, _, _, selected, finish_at = compatible[0]
    reasons = ["COMPATIBLE_CPU_CAPACITY"]
    if selected.economics is None:
        reasons.append("SAFE_FALLBACK_UNMEASURED_ECONOMICS")
    else:
        reasons.append("MEASURED_COST_PER_SUCCESSFUL_OUTPUT")
    if age is not None:
        reasons.append("QUEUE_AGE_CONSIDERED")
    if requirements.deadline_at is not None:
        reasons.append("DEADLINE_FEASIBLE")
    if requirements.locality:
        reasons.append("LOCALITY_MATCHED")
    reasons.append("PRIVACY_POLICY_MATCHED")
    return SchedulingDecision(
        AdmissionStatus.ADMITTED,
        selected.pool_id,
        tuple(reasons),
        age,
        selected.economics.cost_per_successful_output if selected.economics else None,
        finish_at,
    )


def fair_queue_order(requests, tenant_priority=None):
    """Return priority-aware tenant-round-robin order.

    Each item must expose tenant_id, enqueued_at and optional deadline_at.
    Configured tenant priorities determine the rotation order; unlisted tenants
    use the fallback priority after configured tenants. Among tenants with equal
    priority, the oldest tenant head starts the rotation. One item per tenant is
    emitted per round so a burst from one tenant cannot occupy the dispatch list.
    """
    grouped = {}
    seen_job_ids = set()
    for request in requests:
        tenant = getattr(request, "tenant_id", None)
        enqueued = getattr(request, "enqueued_at", None)
        deadline = getattr(request, "deadline_at", None)
        if not isinstance(tenant, str) or not tenant.strip():
            raise ValueError("every queued request requires tenant_id")
        job_id = getattr(request, "job_id", None)
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("every queued request requires job_id")
        if job_id in seen_job_ids:
            raise ValueError("duplicate queued job identity")
        seen_job_ids.add(job_id)
        _aware(enqueued, "enqueued_at")
        _aware(deadline, "deadline_at")
        if enqueued is None:
            raise ValueError("every queued request requires enqueued_at")
        grouped.setdefault(tenant, []).append(request)

    for tenant in grouped:
        grouped[tenant].sort(key=lambda item: (
            _utc(getattr(item, "deadline_at", None))
            or datetime.max.replace(tzinfo=timezone.utc),
            _utc(item.enqueued_at),
            getattr(item, "job_id", ""),
        ))
        grouped[tenant] = deque(grouped[tenant])
    priority = tenant_priority or {}
    tenant_order = sorted(
        grouped,
        key=lambda tenant: (
            tenant not in priority,
            priority.get(tenant, 0),
            _utc(grouped[tenant][0].enqueued_at),
            tenant,
        ),
    )
    ordered = []
    while tenant_order:
        next_round = []
        for tenant in tenant_order:
            ordered.append(grouped[tenant].popleft())
            if grouped[tenant]:
                next_round.append(tenant)
        tenant_order = next_round
    return ordered



@dataclass(frozen=True)
class _FairUploadQueueCandidate:
    job_id: str
    tenant_id: str
    enqueued_at: datetime
    deadline_at: Optional[datetime] = None


def fair_upload_admission_order(requests, tenant_cursor_order):
    """Order durable upload requests using the shared tenant-round-robin policy.

    tenant_cursor_order is the bounded set of tenant keys already locked by
    the scheduler, ordered by oldest admission cursor first. Request IDs are
    used as the unique scheduler identity because one Job may own many chunks.
    """
    if not isinstance(tenant_cursor_order, (list, tuple)):
        raise TypeError("tenant_cursor_order must be a list or tuple")
    if len(set(tenant_cursor_order)) != len(tenant_cursor_order):
        raise ValueError("tenant_cursor_order must not contain duplicates")
    priority = {}
    for index, tenant_key in enumerate(tenant_cursor_order):
        if not isinstance(tenant_key, str) or not tenant_key.strip():
            raise ValueError("tenant cursor keys must be non-empty strings")
        priority[tenant_key] = index

    by_request_id = {}
    candidates = []
    def persisted_utc(value):
        # SQLite drops timezone metadata for DateTime(timezone=True) columns.
        # These values are persisted UTC instants; restore UTC explicitly before
        # passing them through the shared scheduler's strict aware-datetime API.
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc) if isinstance(value, datetime) else value

    for request in requests:
        request_id = getattr(request, "id", None)
        tenant_key = getattr(request, "tenant_key", None)
        enqueued_at = persisted_utc(getattr(request, "created_at", None))
        deadline_at = persisted_utc(getattr(request, "deadline_at", None))
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("every upload request requires a unique id")
        if request_id in by_request_id:
            raise ValueError("duplicate upload admission request identity")
        by_request_id[request_id] = request
        candidates.append(_FairUploadQueueCandidate(
            job_id=request_id,
            tenant_id=tenant_key,
            enqueued_at=enqueued_at,
            deadline_at=deadline_at,
        ))

    ordered = fair_queue_order(candidates, tenant_priority=priority)
    return [by_request_id[item.job_id] for item in ordered]



def _nearest_rank(values, percentile):
    if not values:
        return None
    ordered = sorted(values)
    fraction = Fraction(str(percentile))
    target_rank = max(
        1,
        (
            fraction.numerator * len(ordered)
            + fraction.denominator - 1
        ) // fraction.denominator,
    )
    return ordered[target_rank - 1]


def _weighted_nearest_rank(value_counts, percentile):
    """Compute nearest-rank percentiles without expanding weighted samples."""
    if not value_counts:
        return None
    ordered = sorted(value_counts, key=lambda item: item[0])
    total = sum(count for _value, count in ordered)
    if total <= 0:
        return None
    fraction = Fraction(str(percentile))
    target_rank = max(
        1,
        (
            fraction.numerator * total + fraction.denominator - 1
        ) // fraction.denominator,
    )
    cumulative = 0
    for value, count in ordered:
        cumulative += count
        if cumulative >= target_rank:
            return value
    return ordered[-1][0]


def summarize_workload_economics(observations):
    """Aggregate repeated matched-cohort runs without hiding incomplete costs.

    Each observation contains total_cost (including failed/retried work),
    successful_outputs and optional successful-output latency_seconds.
    """
    if not observations:
        return {
            "sample_count": 0,
            "successful_outputs": 0,
            "total_cost": None,
            "cost_per_successful_output": None,
            "p50_latency_seconds": None,
            "p95_latency_seconds": None,
            "cost_coverage_complete": False,
        }
    total_cost = Decimal("0")
    cost_complete = True
    successes = 0
    latency_counts = []
    for item in observations:
        if not isinstance(item, dict):
            raise TypeError("observations must contain dictionaries")
        count = item.get("successful_outputs", 0)
        _positive_int(count, "successful_outputs", allow_zero=True)
        successes += count
        cost = item.get("total_cost")
        if cost is None:
            cost_complete = False
        else:
            total_cost += _decimal(cost, "total_cost")
        latency = item.get("latency_seconds")
        if latency is not None and count:
            latency_value = float(latency)
            if (
                    isinstance(latency, bool)
                    or not isfinite(latency_value)
                    or latency_value < 0):
                raise ValueError("latency_seconds must be finite and non-negative")
            latency_counts.append((latency_value, count))
    return {
        "sample_count": len(observations),
        "successful_outputs": successes,
        "total_cost": total_cost if cost_complete else None,
        "cost_per_successful_output": (
            total_cost / Decimal(successes)
            if cost_complete and successes else None
        ),
        "p50_latency_seconds": _weighted_nearest_rank(latency_counts, 0.50),
        "p95_latency_seconds": _weighted_nearest_rank(latency_counts, 0.95),
        "cost_coverage_complete": cost_complete,
    }
