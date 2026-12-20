"""Deterministic workload admission, fairness and economics policy tests."""

import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from types import SimpleNamespace

from video_streaming.workflows.scheduling import (
    AdmissionStatus,
    _nearest_rank,
    CapacityKind,
    CapacityPool,
    PoolEconomics,
    TenantConcurrencyBudget,
    TenantConcurrencyUsage,
    WorkloadRequirements,
    fair_queue_order,
    fair_upload_admission_order,
    select_capacity,
    summarize_workload_economics,
)


NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def cpu_pool(pool_id="cpu-a", **overrides):
    values = {
        "pool_id": pool_id,
        "kind": CapacityKind.CPU,
        "workload_classes": frozenset(["media_transform", "metadata"]),
        "capabilities": frozenset(["cpu", "ffmpeg"]),
        "locality": "eu-central",
        "privacy_levels": frozenset(["standard", "confidential"]),
        "cpu_capacity_units": 8,
        "available_cpu_units": 8,
        "memory_bytes": 8 * 1024 ** 3,
        "disk_bytes": 100 * 1024 ** 3,
        "adapter_enabled": True,
    }
    values.update(overrides)
    return CapacityPool(**values)


def budget(max_attempts=3, cpu_units=8):
    return TenantConcurrencyBudget(max_attempts, cpu_units)


class Request:
    def __init__(self, tenant_id, job_id, enqueued_at, deadline_at=None):
        self.tenant_id = tenant_id
        self.job_id = job_id
        self.enqueued_at = enqueued_at
        self.deadline_at = deadline_at


