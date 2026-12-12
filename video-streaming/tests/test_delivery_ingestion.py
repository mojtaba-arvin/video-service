"""Synthetic contract tests for provider-neutral CDN event ingestion."""

import unittest
from datetime import datetime, timedelta, timezone

from video_streaming.workflows.delivery import DeliveryEvent
from video_streaming.workflows.delivery_ingestion import (
    DeliveryEventIngestionRunner,
    DeliveryIngestionContractError,
    DeliverySourcePage,
    DeliverySourceRateLimited,
    DeliverySourceUnavailable,
)
from video_streaming.workflows.delivery_repository import ProviderNeutralCDNAdapter


class FakeTelemetryRepository:
    def __init__(self):
        self.events = {}

    def ingest(self, event):
        key = (event.source, event.source_event_id)
        fingerprint = event.fingerprint()
        if key in self.events:
            if self.events[key] != fingerprint:
                raise ValueError("source event identity was reused")
            return {"accepted": True, "duplicate": True, "event_id": key[1]}
        self.events[key] = fingerprint
        return {"accepted": True, "duplicate": False, "event_id": key[1]}


class FakeSourceClient:
    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    def fetch_page(self, cursor, page_size):
        self.calls.append((cursor, page_size))
        value = self.pages.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class DeliveryEventIngestionRunnerTests(unittest.TestCase):

    def make_event(self, event_id, timestamp, **overrides):
        values = {
            "source": "synthetic-cdn",
            "source_event_id": event_id,
            "source_timestamp": timestamp,
            "artifact_id": "manifest-artifact-01",
            "session_id": "session-01",
            "asset_version": "asset-v7",
            "delivery_config_id": "config-v2",
            "edge_region": "eu-central",
            "cache_status": "HIT",
            "http_status": 200,
            "response_time_ms": 42,
            "bytes_sent": 8192,
        }
        values.update(overrides)
        return DeliveryEvent(**values)

    def build_runner(self, client, page_size=2, max_pages=10):
        repository = FakeTelemetryRepository()
        adapter = ProviderNeutralCDNAdapter(repository, "synthetic-cdn")
        return (
            DeliveryEventIngestionRunner(
                client, adapter, page_size=page_size, max_pages=max_pages
            ),
            repository,
        )

    def test_paginates_delayed_out_of_order_and_duplicate_events_idempotently(self):
        now = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        late_arriving = self.make_event(
            "event-old", now - timedelta(days=2)
        )
        newest = self.make_event("event-new", now)
        duplicate = self.make_event("event-old", now - timedelta(days=2))
        client = FakeSourceClient([
            DeliverySourcePage((newest, late_arriving), "page-2", True),
            DeliverySourcePage((duplicate,), "checkpoint-3", False),
        ])
        runner, repository = self.build_runner(client)

        result = runner.run()

        self.assertEqual(result, {
            "status": "complete",
            "cursor": "checkpoint-3",
            "pages": 2,
            "accepted": 2,
            "duplicates": 1,
        })
        self.assertEqual(client.calls, [(None, 2), ("page-2", 2)])
        self.assertEqual(len(repository.events), 2)

    def test_rate_limit_preserves_last_committed_cursor_and_retry_delay(self):
        first = self.make_event(
            "event-1", datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        )
        client = FakeSourceClient([
            DeliverySourcePage((first,), "page-2", True),
            DeliverySourceRateLimited(45),
        ])
        runner, repository = self.build_runner(client)

        result = runner.run()

        self.assertEqual(result["status"], "rate_limited")
        self.assertEqual(result["cursor"], "page-2")
        self.assertEqual(result["pages"], 1)
        self.assertEqual(result["accepted"], 1)
        self.assertEqual(result["retry_after_seconds"], 45)
        self.assertEqual(len(repository.events), 1)

    def test_provider_outage_returns_checkpoint_without_exposing_exception_text(self):
        client = FakeSourceClient([
            DeliverySourcePage((), "checkpoint-1", False),
            DeliverySourceUnavailable("sensitive provider diagnostic"),
        ])
        runner, _ = self.build_runner(client)
        first = runner.run()
        self.assertEqual(first["status"], "complete")
        self.assertEqual(first["cursor"], "checkpoint-1")

        failed = runner.run(cursor=first["cursor"])
        self.assertEqual(failed["status"], "unavailable")
        self.assertEqual(failed["cursor"], "checkpoint-1")
        self.assertNotIn("sensitive", repr(failed))

    def test_malformed_provider_records_are_rejected_before_cursor_advances(self):
        client = FakeSourceClient([
            DeliverySourcePage(
                ({"raw_request": "CALLBACK_SECRET_CANARY"},),
                "next-page",
                True,
            )
        ])
        runner, repository = self.build_runner(client)

        with self.assertRaisesRegex(
                DeliveryIngestionContractError, "non-normalized event"):
            runner.run()

        self.assertEqual(repository.events, {})

    def test_event_from_another_source_is_rejected(self):
        event = self.make_event(
            "wrong-source",
            datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc),
            source="other-cdn",
        )
        client = FakeSourceClient([
            DeliverySourcePage((event,), "checkpoint-1", False)
        ])
        runner, repository = self.build_runner(client)

        with self.assertRaisesRegex(
                DeliveryIngestionContractError, "does not match adapter"):
            runner.run()

        self.assertEqual(repository.events, {})

    def test_nonempty_final_page_requires_checkpoint(self):
        event = self.make_event(
            "event-without-checkpoint",
            datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc),
        )
        client = FakeSourceClient([
            DeliverySourcePage((event,), None, False)
        ])
        runner, repository = self.build_runner(client)

        with self.assertRaisesRegex(
                DeliveryIngestionContractError, "must provide a checkpoint"):
            runner.run()

        self.assertEqual(repository.events, {})

    def test_oversized_page_is_rejected_before_repository_writes(self):
        events = (
            self.make_event(
                "event-1", datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
            ),
            self.make_event(
                "event-2", datetime(2026, 12, 9, 10, 1, tzinfo=timezone.utc)
            ),
            self.make_event(
                "event-3", datetime(2026, 12, 9, 10, 2, tzinfo=timezone.utc)
            ),
        )
        client = FakeSourceClient([
            DeliverySourcePage(events, "page-2", True)
        ])
        runner, repository = self.build_runner(client, page_size=2)

        with self.assertRaisesRegex(
                DeliveryIngestionContractError, "exceeds configured page size"):
            runner.run()

        self.assertEqual(repository.events, {})

    def test_repeated_pagination_cursor_fails_closed(self):
        event = self.make_event(
            "event-1", datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        )
        client = FakeSourceClient([
            DeliverySourcePage((event,), "page-2", True),
            DeliverySourcePage((), "page-2", True),
        ])
        runner, _ = self.build_runner(client)

        with self.assertRaisesRegex(
                DeliveryIngestionContractError, "cursor repeated"):
            runner.run()

    def test_page_limit_returns_checkpoint_for_next_bounded_run(self):
        event_one = self.make_event(
            "event-1", datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        )
        event_two = self.make_event(
            "event-2", datetime(2026, 12, 9, 10, 1, tzinfo=timezone.utc)
        )
        client = FakeSourceClient([
            DeliverySourcePage((event_one,), "page-2", True),
            DeliverySourcePage((event_two,), "page-3", True),
        ])
        runner, repository = self.build_runner(client, page_size=1, max_pages=1)

        result = runner.run()

        self.assertEqual(result["status"], "page_limit_reached")
        self.assertEqual(result["cursor"], "page-2")
        self.assertEqual(result["pages"], 1)
        self.assertEqual(result["accepted"], 1)
        self.assertEqual(len(repository.events), 1)

    def test_invalid_page_size_and_rate_limit_are_rejected(self):
        client = FakeSourceClient([])
        repository = FakeTelemetryRepository()
        adapter = ProviderNeutralCDNAdapter(repository, "synthetic-cdn")
        with self.assertRaises(ValueError):
            DeliveryEventIngestionRunner(client, adapter, page_size=501)
        with self.assertRaises(ValueError):
            DeliverySourceRateLimited(0)


if __name__ == "__main__":
    unittest.main()
