"""Bounded-cardinality durable outbox telemetry and private scrape endpoint tests."""

import json
import threading
import unittest
from pathlib import Path
from datetime import timedelta
from urllib.error import HTTPError
from urllib.request import urlopen
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

from video_streaming.workflows.outbox_metrics import (
    create_metrics_server,
    render_prometheus_metrics,
)
from video_streaming.workflows.repository import (
    OutboxRecord,
    WorkflowRepository,
    utcnow,
)


class _TelemetryRepository:
    def __init__(
        self, snapshot=None, error=None, admission_snapshot=None, admission_error=None
    ):
        self.snapshot = snapshot or {
            "states": {
                "pending": 0, "processing": 0, "published": 0,
                "dead": 0, "cancelled": 0,
            },
            "oldest_pending_age_seconds": None,
            "outcomes": {
                "publish": 0, "retry": 0, "dead_letter": 0,
                "cancel": 0, "lease_loss": 0, "manual_replay": 0,
            },
            "termination_receipts": {
                "NATURAL_EXIT": 0,
                "CGROUP_KILL": 0,
                "SUPERVISOR_RESTART": 0,
            },
            "supervisor_reconciliations_total": 0,
            "last_success_timestamp_seconds": 1795866000.0,
        }
        self.error = error
        self.admission_snapshot = admission_snapshot or {
            "states": {
                "queued": 0, "reserved": 0, "reconcile_required": 0,
                "released": 0, "expired": 0, "cancelled": 0,
            },
            "queue_depth": 0,
            "active_reservations": 0,
            "oldest_queue_age_seconds": None,
            "queue_wait_p50_seconds": None,
            "queue_wait_p95_seconds": None,
            "queue_wait_sample_count": 0,
            "admission_wait_p50_seconds": None,
            "admission_wait_p95_seconds": None,
            "admission_wait_sample_count": 0,
            "rejections": {
                "global_queue_full": 0,
                "tenant_queue_full": 0,
                "queue_deadline_expired": 0,
                "admission_wait_deadline_expired": 0,
            },
            "outcomes": {
                "enqueued": 0, "reserved": 0, "released": 0,
                "expired": 0, "cancelled": 0, "reconcile_required": 0,
            },
            "last_success_timestamp_seconds": 1795866000.0,
        }
        self.admission_error = admission_error

    def get_outbox_telemetry(self, statement_timeout_ms=2000):
        if self.error:
            raise self.error
        return self.snapshot

    def get_upload_admission_telemetry(self, statement_timeout_ms=2000):
        if self.admission_error:
            raise self.admission_error
        return self.admission_snapshot


class WorkflowOutboxTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        self.repository = WorkflowRepository(
            None, engine=self.engine, create_schema=True
        )
        self.job_id = str(uuid4())
        self.plan = {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": self.job_id,
            "nodes": [{
                "node_id": "probe-input",
                "operation": "video.input.analyze",
                "stage_key": "probe-input",
                "depends_on": [],
                "parameters": {},
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 1,
                    "max_delay_seconds": 60,
                },
                "resource_profile": "probe",
            }],
        }
        self.repository.create_job(
            job_id=self.job_id,
            idempotency_key="telemetry-" + self.job_id,
            request_hash="b" * 64,
            execution_plan=self.plan,
            enqueue_dispatch=True,
        )
        with self.repository._session() as session:
            self.outbox_id = session.execute(
                select(OutboxRecord.id).where(
                    OutboxRecord.job_id == self.job_id
                )
            ).scalar_one()

    def tearDown(self):
        self.repository.close()

    def test_expired_claim_is_recorded_as_a_durable_lease_loss(self):
        now = utcnow()
        first = self.repository.claim_outbox_batch(
            owner="metrics-test-a",
            lease_ttl_seconds=1,
            limit=1,
            now=now,
        )
        self.assertEqual(len(first), 1)
        recovered = self.repository.claim_outbox_batch(
            owner="metrics-test-b",
            lease_ttl_seconds=30,
            limit=1,
            now=now + timedelta(seconds=2),
        )
        self.assertEqual(len(recovered), 1)
        telemetry = self.repository.get_outbox_telemetry(
            now=now + timedelta(seconds=2)
        )
        self.assertEqual(telemetry["outcomes"]["lease_loss"], 1)
        self.assertEqual(telemetry["states"]["processing"], 1)
        self.assertEqual(
            set(telemetry["states"]),
            {"pending", "processing", "published", "dead", "cancelled"},
        )
        self.assertEqual(
            set(telemetry["outcomes"]),
            {"publish", "retry", "dead_letter", "cancel", "lease_loss", "manual_replay"},
        )

    def test_stale_relay_observation_is_durable_without_changing_row_state(self):
        claimed = self.repository.claim_outbox_batch(
            owner="metrics-test", limit=1
        )
        self.assertEqual(len(claimed), 1)
        self.assertTrue(self.repository.record_outbox_lease_lost(
            self.outbox_id, "publish_ack_claim_lost"
        ))
        self.assertEqual(
            self.repository.get_outbox_snapshot(self.outbox_id)["state"],
            "PROCESSING",
        )
        telemetry = self.repository.get_outbox_telemetry()
        self.assertEqual(telemetry["outcomes"]["lease_loss"], 1)

    def test_telemetry_rejects_unbounded_query_timeout(self):
        for value in (0, -1, 30001, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.repository.get_outbox_telemetry(
                        statement_timeout_ms=value
                    )

    def test_prometheus_output_has_only_fixed_labels_and_omits_empty_queue_age(self):
        snapshot = _TelemetryRepository().snapshot
        body = render_prometheus_metrics(snapshot)
        self.assertIn('video_workflow_outbox_events{state="pending"} 0', body)
        self.assertIn('video_workflow_outbox_outcomes_total{outcome="lease_loss"} 0', body)
        self.assertIn("video_workflow_outbox_telemetry_last_success_timestamp_seconds", body)
        self.assertNotIn(
            "\\nvideo_workflow_outbox_oldest_pending_age_seconds ", body
        )
        self.assertNotIn("job_id", body)
        self.assertNotIn("tenant", body)
        self.assertNotIn(str(uuid4()), body)

    def test_prometheus_exports_admission_waits_rejections_and_fixed_outcomes(self):
        snapshot = _TelemetryRepository().snapshot
        admission = _TelemetryRepository().admission_snapshot
        admission.update({
            "states": {
                "queued": 3, "reserved": 1, "reconcile_required": 1,
                "released": 8, "expired": 2, "cancelled": 4,
            },
            "queue_depth": 3,
            "active_reservations": 2,
            "oldest_queue_age_seconds": 12.5,
            "queue_wait_p50_seconds": 0.2,
            "queue_wait_p95_seconds": 1.5,
            "queue_wait_sample_count": 3,
            "admission_wait_p50_seconds": 0.3,
            "admission_wait_p95_seconds": 2.0,
            "admission_wait_sample_count": 3,
            "rejections": {
                "global_queue_full": 2,
                "tenant_queue_full": 1,
                "queue_deadline_expired": 3,
                "admission_wait_deadline_expired": 4,
            },
            "outcomes": {
                "enqueued": 20, "reserved": 14, "released": 8,
                "expired": 2, "cancelled": 4, "reconcile_required": 1,
            },
        })
        body = render_prometheus_metrics(
            snapshot, upload_admission_snapshot=admission
        )
        self.assertIn("video_workflow_upload_admission_queue_depth 3", body)
        self.assertIn("video_workflow_upload_admission_active_reservations 2", body)
        self.assertIn(
            'video_workflow_upload_admission_rejection_records{reason="global_queue_full"} 2',
            body,
        )
        self.assertIn(
            'video_workflow_upload_admission_outcome_records{outcome="reserved"} 14',
            body,
        )
        self.assertIn(
            "video_workflow_upload_admission_queue_wait_p95_seconds 1.5",
            body,
        )
        self.assertIn(
            "video_workflow_upload_admission_wait_p95_seconds 2",
            body,
        )
        self.assertIn(
            "video_workflow_upload_admission_queue_wait_sample_count 3",
            body,
        )
        self.assertNotIn("tenant_id", body)
        self.assertNotIn("tenant_key", body)

    def test_prometheus_rejects_unbounded_admission_labels_and_wait_samples(self):
        snapshot = _TelemetryRepository().snapshot
        admission = _TelemetryRepository().admission_snapshot
        canary = "tenant-secret-" + uuid4().hex
        admission["states"][canary] = 9
        admission["rejections"][canary] = 9
        admission["outcomes"][canary] = 9
        admission["tenant_key"] = canary
        body = render_prometheus_metrics(
            snapshot, upload_admission_snapshot=admission
        )
        self.assertNotIn(canary, body)
        self.assertNotIn("tenant_key", body)
        admission["queue_wait_p95_seconds"] = float("nan")
        with self.assertRaises(ValueError):
            render_prometheus_metrics(
                snapshot, upload_admission_snapshot=admission
            )

    def test_prometheus_labels_reject_secret_canaries_and_untrusted_snapshot_fields(self):
        callback_canary = "callback-canary-" + uuid4().hex
        signing_canary = "signing-canary-" + uuid4().hex
        opaque_ref = "opaque-secret-ref-" + uuid4().hex
        ciphertext_canary = "ciphertext-canary-" + uuid4().hex
        snapshot = _TelemetryRepository().snapshot
        # Deliberately inject hostile, non-contract fields. The exporter must
        # render only its fixed state/outcome allowlists and numeric values.
        snapshot["states"][callback_canary] = 1
        snapshot["outcomes"][signing_canary] = 1
        snapshot["metadata"] = {
            "secret": callback_canary,
            "secret_ref": opaque_ref,
            "ciphertext": ciphertext_canary,
        }
        thresholds = {
            "seconds": {"callback_secret": 30},
            "totals": {"signing_secret": 2},
            "metadata": {"secret": signing_canary},
        }

        body = render_prometheus_metrics(snapshot, thresholds)
        for marker in (
            callback_canary, signing_canary, opaque_ref, ciphertext_canary,
        ):
            self.assertFalse(
                marker in body,
                "synthetic secret material leaked into Prometheus output",
            )
        self.assertIn('state="pending"', body)
        self.assertIn('outcome="lease_loss"', body)
        self.assertNotIn("callback_secret", body)
        self.assertNotIn("signing_secret", body)

    def test_baseline_thresholds_are_optional_and_bounded(self):
        snapshot = _TelemetryRepository().snapshot
        body = render_prometheus_metrics(snapshot, {
            "seconds": {
                "oldest_pending_age": 45.0,
                "telemetry_stale_after": 30.0,
            },
            "totals": {"lease_loss": 2, "relay_retries": 5},
        })
        self.assertIn(
            'video_workflow_outbox_alert_threshold_seconds{signal="oldest_pending_age"} 45',
            body,
        )
        self.assertIn(
            'video_workflow_outbox_alert_threshold_total{signal="lease_loss"} 2',
            body,
        )
        self.assertNotIn("arbitrary", body)

    def test_metrics_server_serves_scrape_and_health_and_rejects_unknown_paths(self):
        repository = _TelemetryRepository()
        server = create_metrics_server(repository, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.daemon = True
        thread.start()
        base = "http://127.0.0.1:{}".format(server.server_address[1])
        try:
            with urlopen(base + "/metrics", timeout=2) as response:
                self.assertEqual(response.status, 200)
                self.assertIn("version=0.0.4", response.headers["Content-Type"])
                body = response.read().decode("utf-8")
                self.assertIn("video_workflow_outbox_events", body)
            with urlopen(base + "/healthz", timeout=2) as response:
                self.assertEqual(response.read(), b"ok\n")
            with self.assertRaises(HTTPError) as error:
                urlopen(base + "/admin", timeout=2)
            self.assertEqual(error.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_admission_database_failure_returns_503_without_zero_metrics(self):
        repository = _TelemetryRepository(
            admission_error=RuntimeError("admission database unavailable")
        )
        server = create_metrics_server(repository, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.daemon = True
        thread.start()
        url = "http://127.0.0.1:{}/metrics".format(server.server_address[1])
        try:
            with self.assertRaises(HTTPError) as error:
                urlopen(url, timeout=2)
            self.assertEqual(error.exception.code, 503)
            self.assertEqual(error.exception.read(), b"telemetry unavailable\\n")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_database_failure_returns_503_without_zero_metrics(self):
        repository = _TelemetryRepository(error=RuntimeError("database unavailable"))
        server = create_metrics_server(repository, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.daemon = True
        thread.start()
        url = "http://127.0.0.1:{}/metrics".format(server.server_address[1])
        try:
            with self.assertRaises(HTTPError) as error:
                urlopen(url, timeout=2)
            self.assertEqual(error.exception.code, 503)
            self.assertEqual(error.exception.read(), b"telemetry unavailable\n")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_non_loopback_bind_requires_explicit_opt_in(self):
        with self.assertRaises(ValueError):
            create_metrics_server(
                _TelemetryRepository(), host="0.0.0.0", port=9108
            )

    def test_supervisor_receipt_metrics_use_only_fixed_outcome_labels(self):
        snapshot = _TelemetryRepository().snapshot
        snapshot["termination_receipts"] = {
            "NATURAL_EXIT": 4,
            "CGROUP_KILL": 2,
            "SUPERVISOR_RESTART": 1,
            "worker-secret-" + uuid4().hex: 99,
        }
        snapshot["supervisor_reconciliations_total"] = 2
        body = render_prometheus_metrics(snapshot)
        self.assertIn(
            'video_workflow_attempt_termination_receipts_total{outcome="CGROUP_KILL"} 2',
            body,
        )
        self.assertIn(
            "video_workflow_capacity_supervisor_reconciliations_total 2",
            body,
        )
        self.assertNotIn("worker-secret-", body)
        self.assertNotIn("worker_id", body)
        self.assertNotIn("attempt_id", body)

    def test_dashboard_exposes_receipt_metrics_without_high_cardinality_labels(self):
        dashboard_path = (
            Path(__file__).resolve().parents[2]
            / "docs" / "operations" / "dashboards" / "durable-dispatch.json"
        )
        dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
        panel_ids = [panel["id"] for panel in dashboard["panels"]]
        self.assertEqual(len(panel_ids), len(set(panel_ids)))
        expressions = [
            target["expr"]
            for panel in dashboard["panels"]
            for target in panel.get("targets", [])
        ]
        self.assertTrue(any(
            "video_workflow_attempt_termination_receipts_total" in expr
            for expr in expressions
        ))
        self.assertTrue(any(
            "video_workflow_capacity_supervisor_reconciliations_total" in expr
            for expr in expressions
        ))
        self.assertFalse(any(
            label in expr for expr in expressions
            for label in ("worker_id", "attempt_id", "tenant_id", "key_id")
        ))

if __name__ == "__main__":
    unittest.main()