class SchedulingTests(unittest.TestCase):
    def requirements(self, **overrides):
        values = {
            "workload_class": "media_transform",
            "cpu_units": 2,
            "memory_bytes": 1024,
            "disk_bytes": 2048,
            "capabilities": frozenset(["ffmpeg"]),
            "locality": "eu-central",
            "privacy_level": "confidential",
            "enqueued_at": NOW - timedelta(seconds=30),
            "expected_runtime_seconds": 10,
        }
        values.update(overrides)
        return WorkloadRequirements(**values)

    def test_unknown_workload_class_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "registered workload class"):
            self.requirements(workload_class="unregistered")

    def test_disabled_cpu_adapter_is_not_selected(self):
        decision = select_capacity(
            self.requirements(), [cpu_pool(adapter_enabled=False)], budget(),
            TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.NO_COMPATIBLE_CAPACITY)
        self.assertIn("PROVIDER_ADAPTER_DISABLED", decision.reason_codes)

    def test_cpu_only_workload_never_selects_gpu_only_pool(self):
        gpu = CapacityPool(
            pool_id="gpu-only",
            kind=CapacityKind.GPU,
            workload_classes=frozenset(["media_transform"]),
            capabilities=frozenset(["gpu", "ffmpeg"]),
            locality="eu-central",
            privacy_levels=frozenset(["confidential"]),
            cpu_capacity_units=8,
            available_cpu_units=8,
            adapter_enabled=True,
            recovery_contract_verified=True,
            supports_idempotency=True,
            supports_checkpoints=True,
            supports_recovery=True,
        )
        decision = select_capacity(
            self.requirements(), [gpu], budget(), TenantConcurrencyUsage(),
            global_available_cpu_units=8, now=NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.NO_COMPATIBLE_CAPACITY)
        self.assertIn("CPU_ONLY_WORKLOAD", decision.reason_codes)

    def test_gpu_and_spot_remain_disabled_without_recovery_contract(self):
        gpu = CapacityPool(
            pool_id="gpu",
            kind=CapacityKind.GPU,
            workload_classes=frozenset(["media_transform"]),
            capabilities=frozenset(["gpu", "ffmpeg"]),
            locality="eu-central",
            privacy_levels=frozenset(["confidential"]),
            cpu_capacity_units=8,
            available_cpu_units=8,
            adapter_enabled=True,
        )
        decision = select_capacity(
            self.requirements(gpu_required=True, capabilities=frozenset(["gpu"])),
            [gpu], budget(), TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertIn("RECOVERY_CONTRACT_UNVERIFIED", decision.reason_codes)
        self.assertIn("INTERRUPTION_GUARANTEES_INCOMPLETE", decision.reason_codes)

    def test_tenant_concurrency_and_cpu_budgets_are_enforced(self):
        concurrency = select_capacity(
            self.requirements(), [cpu_pool()], budget(2, 8),
            TenantConcurrencyUsage(active_attempts=2, reserved_cpu_units=2),
            8, NOW,
        )
        self.assertEqual(concurrency.status, AdmissionStatus.REJECTED_TENANT_CONCURRENCY)

        cpu = select_capacity(
            self.requirements(cpu_units=4), [cpu_pool()], budget(4, 5),
            TenantConcurrencyUsage(active_attempts=1, reserved_cpu_units=2),
            8, NOW,
        )
        self.assertEqual(cpu.status, AdmissionStatus.REJECTED_CPU_CAPACITY)

    def test_permanently_oversized_cpu_demand_is_not_deferred(self):
        decision = select_capacity(
            self.requirements(cpu_units=9),
            [cpu_pool(cpu_capacity_units=8, available_cpu_units=8)],
            budget(cpu_units=16),
            TenantConcurrencyUsage(),
            global_available_cpu_units=16,
            now=NOW,
        )
        self.assertEqual(
            decision.status, AdmissionStatus.NO_COMPATIBLE_CAPACITY
        )
        self.assertIn(
            "CPU_DEMAND_EXCEEDS_POOL_CAPACITY", decision.reason_codes
        )

    def test_global_cpu_capacity_defers_without_claiming_or_overbooking(self):
        decision = select_capacity(
            self.requirements(cpu_units=3), [cpu_pool()], budget(),
            TenantConcurrencyUsage(), 2, NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.DEFERRED)
        self.assertIn("GLOBAL_CPU_CAPACITY_EXHAUSTED", decision.reason_codes)

    def test_zero_tenant_budgets_are_valid_and_fail_closed(self):
        no_attempts = select_capacity(
            self.requirements(),
            [cpu_pool()],
            TenantConcurrencyBudget(0, 8),
            TenantConcurrencyUsage(),
            8,
            NOW,
        )
        self.assertEqual(
            no_attempts.status, AdmissionStatus.REJECTED_TENANT_CONCURRENCY
        )
        no_cpu = select_capacity(
            self.requirements(),
            [cpu_pool()],
            TenantConcurrencyBudget(3, 0),
            TenantConcurrencyUsage(),
            8,
            NOW,
        )
        self.assertEqual(no_cpu.status, AdmissionStatus.REJECTED_CPU_CAPACITY)

    def test_budget_rejects_using_cost_per_successful_output_not_hourly_price(self):
        economics = PoolEconomics(
            cost_per_successful_output=Decimal("0.42"),
            p50_latency_seconds=20,
            p95_latency_seconds=35,
            successful_outputs=100,
            corpus_id="licensed-cohort-v1",
            measured_at=NOW,
        )
        decision = select_capacity(
            self.requirements(max_cost=Decimal("0.30")),
            [cpu_pool(economics=economics)], budget(),
            TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.REJECTED_BUDGET)
        self.assertIn("COST_BUDGET_EXCEEDED", decision.reason_codes)

    def test_cpu_exhaustion_does_not_defer_a_pool_over_the_cost_budget(self):
        economics = PoolEconomics(
            Decimal("0.50"), 10, 20, 100, "cohort-a", NOW
        )
        exhausted = cpu_pool(
            available_cpu_units=0, economics=economics
        )
        decision = select_capacity(
            self.requirements(max_cost=Decimal("0.30")),
            [exhausted], budget(), TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.REJECTED_BUDGET)
        self.assertIn("COST_BUDGET_EXCEEDED", decision.reason_codes)
        self.assertNotIn(
            "POOL_CPU_CAPACITY_EXHAUSTED", decision.reason_codes
        )

    def test_budgeted_work_is_deferred_when_measured_economics_are_missing(self):
        decision = select_capacity(
            self.requirements(max_cost=Decimal("1.00")),
            [cpu_pool()], budget(), TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.DEFERRED)
        self.assertIn("COST_ESTIMATE_UNAVAILABLE", decision.reason_codes)

    def test_deadline_locality_and_privacy_are_hard_eligibility_constraints(self):
        wrong_locality = cpu_pool(locality="us-east")
        decision = select_capacity(
            self.requirements(), [wrong_locality], budget(),
            TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertIn("LOCALITY_MISMATCH", decision.reason_codes)

        private_pool = cpu_pool(privacy_levels=frozenset(["standard"]))
        decision = select_capacity(
            self.requirements(), [private_pool], budget(),
            TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertIn("PRIVACY_POLICY_MISMATCH", decision.reason_codes)

        late = select_capacity(
            self.requirements(deadline_at=NOW + timedelta(seconds=5)),
            [cpu_pool()], budget(), TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertIn("DEADLINE_AT_RISK", late.reason_codes)

    def test_measured_economics_rank_by_cost_per_successful_output(self):
        expensive = PoolEconomics(
            Decimal("0.50"), 10, 20, 100, "cohort-a", NOW
        )
        cheaper = PoolEconomics(
            Decimal("0.20"), 12, 25, 100, "cohort-a", NOW
        )
        decision = select_capacity(
            self.requirements(), [
                cpu_pool("fast-but-expensive", economics=expensive),
                cpu_pool("lower-total-cost", economics=cheaper),
            ], budget(), TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.ADMITTED)
        self.assertEqual(decision.pool_id, "lower-total-cost")
        self.assertIn("MEASURED_COST_PER_SUCCESSFUL_OUTPUT", decision.reason_codes)

    def test_measured_economics_are_never_ranked_across_currencies(self):
        euro = PoolEconomics(
            Decimal("0.01"), 10, 20, 100, "cohort-eur", NOW, currency="EUR"
        )
        usd = PoolEconomics(
            Decimal("0.20"), 12, 25, 100, "cohort-usd", NOW, currency="USD"
        )
        decision = select_capacity(
            self.requirements(), [
                cpu_pool("misleading-euro-price", economics=euro),
                cpu_pool("usd-measured-price", economics=usd),
            ], budget(), TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.ADMITTED)
        self.assertEqual(decision.pool_id, "usd-measured-price")
        self.assertEqual(
            decision.estimated_cost_per_successful_output, Decimal("0.20")
        )

    def test_mismatched_currency_without_budget_is_still_unavailable(self):
        euro = PoolEconomics(
            Decimal("0.01"), 10, 20, 100, "cohort-eur", NOW, currency="EUR"
        )
        decision = select_capacity(
            self.requirements(), [cpu_pool(economics=euro)], budget(),
            TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.DEFERRED)
        self.assertIn("COST_ESTIMATE_UNAVAILABLE", decision.reason_codes)

    def test_now_is_normalized_to_utc_across_dst_fallback(self):
        pacific = ZoneInfo("America/Los_Angeles")
        now = datetime(2020, 11, 1, 0, 30, tzinfo=pacific, fold=0)
        deadline = datetime(2020, 11, 1, 2, 0, tzinfo=pacific)
        decision = select_capacity(
            self.requirements(deadline_at=deadline, expected_runtime_seconds=7200),
            [cpu_pool()], budget(), TenantConcurrencyUsage(), 8, now,
        )
        self.assertEqual(decision.status, AdmissionStatus.ADMITTED)
        self.assertEqual(
            decision.expected_finish_at,
            datetime(2020, 11, 1, 9, 30, tzinfo=timezone.utc),
        )

    def test_queue_age_uses_utc_instants_across_repeated_local_hour(self):
        pacific = ZoneInfo("America/Los_Angeles")
        enqueued = datetime(2020, 11, 1, 1, 30, tzinfo=pacific, fold=0)
        now = datetime(2020, 11, 1, 1, 15, tzinfo=pacific, fold=1)
        decision = select_capacity(
            self.requirements(enqueued_at=enqueued),
            [cpu_pool()], budget(), TenantConcurrencyUsage(), 8, now,
        )
        self.assertEqual(decision.queue_age_seconds, 45 * 60)

    def test_incompatible_cpu_exhausted_pool_does_not_cause_deferral(self):
        metadata_pool = cpu_pool(
            workload_classes=frozenset(["metadata"]),
            available_cpu_units=0,
        )
        decision = select_capacity(
            self.requirements(workload_class="media_transform"),
            [metadata_pool], budget(), TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertEqual(
            decision.status, AdmissionStatus.NO_COMPATIBLE_CAPACITY
        )
        self.assertIn("WORKLOAD_CLASS_UNSUPPORTED", decision.reason_codes)
        self.assertIn("POOL_CPU_CAPACITY_EXHAUSTED", decision.reason_codes)

    def test_fair_queue_sorts_repeated_local_hour_by_utc_instant(self):
        pacific = ZoneInfo("America/Los_Angeles")
        first = datetime(2020, 11, 1, 1, 30, tzinfo=pacific, fold=0)
        second = datetime(2020, 11, 1, 1, 15, tzinfo=pacific, fold=1)
        ordered = fair_queue_order([
            Request("tenant-a", "first-instant", first),
            Request("tenant-a", "second-instant", second),
        ])
        self.assertEqual(
            [item.job_id for item in ordered],
            ["first-instant", "second-instant"],
        )

    def test_tenant_rotation_starts_from_sorted_head_not_oldest_unselected_item(self):
        requests = [
            Request(
                "tenant-a", "a-early-late-deadline",
                NOW.replace(hour=9, minute=0),
                NOW.replace(hour=11, minute=0),
            ),
            Request(
                "tenant-a", "a-later-early-deadline",
                NOW.replace(hour=9, minute=20),
                NOW.replace(hour=10, minute=0),
            ),
            Request(
                "tenant-b", "b-head",
                NOW.replace(hour=9, minute=10),
                NOW.replace(hour=10, minute=30),
            ),
        ]
        ordered = fair_queue_order(requests)
        self.assertEqual(
            [item.job_id for item in ordered],
            [
                "b-head",
                "a-later-early-deadline",
                "a-early-late-deadline",
            ],
        )

    def test_configured_tenants_precede_unlisted_tenants(self):
        requests = [
            Request("unlisted", "unlisted-job", NOW - timedelta(seconds=60)),
            Request("configured", "configured-job", NOW - timedelta(seconds=30)),
        ]
        ordered = fair_queue_order(requests, tenant_priority={"configured": 10})
        self.assertEqual(
            [item.job_id for item in ordered],
            ["configured-job", "unlisted-job"],
        )


    def test_fair_upload_admission_order_uses_cursor_rotation_and_request_identity(self):
        now = datetime.now(timezone.utc)
        requests = [
            SimpleNamespace(id="a-1", tenant_key="tenant:a", created_at=now, deadline_at=None),
            SimpleNamespace(id="a-2", tenant_key="tenant:a", created_at=now, deadline_at=None),
            SimpleNamespace(id="b-1", tenant_key="tenant:b", created_at=now, deadline_at=None),
            SimpleNamespace(id="c-1", tenant_key="tenant:c", created_at=now, deadline_at=None),
        ]
        ordered = fair_upload_admission_order(
            requests,
            ["tenant:b", "tenant:c", "tenant:a"],
        )
        self.assertEqual(
            [request.id for request in ordered],
            ["b-1", "c-1", "a-1", "a-2"],
        )

    def test_fair_upload_admission_order_prioritizes_deadlines_within_tenant(self):
        now = datetime.now(timezone.utc)
        requests = [
            SimpleNamespace(
                id="late", tenant_key="tenant:a", created_at=now,
                deadline_at=now + timedelta(minutes=5),
            ),
            SimpleNamespace(
                id="urgent", tenant_key="tenant:a", created_at=now,
                deadline_at=now + timedelta(minutes=1),
            ),
            SimpleNamespace(
                id="other", tenant_key="tenant:b", created_at=now,
                deadline_at=None,
            ),
        ]
        ordered = fair_upload_admission_order(requests, ["tenant:a", "tenant:b"])
        self.assertEqual([request.id for request in ordered], ["urgent", "other", "late"])

    def test_fair_upload_admission_order_rejects_duplicate_request_ids(self):
        now = datetime.now(timezone.utc)
        requests = [
            SimpleNamespace(id="same", tenant_key="tenant:a", created_at=now, deadline_at=None),
            SimpleNamespace(id="same", tenant_key="tenant:b", created_at=now, deadline_at=None),
        ]
        with self.assertRaises(ValueError):
            fair_upload_admission_order(requests, ["tenant:a", "tenant:b"])

    def test_fair_queue_round_robins_tenants_and_respects_tenant_deadlines(self):
        requests = [
            Request("tenant-a", "a1", NOW - timedelta(seconds=60)),
            Request("tenant-a", "a2", NOW - timedelta(seconds=30),
                    NOW + timedelta(seconds=10)),
            Request("tenant-a", "a3", NOW - timedelta(seconds=20)),
            Request("tenant-b", "b1", NOW - timedelta(seconds=50)),
            Request("tenant-c", "c1", NOW - timedelta(seconds=40)),
        ]
        ordered = fair_queue_order(requests)
        # Tenant rotation starts from the oldest item in each tenant's
        # deadline-sorted queue, not the oldest item that may be later in it.
        self.assertEqual(
            [item.job_id for item in ordered],
            ["b1", "c1", "a2", "a1", "a3"],
        )

    def test_fair_queue_rejects_unowned_work_instead_of_inventing_tenant(self):
        with self.assertRaisesRegex(ValueError, "tenant_id"):
            fair_queue_order([Request("", "job", NOW)])

    def test_interruption_pool_requires_every_recovery_guarantee(self):
        for missing_guarantee in (
                "supports_idempotency", "supports_checkpoints", "supports_recovery"):
            values = {
                "pool_id": "spot",
                "kind": CapacityKind.SPOT,
                "workload_classes": frozenset(["media_transform"]),
                "capabilities": frozenset(["cpu", "ffmpeg"]),
                "locality": "eu-central",
                "privacy_levels": frozenset(["confidential"]),
                "cpu_capacity_units": 8,
                "available_cpu_units": 8,
                "adapter_enabled": True,
                "recovery_contract_verified": True,
                "supports_idempotency": True,
                "supports_checkpoints": True,
                "supports_recovery": True,
            }
            values[missing_guarantee] = False
            spot = CapacityPool(**values)
            decision = select_capacity(
                self.requirements(), [spot], budget(),
                TenantConcurrencyUsage(), 8, NOW,
            )
            self.assertIn(
                "INTERRUPTION_GUARANTEES_INCOMPLETE", decision.reason_codes
            )
            self.assertNotEqual(decision.status, AdmissionStatus.ADMITTED)
            self.assertIsNone(decision.pool_id)

    def test_spot_is_eligible_only_after_adapter_and_recovery_evidence(self):
        spot = CapacityPool(
            pool_id="spot",
            kind=CapacityKind.SPOT,
            workload_classes=frozenset(["media_transform"]),
            capabilities=frozenset(["cpu", "ffmpeg"]),
            locality="eu-central",
            privacy_levels=frozenset(["confidential"]),
            cpu_capacity_units=8,
            available_cpu_units=8,
            memory_bytes=8 * 1024 ** 3,
            disk_bytes=100 * 1024 ** 3,
            adapter_enabled=True,
            recovery_contract_verified=True,
            supports_idempotency=True,
            supports_checkpoints=True,
            supports_recovery=True,
        )
        decision = select_capacity(
            self.requirements(), [spot], budget(),
            TenantConcurrencyUsage(), 8, NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.ADMITTED)
        self.assertEqual(decision.pool_id, "spot")

    def test_duplicate_queue_job_identity_is_rejected(self):
        duplicate = Request("tenant-a", "same-job", NOW)
        with self.assertRaisesRegex(ValueError, "duplicate queued job identity"):
            fair_queue_order([duplicate, duplicate])

    def test_cost_per_successful_output_includes_failed_and_retry_cost(self):
        summary = summarize_workload_economics([
            {"total_cost": "2.00", "successful_outputs": 1, "latency_seconds": 10},
            {"total_cost": "1.00", "successful_outputs": 0, "latency_seconds": None},
            {"total_cost": "3.00", "successful_outputs": 2, "latency_seconds": 20},
        ])
        self.assertEqual(summary["cost_per_successful_output"], Decimal("2.00"))
        self.assertEqual(summary["p50_latency_seconds"], 20)
        self.assertEqual(summary["p95_latency_seconds"], 20)
        self.assertTrue(summary["cost_coverage_complete"])

    def test_affordable_exhausted_pool_defers_when_other_pool_exceeds_budget(self):
        affordable = PoolEconomics(
            Decimal("0.20"), 10, 20, 100, "cohort-affordable", NOW
        )
        over_budget = PoolEconomics(
            Decimal("0.50"), 10, 20, 100, "cohort-expensive", NOW
        )
        decision = select_capacity(
            self.requirements(max_cost=Decimal("0.30")),
            [
                cpu_pool(
                    pool_id="cpu-affordable-exhausted",
                    available_cpu_units=0,
                    economics=affordable,
                ),
                cpu_pool(
                    pool_id="cpu-over-budget",
                    available_cpu_units=8,
                    economics=over_budget,
                ),
            ],
            budget(),
            TenantConcurrencyUsage(),
            8,
            NOW,
        )
        self.assertEqual(decision.status, AdmissionStatus.DEFERRED)
        self.assertIn("POOL_CPU_CAPACITY_EXHAUSTED", decision.reason_codes)
        self.assertIn("COST_BUDGET_EXCEEDED", decision.reason_codes)

    def test_nearest_rank_uses_exact_integer_arithmetic(self):
        values = list(range(1, 101))
        self.assertEqual(_nearest_rank(values, 0.07), 7)

    def test_workload_percentiles_use_weighted_counts_without_expansion(self):
        summary = summarize_workload_economics([
            {
                "total_cost": "1000.00",
                "successful_outputs": 1_000_000_000,
                "latency_seconds": 10,
            },
            {
                "total_cost": "2000.00",
                "successful_outputs": 1_000_000_000,
                "latency_seconds": 20,
            },
        ])
        self.assertEqual(summary["successful_outputs"], 2_000_000_000)
        self.assertEqual(summary["p50_latency_seconds"], 10)
        self.assertEqual(summary["p95_latency_seconds"], 20)

    def test_missing_cost_is_not_zero_and_percentiles_remain_explicit(self):
        summary = summarize_workload_economics([
            {"total_cost": "1.00", "successful_outputs": 1, "latency_seconds": 10},
            {"total_cost": None, "successful_outputs": 1, "latency_seconds": 30},
        ])
        self.assertIsNone(summary["total_cost"])
        self.assertIsNone(summary["cost_per_successful_output"])
        self.assertEqual(summary["p50_latency_seconds"], 10)
        self.assertEqual(summary["p95_latency_seconds"], 30)
        self.assertFalse(summary["cost_coverage_complete"])

    def test_weighted_percentile_uses_exact_integer_rank_for_large_counts(self):
        from video_streaming.workflows.scheduling import _weighted_nearest_rank

        self.assertEqual(
            _weighted_nearest_rank(
                [(10, 2 ** 52), (20, 2 ** 52 + 1)],
                0.50,
            ),
            20,
        )

if __name__ == "__main__":
    unittest.main()
