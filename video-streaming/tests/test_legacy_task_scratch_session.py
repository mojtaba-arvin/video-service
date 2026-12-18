"""Unit tests for safe legacy task scratch sessions."""
import hashlib
import json
import re
import importlib
import os
import pickle
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from celery.exceptions import Ignore, Retry
from sqlalchemy.exc import SQLAlchemyError

from video_streaming import settings
from video_streaming.execution.legacy_task_scratch import (
    LegacyTaskConsumerAlreadyComplete,
    LegacyTaskScratchDownloadError,
    LegacyTaskScratchSession,
    LegacyTaskConsumerHandoffMixin,
    source_reference_sha256,
)
from video_streaming.scratch_paths import ScratchPathIdentityError
from video_streaming.workflows.domain import AttemptLeaseLost



legacy_task_scratch_module = importlib.import_module(
    "video_streaming.execution.legacy_task_scratch"
)


class FakeRepository:
    def __init__(self):
        self.records = {}
        self.execution = {
            "id": "12345678-1234-1234-1234-123456789abc",
            "state": "ACTIVE",
            "handoff_sha256": None,
            "handoff_size_bytes": None,
        }

    def register_legacy_task_scratch(
            self, execution_id, lease_token, purpose, root_path,
            root_device, root_inode, child_name, worker_id, boot_id,
            process_identity):
        record_id = "scratch-{}".format(len(self.records) + 1)
        self.records[record_id] = {
            "record_id": record_id,
            "purpose": purpose,
            "root_path": root_path,
            "root_device": root_device,
            "root_inode": root_inode,
            "child_name": child_name,
            "worker_id": worker_id,
            "boot_id": boot_id,
            "process_pid": process_identity["pid"],
            "process_start_ticks": process_identity["start_ticks"],
            "pid_namespace_inode": process_identity["pid_namespace_inode"],
            "state": "ALLOCATING",
        }
        return record_id

    def activate_legacy_task_scratch(
            self, record_id, execution_id, lease_token,
            root_device, root_inode, child_device, child_inode):
        record = self.records[record_id]
        record.update({
            "root_device": root_device,
            "root_inode": root_inode,
            "child_device": child_device,
            "child_inode": child_inode,
            "state": "ACTIVE",
        })
        return "ACTIVE"

    def complete_legacy_task_handoff(
            self, execution_id, lease_token, handoff_sha256,
            handoff_size_bytes):
        self.execution.update({
            "state": "HANDED_OFF",
            "handoff_sha256": handoff_sha256,
            "handoff_size_bytes": handoff_size_bytes,
        })
        return dict(self.execution)

    def store_legacy_task_consumer_result(self, task_id, result):
        canonical = json.dumps(
            result, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        task_digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
        result_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        record = {
            "result": json.loads(canonical),
            "result_sha256": result_digest,
        }
        existing = self.consumer_results.get(task_digest)
        if existing is not None:
            assert existing == record
        self.consumer_results[task_digest] = record
        return dict(record)

    def get_legacy_task_consumer_result(self, task_id):
        task_digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
        record = self.consumer_results.get(task_digest)
        return dict(record) if record is not None else None

    def delete_legacy_task_consumer_result(self, task_id, result_sha256=None):
        task_digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
        record = self.consumer_results.get(task_digest)
        if record is None:
            return False
        if result_sha256 is not None and record["result_sha256"] != result_sha256:
            return False
        del self.consumer_results[task_digest]
        return True

    def get_legacy_task_handoff(self, execution_id):
        return {
            "execution": dict(self.execution),
            "scratch_records": [
                dict(record)
                for record in self.records.values()
                if record["state"] == "ACTIVE"
            ],
        }

    def finish_legacy_task_execution(
            self, execution_id, lease_token, outcome, error_code=None):
        self.execution["state"] = outcome
        self.execution["last_error_code"] = error_code
        return dict(self.execution)

    def mark_legacy_task_scratch_cleanup_pending(self, execution_id):
        for record in self.records.values():
            if record["state"] == "ACTIVE":
                record["state"] = "CLEANUP_PENDING"
        return len(self.records)


class FakeConsumerRepository(FakeRepository):
    def __init__(self, payload):
        super().__init__()
        self.parent_id = "parent-execution"
        self.child_id = "consumer-execution"
        self.payload = payload
        self.source_digest = hashlib.sha256(
            b"video\0input-bucket\0source/video.mp4"
        ).hexdigest()
        self.payload_digest = hashlib.sha256(payload).hexdigest()
        self.parent = {
            "id": self.parent_id,
            "job_id": "job-1",
            "task_family": "DOWNLOAD_INPUT",
            "state": "HANDED_OFF",
            "source_ref_sha256": self.source_digest,
            "handoff_sha256": self.payload_digest,
            "handoff_size_bytes": len(payload),
        }
        self.child = None
        self.consumer_state = "PENDING"
        self.consumer_results = {}
        self.source_reference = {
            "bucket_name": "input-bucket",
            "object_key": "source/video.mp4",
            "file_name": "video.mp4",
            "input_type": "video",
            "source_ref_sha256": self.source_digest,
        }

    def get_legacy_task_consumer(self, execution_id, consumer_key):
        if execution_id != self.parent_id or consumer_key != "playlist:0":
            return None
        return {
            "execution_id": self.parent_id,
            "consumer_key": consumer_key,
            "state": self.consumer_state,
            "execution_state": "HANDED_OFF",
        }

    def get_legacy_task_handoff(self, execution_id):
        if execution_id == self.parent_id:
            return {
                "execution": dict(self.parent),
                "scratch_records": [],
            }
        if self.child is not None and execution_id == self.child_id:
            return {
                "execution": dict(self.child),
                "scratch_records": [],
            }
        return None

    def get_legacy_task_source_reference(self, execution_id):
        if execution_id == self.parent_id:
            return dict(self.source_reference)
        return None

    def get_legacy_task_consumer_attempt(
            self, parent_execution_id, consumer_key):
        assert parent_execution_id == self.parent_id
        assert consumer_key == "playlist:0"
        return dict(self.child) if self.child is not None else None

    def assert_legacy_task_consumer_attempt_available(
            self, parent_execution_id, consumer_key):
        assert parent_execution_id == self.parent_id
        assert consumer_key == "playlist:0"
        return True

    def create_legacy_task_execution(
            self, job_id, stage_key, task_family, source_ref_sha256,
            consumer_parent_id=None, consumer_key=None):
        if self.child is None or self.child["state"] in (
                "FAILED", "CANCELLED"):
            stage_parts = stage_key.split(":")
            generation_text = (
                stage_parts[-2]
                if len(stage_parts) >= 5
                and re.fullmatch(r"[a-f0-9]{24}", stage_parts[-1])
                else stage_parts[-1]
            )
            self.child_id = "consumer-execution-{}".format(
                int(generation_text)
            )
            self.child = {
                "id": self.child_id,
                "job_id": job_id,
                "stage_key": stage_key,
                "task_family": task_family,
                "state": "PENDING",
                "attempt_generation": int(generation_text),
                "source_ref_sha256": source_ref_sha256,
                "handoff_sha256": None,
                "handoff_size_bytes": None,
            }
        else:
            self.assertEqual_child_identity(
                job_id, stage_key, task_family, source_ref_sha256
            )
        return dict(self.child)

    def assertEqual_child_identity(
            self, job_id, stage_key, task_family, source_ref_sha256):
        assert self.child["job_id"] == job_id
        assert self.child["stage_key"] == stage_key
        assert self.child["task_family"] == task_family
        assert self.child["source_ref_sha256"] == source_ref_sha256

    def claim_legacy_task_execution(
            self, execution_id, worker_id, boot_id, process_identity,
            lease_ttl_seconds=300):
        if self.child is None or execution_id != self.child_id:
            raise AssertionError("unexpected consumer execution")
        if self.child["state"] not in ("PENDING", "ACTIVE", "HANDED_OFF"):
            raise AssertionError("consumer execution is not claimable")
        self.child["state"] = "ACTIVE"
        return {"lease_token": "consumer-lease-token"}

    def record_legacy_task_handoff_content(
            self, execution_id, lease_token, handoff_sha256,
            handoff_size_bytes):
        assert execution_id == self.child_id
        assert lease_token == "consumer-lease-token"
        self.child["handoff_sha256"] = handoff_sha256
        self.child["handoff_size_bytes"] = handoff_size_bytes
        return dict(self.child)

    def finish_legacy_task_execution(
            self, execution_id, lease_token, outcome, error_code=None):
        assert execution_id == self.child_id
        assert lease_token == "consumer-lease-token"
        self.child["state"] = outcome
        self.child["last_error_code"] = error_code
        return dict(self.child)

    def complete_legacy_task_consumer(
            self, execution_id, consumer_key, outcome, error_code=None):
        assert execution_id == self.parent_id
        assert consumer_key == "playlist:0"
        self.consumer_state = outcome
        return self.get_legacy_task_consumer(execution_id, consumer_key)

    def finish_legacy_task_consumer_attempt(
            self, parent_execution_id, consumer_key, consumer_execution_id,
            lease_token, outcome, error_code=None, task_id=None,
            result_sha256=None):
        assert parent_execution_id == self.parent_id
        assert consumer_key == "playlist:0"
        assert consumer_execution_id == self.child_id
        if outcome == "COMPLETE" and task_id is not None:
            prepared = self.get_legacy_task_consumer_result(task_id)
            assert prepared is not None
            assert prepared["result_sha256"] == result_sha256
        if lease_token is None:
            assert outcome == "COMPLETE"
            assert task_id
            assert self.child["stage_key"].endswith(
                ":" + legacy_task_scratch_module.legacy_task_consumer_task_id_digest(task_id)
            )
            assert result_sha256 and len(result_sha256) == 64
            assert self.child["state"] in ("ACTIVE", "FAILED", "COMPLETE")
        else:
            assert lease_token == "consumer-lease-token"
            assert self.child["state"] == "ACTIVE"
        self.child["state"] = (
            "FAILED" if outcome == "RETRYABLE" else outcome
        )
        self.child["last_error_code"] = error_code
        for record in self.records.values():
            if record["state"] == "ACTIVE":
                record["state"] = "CLEANUP_PENDING"
        if outcome != "RETRYABLE":
            self.consumer_state = outcome
        consumer = self.get_legacy_task_consumer(
            parent_execution_id, consumer_key
        )
        return {
            "execution_state": "HANDED_OFF",
            "pending_count": 1 if outcome == "RETRYABLE" else 0,
            "terminal": outcome != "RETRYABLE",
            "consumer": consumer,
        }


class FakeS3Service:
    def __init__(self, payload=b"video-data", result=True):
        self.payload = payload
        self.result = result

    def download_to_fileobj(
            self, object_key, fileobj, bucket_name=None, callback=None):
        if self.result:
            fileobj.write(self.payload)
            if callback is not None:
                callback(len(self.payload))
        return self.result


class FakeHeartbeat:
    def __init__(self):
        self.asserted = 0
        self.progress = 0
        self.started = 0
        self.stopped = 0

    def start_background_renewal(self):
        self.started += 1
        return True

    def stop_background_renewal(self):
        self.stopped += 1
        return True

    def assert_owned(self):
        self.asserted += 1
        return True

    def on_progress(self, *_args, **_kwargs):
        self.progress += 1
        return True


class LegacyTaskScratchSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root_path = self.temp.name
        self.repository = FakeRepository()
        self.session = LegacyTaskScratchSession(
            self.repository,
            self.root_path,
            "worker-a",
            "boot-a",
            {
                "pid": 4242,
                "start_ticks": 123456,
                "pid_namespace_inode": 30,
            },
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_download_verifies_and_hands_off_private_file(self):
        payload = b"video-data"
        result = self.session.download(
            self.repository.execution["id"],
            "lease-token",
            FakeS3Service(payload),
            "input-bucket",
            "source/video.mp4",
            "video.mp4",
            len(payload),
        )

        self.assertEqual(result["execution"]["state"], "HANDED_OFF")
        self.assertEqual(result["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(result["size_bytes"], len(payload))
        self.assertTrue(os.path.isfile(result["file_path"]))
        with open(result["file_path"], "rb") as source:
            self.assertEqual(source.read(), payload)
        self.assertEqual(
            self.session.verify_handoff(
                self.repository.execution["id"], "video.mp4"
            ),
            result["file_path"],
        )

    def test_download_can_defer_handoff_until_analysis_completes(self):
        payload = b"video-data"
        result = self.session.download(
            self.repository.execution["id"],
            "lease-token",
            FakeS3Service(payload),
            "input-bucket",
            "source/video.mp4",
            "video.mp4",
            len(payload),
            complete_handoff=False,
        )

        self.assertIsNone(result["execution"])
        self.assertEqual(self.repository.execution["state"], "ACTIVE")
        self.assertEqual(result["sha256"], hashlib.sha256(payload).hexdigest())
        self.repository.complete_legacy_task_handoff(
            self.repository.execution["id"],
            "lease-token",
            result["sha256"],
            result["size_bytes"],
        )
        self.assertEqual(self.repository.execution["state"], "HANDED_OFF")

    def test_consumer_handoff_refetches_on_worker_and_keeps_capabilities_local(self):
        payload = b"video-data"
        repository = FakeConsumerRepository(payload)
        session = LegacyTaskScratchSession(
            repository,
            self.root_path,
            "worker-b",
            "boot-b",
            {
                "pid": 5353,
                "start_ticks": 223457,
                "pid_namespace_inode": 32,
            },
        )
        with patch(
                "video_streaming.execution.legacy_task_scratch.LegacyTaskExecutionHeartbeat",
                return_value=FakeHeartbeat()):
            handoff = session.acquire_consumer_handoff(
                repository.parent_id,
                "playlist:0",
                FakeS3Service(payload),
                attempt_generation=0,
            )

        self.assertEqual(handoff.file_path and os.path.basename(handoff.file_path),
                         "video.mp4")
        self.assertEqual(repository.child["state"], "ACTIVE")
        self.assertEqual(handoff.heartbeat.started, 1)
        self.assertEqual(handoff.heartbeat.stopped, 0)
        self.assertEqual(repository.child["handoff_sha256"], repository.payload_digest)
        self.assertEqual(repository.consumer_state, "PENDING")
        self.assertNotIn("source/video.mp4", repr(handoff))
        self.assertNotIn("consumer-lease-token", repr(handoff))
        with self.assertRaises(TypeError):
            pickle.dumps(handoff)

        completed = session.finish_consumer_handoff(handoff, "COMPLETE")
        self.assertEqual(completed["execution_state"], "HANDED_OFF")
        self.assertEqual(completed["pending_count"], 0)
        self.assertTrue(completed["terminal"])
        self.assertEqual(repository.child["state"], "COMPLETE")
        self.assertEqual(handoff.heartbeat.stopped, 1)
        self.assertTrue(all(
            record["state"] == "CLEANUP_PENDING"
            for record in repository.records.values()
        ))

    def test_success_recovery_is_idempotent_for_original_handoff(self):
        repository = FakeConsumerRepository(b"video-data")
        session = LegacyTaskScratchSession(
            repository,
            self.root_path,
            "worker-c",
            "boot-c",
            {
                "pid": 5359,
                "start_ticks": 223463,
                "pid_namespace_inode": 33,
            },
        )
        with patch(
                "video_streaming.execution.legacy_task_scratch.LegacyTaskExecutionHeartbeat",
                return_value=FakeHeartbeat()):
            handoff = session.acquire_consumer_handoff(
                repository.parent_id,
                "playlist:0",
                FakeS3Service(b"video-data"),
                attempt_generation=0,
                task_id="task-result-recovery-123",
            )

        prepared_result = repository.store_legacy_task_consumer_result(
            "task-result-recovery-123",
            {"file_path": "/worker-private/playlist.m3u8"},
        )
        repository.finish_legacy_task_consumer_attempt(
            repository.parent_id,
            "playlist:0",
            handoff.execution_id,
            None,
            "COMPLETE",
            task_id="task-result-recovery-123",
            result_sha256=prepared_result["result_sha256"],
        )
        consumer = session.finish_consumer_handoff(handoff, "COMPLETE")

        self.assertEqual(repository.consumer_state, "COMPLETE")
        self.assertEqual(repository.child["state"], "COMPLETE")
        self.assertEqual(handoff.heartbeat.stopped, 1)
        self.assertTrue(handoff._finished)

    def test_retryable_consumer_failure_keeps_parent_consumer_pending(self):
        payload = b"video-data"
        repository = FakeConsumerRepository(payload)
        session = LegacyTaskScratchSession(
            repository,
            self.root_path,
            "worker-b",
            "boot-b",
            {
                "pid": 5354,
                "start_ticks": 223458,
                "pid_namespace_inode": 32,
            },
        )
        with patch(
                "video_streaming.execution.legacy_task_scratch.LegacyTaskExecutionHeartbeat",
                return_value=FakeHeartbeat()):
            handoff = session.acquire_consumer_handoff(
                repository.parent_id,
                "playlist:0",
                FakeS3Service(payload),
                attempt_generation=0,
            )
        pending = session.finish_consumer_handoff(
            handoff, "RETRYABLE", error_code="s3_timeout"
        )
        self.assertEqual(pending["execution_state"], "HANDED_OFF")
        self.assertEqual(pending["pending_count"], 1)
        self.assertFalse(pending["terminal"])
        self.assertEqual(repository.child["state"], "FAILED")
        self.assertTrue(all(
            record["state"] == "CLEANUP_PENDING"
            for record in repository.records.values()
        ))

        with patch(
                "video_streaming.execution.legacy_task_scratch.LegacyTaskExecutionHeartbeat",
                return_value=FakeHeartbeat()):
            retried = session.acquire_consumer_handoff(
                repository.parent_id,
                "playlist:0",
                FakeS3Service(payload),
                attempt_generation=0,
            )
        self.assertNotEqual(retried.execution_id, handoff.execution_id)
        self.assertTrue(repository.child["stage_key"].endswith(":1"))
        self.assertEqual(repository.child["attempt_generation"], 1)
        self.assertEqual(repository.consumer_state, "PENDING")

    def test_worker_loss_leaves_consumer_pending_and_scratch_owned(self):
        payload = b"video-data"
        repository = FakeConsumerRepository(payload)
        session = LegacyTaskScratchSession(
            repository,
            self.root_path,
            "worker-b",
            "boot-b",
            {
                "pid": 5356,
                "start_ticks": 223460,
                "pid_namespace_inode": 32,
            },
        )
        with patch(
                "video_streaming.execution.legacy_task_scratch.LegacyTaskExecutionHeartbeat",
                return_value=FakeHeartbeat()):
            handoff = session.acquire_consumer_handoff(
                repository.parent_id,
                "playlist:0",
                FakeS3Service(payload),
                attempt_generation=0,
            )
        # Simulate the worker disappearing before its terminal callback.
        self.assertEqual(repository.child["state"], "ACTIVE")
        self.assertEqual(repository.consumer_state, "PENDING")
        self.assertTrue(all(
            record["state"] == "ACTIVE"
            for record in repository.records.values()
        ))
        self.assertTrue(handoff.lease_token)

    def test_consumer_refetch_rejects_same_size_content_mismatch(self):
        repository = FakeConsumerRepository(b"video-data")
        session = LegacyTaskScratchSession(
            repository,
            self.root_path,
            "worker-b",
            "boot-b",
            {
                "pid": 5357,
                "start_ticks": 223461,
                "pid_namespace_inode": 32,
            },
        )
        with patch(
                "video_streaming.execution.legacy_task_scratch.LegacyTaskExecutionHeartbeat",
                return_value=FakeHeartbeat()):
            with self.assertRaises(LegacyTaskScratchDownloadError):
                session.acquire_consumer_handoff(
                    repository.parent_id,
                    "playlist:0",
                    FakeS3Service(b"VIDEO-DATA"),
                    attempt_generation=0,
                )
        self.assertEqual(repository.child["state"], "FAILED")
        self.assertEqual(repository.consumer_state, "FAILED")
        self.assertTrue(all(
            record["state"] == "CLEANUP_PENDING"
            for record in repository.records.values()
        ))

    def test_terminal_refetch_failure_finishes_parent_consumer_atomically(self):
        repository = FakeConsumerRepository(b"video-data")
        session = LegacyTaskScratchSession(
            repository,
            self.root_path,
            "worker-b",
            "boot-b",
            {
                "pid": 5358,
                "start_ticks": 223462,
                "pid_namespace_inode": 32,
            },
        )
        with patch(
                "video_streaming.execution.legacy_task_scratch.LegacyTaskExecutionHeartbeat",
                return_value=FakeHeartbeat()):
            with self.assertRaises(LegacyTaskScratchDownloadError):
                session.acquire_consumer_handoff(
                    repository.parent_id,
                    "playlist:0",
                    FakeS3Service(result=False),
                    attempt_generation=0,
                )

        self.assertEqual(repository.child["state"], "FAILED")
        self.assertEqual(repository.consumer_state, "FAILED")
        self.assertTrue(all(
            record["state"] == "CLEANUP_PENDING"
            for record in repository.records.values()
        ))

    def test_completed_consumer_duplicate_is_not_reacquired(self):
        repository = FakeConsumerRepository(b"video-data")
        repository.consumer_state = "COMPLETE"
        session = LegacyTaskScratchSession(
            repository,
            self.root_path,
            "worker-b",
            "boot-b",
            {
                "pid": 5355,
                "start_ticks": 223459,
                "pid_namespace_inode": 32,
            },
        )
        with self.assertRaises(LegacyTaskConsumerAlreadyComplete):
            session.acquire_consumer_handoff(
                repository.parent_id,
                "playlist:0",
                FakeS3Service(b"video-data"),
                attempt_generation=1,
            )

    def test_source_reference_hash_is_stable_and_scoped(self):
        first = source_reference_sha256(
            "input-bucket", "source/video.mp4", "video"
        )
        self.assertEqual(
            first,
            source_reference_sha256(
                "input-bucket", "source/video.mp4", "video"
            ),
        )
        self.assertNotEqual(
            first,
            source_reference_sha256(
                "other-bucket", "source/video.mp4", "video"
            ),
        )
        self.assertNotEqual(
            first,
            source_reference_sha256(
                "input-bucket", "source/video.mp4", "watermark"
            ),
        )

    def test_handoff_is_not_reused_from_another_worker_or_boot(self):
        payload = b"video-data"
        result = self.session.download(
            self.repository.execution["id"],
            "lease-token",
            FakeS3Service(payload),
            "input-bucket",
            "source/video.mp4",
            "video.mp4",
            len(payload),
        )
        remote_worker = LegacyTaskScratchSession(
            self.repository,
            self.root_path,
            "worker-b",
            "boot-b",
            {
                "pid": 5252,
                "start_ticks": 223456,
                "pid_namespace_inode": 31,
            },
        )
        self.assertIsNone(
            remote_worker.verify_handoff(
                self.repository.execution["id"], "video.mp4"
            )
        )
        self.assertTrue(os.path.isfile(result["file_path"]))

    def test_download_size_mismatch_fails_execution_and_schedules_cleanup(self):
        with self.assertRaises(LegacyTaskScratchDownloadError):
            self.session.download(
                self.repository.execution["id"],
                "lease-token",
                FakeS3Service(b"short"),
                "input-bucket",
                "source/video.mp4",
                "video.mp4",
                100,
            )

        self.assertEqual(self.repository.execution["state"], "FAILED")
        self.assertEqual(
            self.repository.execution["last_error_code"],
            "input_download_failed",
        )
        self.assertTrue(
            all(
                record["state"] == "CLEANUP_PENDING"
                for record in self.repository.records.values()
            )
        )

    def test_download_renews_lease_during_transfer_and_before_handoff(self):
        heartbeat = FakeHeartbeat()
        payload = b"video-data"
        result = self.session.download(
            self.repository.execution["id"],
            "lease-token",
            FakeS3Service(payload),
            "input-bucket",
            "source/video.mp4",
            "video.mp4",
            len(payload),
            heartbeat=heartbeat,
        )

        self.assertEqual(result["execution"]["state"], "HANDED_OFF")
        self.assertEqual(heartbeat.progress, 1)
        self.assertEqual(heartbeat.asserted, 3)

    def test_handoff_content_mismatch_fails_closed(self):
        payload = b"video-data"
        result = self.session.download(
            self.repository.execution["id"],
            "lease-token",
            FakeS3Service(payload),
            "input-bucket",
            "source/video.mp4",
            "video.mp4",
            len(payload),
        )
        with open(result["file_path"], "wb") as target:
            target.write(b"tampered")

        with self.assertRaises(ScratchPathIdentityError):
            self.session.verify_handoff(
                self.repository.execution["id"], "video.mp4"
            )


class LegacyTaskConsumerPreparedResultTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root_path = self.tempdir.name

    def test_consumer_completion_requires_prepared_result_record(self):
        repository = FakeConsumerRepository(b"video-data")
        session = LegacyTaskScratchSession(
            repository,
            self.root_path,
            "worker-result",
            "boot-result",
            {
                "pid": 5360,
                "start_ticks": 223464,
                "pid_namespace_inode": 34,
            },
        )
        heartbeat = FakeHeartbeat()
        with patch(
                "video_streaming.execution.legacy_task_scratch.LegacyTaskExecutionHeartbeat",
                return_value=heartbeat):
            handoff = session.acquire_consumer_handoff(
                repository.parent_id,
                "playlist:0",
                FakeS3Service(b"video-data"),
                attempt_generation=0,
                task_id="task-result-required",
            )

        with self.assertRaises(LegacyTaskScratchDownloadError):
            session.finish_consumer_handoff(handoff, "COMPLETE")

        self.assertEqual(repository.consumer_state, "PENDING")
        self.assertEqual(repository.child["state"], "ACTIVE")
        self.assertEqual(heartbeat.stopped, 1)

    def test_consumer_completion_commits_after_prepared_result(self):
        repository = FakeConsumerRepository(b"video-data")
        session = LegacyTaskScratchSession(
            repository,
            self.root_path,
            "worker-result",
            "boot-result",
            {
                "pid": 5361,
                "start_ticks": 223465,
                "pid_namespace_inode": 35,
            },
        )
        heartbeat = FakeHeartbeat()
        task_id = "task-result-ready"
        with patch(
                "video_streaming.execution.legacy_task_scratch.LegacyTaskExecutionHeartbeat",
                return_value=heartbeat):
            handoff = session.acquire_consumer_handoff(
                repository.parent_id,
                "playlist:0",
                FakeS3Service(b"video-data"),
                attempt_generation=0,
                task_id=task_id,
            )
        repository.store_legacy_task_consumer_result(
            task_id, {"file_path": "/worker-private/playlist.m3u8"}
        )

        consumer = session.finish_consumer_handoff(handoff, "COMPLETE")

        self.assertEqual(repository.consumer_state, "COMPLETE")
        self.assertEqual(repository.child["state"], "COMPLETE")
        self.assertEqual(heartbeat.stopped, 1)


class ConsumerHandoffMixinBase:
    def __call__(self, *args, **kwargs):
        self.called_kwargs = dict(kwargs)
        if self.raise_error is not None:
            raise self.raise_error
        return dict(kwargs)

    def on_success(self, retval, task_id, args, kwargs):
        self.success_hook_called = True

    def after_return(self, status, retval, task_id, args, kwargs, einfo):
        self.after_return_called = True

    def retry(self, exc=None, **kwargs):
        if exc is not None:
            raise exc
        raise Retry()


class ConsumerHandoffMixinTask(
        LegacyTaskConsumerHandoffMixin, ConsumerHandoffMixinBase):
    legacy_input_consumer_bindings = (
        ("legacy_video_execution_id", "legacy_video_consumer_key", "video_path"),
        ("legacy_watermark_execution_id", "legacy_watermark_consumer_key", "watermark_path"),
    )

    def __init__(self, raise_error=None, forced=False):
        self.request = SimpleNamespace(id="task-1", retries=0, called_directly=True)
        self.s3_service = object()
        self.backend = Mock()
        self.logger = Mock()
        self.raise_error = raise_error
        self.forced = forced
        self.called_kwargs = None

    def is_forced_to_stop(self, _request_id):
        return self.forced

    def is_output_forced_to_stop(self, _request_id, _output_id):
        return False


class LegacyTaskConsumerHandoffMixinTests(unittest.TestCase):
    def setUp(self):
        self.repository = Mock()
        self.repository.get_legacy_task_consumer.return_value = {
            "state": "PENDING",
        }
        self.repository.get_legacy_task_consumer_result.return_value = None
        self.repository.store_legacy_task_consumer_result.return_value = {
            "result_sha256": "a" * 64
        }
        self.session = Mock()
        self.handoff = SimpleNamespace(
            file_path="/worker-private/video.mp4",
            parent_execution_id="input-execution",
            consumer_key="p0",
            execution_id="child-execution",
            heartbeat=FakeHeartbeat(),
        )
        self.session.acquire_consumer_handoff.return_value = self.handoff

    def _patch_session(self):
        return (
            patch.object(
                legacy_task_scratch_module,
                "get_workflow_repository",
                return_value=self.repository,
            ),
            patch.object(
                legacy_task_scratch_module,
                "current_legacy_task_scratch_session",
                return_value=self.session,
            ),
        )

    def test_disabled_flag_preserves_legacy_output_consumer_arguments(self):
        task = ConsumerHandoffMixinTask()
        repo_patch, session_patch = self._patch_session()
        legacy_kwargs = {
            "request_id": "job-1",
            "output_id": "p0",
            "video_path": "/legacy/inputs/video.mp4",
            "watermark_path": "/legacy/inputs/watermark.png",
            "output_path": "/legacy/outputs/p0",
        }

        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             repo_patch, session_patch:
            result = task(**legacy_kwargs)

        self.assertEqual(result, legacy_kwargs)
        self.assertEqual(task.called_kwargs, legacy_kwargs)
        self.repository.get_legacy_task_consumer.assert_not_called()
        self.repository.get_legacy_task_consumer_result.assert_not_called()
        self.session.acquire_consumer_handoff.assert_not_called()
        self.session.finish_consumer_handoff.assert_not_called()

    def test_in_flight_output_consumer_uses_scratch_when_flag_is_disabled(self):
        task = ConsumerHandoffMixinTask()
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \\
             repo_patch, session_patch:
            result = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )

        self.assertEqual(result["video_path"], self.handoff.file_path)
        self.assertNotIn("legacy_video_execution_id", task.called_kwargs)
        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "PROCESSING_COMPLETE"
        )

    def test_injects_worker_local_path_and_finishes_after_success(self):
        task = ConsumerHandoffMixinTask()
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            result = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )

        self.assertEqual(result["video_path"], self.handoff.file_path)
        self.assertNotIn("legacy_video_execution_id", task.called_kwargs)
        self.assertNotIn("legacy_video_consumer_key", task.called_kwargs)
        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "PROCESSING_COMPLETE"
        )

    def test_consumer_result_is_durable_before_completion(self):
        task = ConsumerHandoffMixinTask()
        task.request.called_directly = False
        task.backend.get_task_meta.return_value = {"status": "PENDING"}
        call_order = []

        def store_result(*args, **kwargs):
            call_order.append("store")
            return {"result_sha256": "a" * 64}

        def finish_consumer(*args, **kwargs):
            call_order.append("finish")

        self.repository.store_legacy_task_consumer_result.side_effect = store_result
        self.session.finish_consumer_handoff.side_effect = finish_consumer
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            result = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )

        self.repository.store_legacy_task_consumer_result.assert_called_once_with(
            "task-1",
            result,
            consumer_bindings=[{
                "parent_execution_id": "input-execution",
                "consumer_key": "p0",
                "child_execution_id": "child-execution",
            }],
        )
        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "PROCESSING_COMPLETE"
        )
        self.assertEqual(call_order, ["store", "finish"])

    def test_after_return_deletes_result_only_after_backend_success(self):
        task = ConsumerHandoffMixinTask()
        task.request.called_directly = False
        task.backend.get_task_meta.side_effect = [
            {"status": "PENDING"},
            {"status": "SUCCESS"},
        ]
        self.repository.get_legacy_task_consumer_result.side_effect = [
            None,
            {
                "result_sha256": "a" * 64,
                "consumer_bindings": [{
                    "parent_execution_id": "input-execution",
                    "consumer_key": "p0",
                    "child_execution_id": "child-execution",
                }],
            },
        ]
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            result = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )
            self.session.finish_consumer_handoff.assert_called_once_with(
                self.handoff, "PROCESSING_COMPLETE"
            )
            task.after_return("SUCCESS", result, "task-1", (), {}, None)

        self.repository.finish_legacy_task_consumer_attempt.assert_called_once_with(
            "input-execution",
            "p0",
            "child-execution",
            None,
            "COMPLETE",
            task_id="task-1",
            result_sha256="a" * 64,
        )
        self.repository.delete_legacy_task_consumer_result.assert_called_once_with(
            "task-1", result_sha256="a" * 64
        )
        self.assertTrue(task.after_return_called)

    def test_after_return_retries_when_consumer_finalization_fails(self):
        task = ConsumerHandoffMixinTask()
        task.request.called_directly = False
        task.backend.get_task_meta.return_value = {"status": "SUCCESS"}
        self.repository.get_legacy_task_consumer_result.return_value = {
            "result_sha256": "a" * 64,
            "consumer_bindings": [{
                "parent_execution_id": "input-execution",
                "consumer_key": "p0",
                "child_execution_id": "child-execution",
            }],
        }
        self.repository.finish_legacy_task_consumer_attempt.side_effect = RuntimeError(
            "temporary finalization failure"
        )
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaises(RuntimeError):
                task.after_return("SUCCESS", {"ok": True}, "task-1", (), {}, None)

        self.repository.delete_legacy_task_consumer_result.assert_not_called()
        self.assertEqual(task.request.retries, 0)
        self.assertTrue(task.logger.exception.called)

    def test_in_flight_output_after_return_finalizes_when_flag_is_disabled(self):
        task = ConsumerHandoffMixinTask()
        task.request.called_directly = False
        task.backend.get_task_meta.return_value = {"status": "SUCCESS"}
        self.repository.get_legacy_task_consumer_result.return_value = {
            "result_sha256": "a" * 64,
            "consumer_bindings": [{
                "parent_execution_id": "input-execution",
                "consumer_key": "p0",
                "child_execution_id": "child-execution",
            }],
        }
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \\
             patch.object(
                legacy_task_scratch_module,
                "get_workflow_repository",
                return_value=self.repository):
            task.after_return(
                "SUCCESS",
                {"ok": True},
                "task-1",
                (),
                {
                    "legacy_video_execution_id": "input-execution",
                    "legacy_video_consumer_key": "p0",
                },
                None,
            )

        self.repository.finish_legacy_task_consumer_attempt.assert_called_once_with(
            "input-execution",
            "p0",
            "child-execution",
            None,
            "COMPLETE",
            task_id="task-1",
            result_sha256="a" * 64,
        )
        self.repository.delete_legacy_task_consumer_result.assert_called_once_with(
            "task-1", result_sha256="a" * 64
        )

    def test_scratch_disabled_after_return_does_not_access_backend_or_repository(self):
        task = ConsumerHandoffMixinTask()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.object(
                legacy_task_scratch_module,
                "get_workflow_repository",
            ) as get_repository:
            task.after_return("SUCCESS", {"ok": True}, "task-1", (), {}, None)

        task.backend.get_task_meta.assert_not_called()
        get_repository.assert_not_called()
        self.assertTrue(task.after_return_called)

    def test_pending_consumer_replays_prepared_result_without_rerunning_task(self):
        task = ConsumerHandoffMixinTask()
        cached_result = {"directory": "/durable/output/playlist"}
        self.repository.get_legacy_task_consumer_result.return_value = {
            "result": cached_result,
            "result_sha256": "a" * 64,
        }
        self.repository.get_legacy_task_consumer_attempt.return_value = {
            "id": "child-execution",
            "stage_key": "legacy-consumer:parent:consumer:0:{}".format(
                legacy_task_scratch_module.legacy_task_consumer_task_id_digest(
                    "task-1"
                )
            ),
            "state": "COMPLETE",
        }
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            result = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )

        self.assertEqual(result, cached_result)
        self.assertIsNone(task.called_kwargs)
        self.session.acquire_consumer_handoff.assert_not_called()
        self.repository.finish_legacy_task_consumer_attempt.assert_not_called()
        self.repository.delete_legacy_task_consumer_result.assert_not_called()

    def test_backend_success_reconstructs_missing_prepared_result_bindings(self):
        task = ConsumerHandoffMixinTask()
        task.request.called_directly = False
        result = {"directory": "/durable/output/playlist"}
        task.backend.get_task_meta.return_value = {
            "status": "SUCCESS",
            "result": result,
        }
        task_digest = legacy_task_scratch_module.legacy_task_consumer_task_id_digest(
            "task-1"
        )
        self.repository.get_legacy_task_consumer_attempt.return_value = {
            "id": "child-execution",
            "state": "COMPLETE",
            "stage_key": "legacy-consumer:parent:consumer:0:{}".format(
                task_digest
            ),
        }
        binding = {
            "parent_execution_id": "input-execution",
            "consumer_key": "p0",
            "child_execution_id": "child-execution",
        }
        self.repository.store_legacy_task_consumer_result.return_value = {
            "result": result,
            "result_sha256": "a" * 64,
            "consumer_bindings": [binding],
        }
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            returned = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )

        self.assertEqual(returned, result)
        self.repository.store_legacy_task_consumer_result.assert_called_once_with(
            "task-1", result, consumer_bindings=[binding]
        )
        self.repository.finish_legacy_task_consumer_attempt.assert_called_once_with(
            "input-execution",
            "p0",
            "child-execution",
            None,
            "COMPLETE",
            task_id="task-1",
            result_sha256="a" * 64,
        )
        self.repository.delete_legacy_task_consumer_result.assert_called_once_with(
            "task-1", result_sha256="a" * 64
        )

    def test_prepared_result_database_failure_retries_without_terminal_failure(self):
        task = ConsumerHandoffMixinTask()
        task.request.called_directly = False
        database_error = SQLAlchemyError("database temporarily unavailable")
        self.repository.store_legacy_task_consumer_result.side_effect = database_error
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaises(SQLAlchemyError):
                task(
                    request_id="job-1",
                    output_id="p0",
                    legacy_video_execution_id="input-execution",
                    legacy_video_consumer_key="p0",
                )

        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "RETRYABLE", error_code="consumer_task_retryable"
        )

    def test_prepared_result_reclaims_active_child_before_replay(self):
        task = ConsumerHandoffMixinTask()
        cached_result = {"directory": "/durable/output/playlist"}
        self.repository.get_legacy_task_consumer_result.return_value = {
            "result": cached_result,
            "result_sha256": "a" * 64,
        }
        self.repository.get_legacy_task_consumer_attempt.return_value = {
            "id": "child-execution",
            "state": "ACTIVE",
            "stage_key": "legacy-consumer:parent:consumer:0:{}".format(
                legacy_task_scratch_module.legacy_task_consumer_task_id_digest(
                    "task-1"
                )
            ),
        }
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            result = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )

        self.assertEqual(result, cached_result)
        self.session.acquire_consumer_handoff.assert_called_once_with(
            "input-execution",
            "p0",
            task.s3_service,
            attempt_generation=0,
            task_id="task-1",
        )
        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "PROCESSING_COMPLETE"
        )
        self.repository.finish_legacy_task_consumer_attempt.assert_not_called()

    def test_exhausted_lease_retry_is_terminal_failure(self):
        task = ConsumerHandoffMixinTask(raise_error=AttemptLeaseLost("lease lost"))
        task.request.retries = settings.TASK_RETRY_FFMPEG_COMMAND_MAX
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaises(AttemptLeaseLost):
                task(
                    request_id="job-1",
                    output_id="p0",
                    legacy_video_execution_id="input-execution",
                    legacy_video_consumer_key="p0",
                )

        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "FAILED", error_code="consumer_task_failed"
        )

    def test_retry_exception_keeps_consumer_pending(self):
        task = ConsumerHandoffMixinTask(raise_error=Retry())
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaises(Retry):
                task(
                    request_id="job-1",
                    output_id="p0",
                    legacy_video_execution_id="input-execution",
                    legacy_video_consumer_key="p0",
                )

        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "RETRYABLE", error_code="consumer_task_retryable"
        )

    def test_terminal_failure_finishes_consumer_as_failed(self):
        task = ConsumerHandoffMixinTask(
            raise_error=RuntimeError("render failed")
        )
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaises(RuntimeError):
                task(
                    request_id="job-1",
                    output_id="p0",
                    legacy_video_execution_id="input-execution",
                    legacy_video_consumer_key="p0",
                )

        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "FAILED", error_code="consumer_task_failed"
        )

    def test_cancellation_finishes_consumer_as_cancelled(self):
        task = ConsumerHandoffMixinTask(raise_error=Ignore(), forced=True)
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaises(Ignore):
                task(
                    request_id="job-1",
                    output_id="p0",
                    legacy_video_execution_id="input-execution",
                    legacy_video_consumer_key="p0",
                )

        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "CANCELLED"
        )

    def test_retry_exhaustion_marks_consumer_failed(self):
        task = ConsumerHandoffMixinTask(
            raise_error=AttemptLeaseLost("lease expired")
        )
        task.request.retries = settings.TASK_RETRY_FFMPEG_COMMAND_MAX
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaises(AttemptLeaseLost):
                task(
                    request_id="job-1",
                    output_id="p0",
                    legacy_video_execution_id="input-execution",
                    legacy_video_consumer_key="p0",
                )

        self.session.finish_consumer_handoff.assert_called_once_with(
            self.handoff, "FAILED", error_code="consumer_task_failed"
        )

    def test_transient_finalization_failure_retries_without_rerunning_task(self):
        task = ConsumerHandoffMixinTask()
        self.session.finish_consumer_handoff.side_effect = [
            SQLAlchemyError("temporary database failure"),
            {"terminal": True},
        ]
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            result = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )

        self.assertEqual(result["video_path"], self.handoff.file_path)
        self.session.finish_consumer_handoff.assert_called_with(
            self.handoff, "PROCESSING_COMPLETE"
        )
        self.assertEqual(
            self.session.finish_consumer_handoff.call_count, 2
        )

    def test_finalization_retry_replays_prepared_result_without_media_rerun(self):
        task = ConsumerHandoffMixinTask()
        task.backend.get_task_meta.return_value = {"status": "PENDING"}
        self.session.finish_consumer_handoff.side_effect = [
            SQLAlchemyError("temporary database failure"),
            SQLAlchemyError("temporary database failure"),
            SQLAlchemyError("temporary database failure"),
        ]
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaises(SQLAlchemyError):
                task(
                    request_id="job-1",
                    output_id="p0",
                    legacy_video_execution_id="input-execution",
                    legacy_video_consumer_key="p0",
                )

            prepared_result = {
                "video_path": self.handoff.file_path,
            }
            self.repository.get_legacy_task_consumer_result.return_value = {
                "result": prepared_result,
                "result_sha256": "a" * 64,
            }
            self.repository.get_legacy_task_consumer_attempt.return_value = {
                "id": "child-execution",
                "state": "COMPLETE",
                "stage_key": "legacy-consumer:parent:consumer:0:{}".format(
                    legacy_task_scratch_module.legacy_task_consumer_task_id_digest(
                        "task-1"
                    )
                ),
            }
            task.called_kwargs = None
            replayed = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )

        self.assertEqual(replayed, prepared_result)
        self.assertIsNone(task.called_kwargs)
        self.session.acquire_consumer_handoff.assert_called_once()
        self.repository.finish_legacy_task_consumer_attempt.assert_not_called()

    def test_finalization_failure_does_not_return_task_success(self):
        task = ConsumerHandoffMixinTask()
        self.session.finish_consumer_handoff.side_effect = RuntimeError(
            "database unavailable"
        )
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaisesRegex(RuntimeError, "database unavailable"):
                task(
                    request_id="job-1",
                    output_id="p0",
                    legacy_video_execution_id="input-execution",
                    legacy_video_consumer_key="p0",
                )

        self.session.finish_consumer_handoff.assert_called_once()
        self.assertEqual(self.handoff.heartbeat.stopped, 1)

    def test_watermark_transform_owns_video_and_watermark_separately(self):
        class WatermarkTask(ConsumerHandoffMixinTask):
            legacy_input_consumer_bindings = (
                ("legacy_video_execution_id", "legacy_video_consumer_key", "video_path"),
                ("legacy_watermark_execution_id", "legacy_watermark_consumer_key", "watermark_path"),
            )

        task = WatermarkTask()
        watermark_handoff = SimpleNamespace(
            file_path="/worker-private/watermark.png",
            parent_execution_id="watermark-execution",
            consumer_key="watermark-transform",
            execution_id="watermark-child",
        )
        self.session.acquire_consumer_handoff.side_effect = [
            self.handoff, watermark_handoff
        ]
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            result = task(
                request_id="job-1",
                output_id="watermarked-video-0",
                legacy_video_execution_id="video-execution",
                legacy_video_consumer_key="watermark-transform",
                legacy_watermark_execution_id="watermark-execution",
                legacy_watermark_consumer_key="watermark-transform",
            )

        self.assertEqual(result["video_path"], self.handoff.file_path)
        self.assertEqual(result["watermark_path"], watermark_handoff.file_path)
        self.assertEqual(
            self.session.finish_consumer_handoff.call_count, 2
        )

    def test_worker_death_does_not_complete_consumer(self):
        task = ConsumerHandoffMixinTask(raise_error=SystemExit())
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            with self.assertRaises(SystemExit):
                task(
                    request_id="job-1",
                    output_id="p0",
                    legacy_video_execution_id="input-execution",
                    legacy_video_consumer_key="p0",
                )

        self.session.finish_consumer_handoff.assert_not_called()

    def test_duplicate_delivery_returns_cached_success_without_reacquiring(self):
        task = ConsumerHandoffMixinTask()
        self.repository.get_legacy_task_consumer.return_value = {
            "state": "COMPLETE",
        }
        cached_result = {"file_path": "/worker-private/result.mp4"}
        self.repository.get_legacy_task_consumer_result.return_value = {
            "result": cached_result,
            "result_sha256": "a" * 64,
        }
        self.repository.get_legacy_task_consumer_attempt.return_value = {
            "id": "child-execution",
            "stage_key": "legacy-consumer:parent:consumer:0:{}".format(
                legacy_task_scratch_module.legacy_task_consumer_task_id_digest(
                    "task-1"
                )
            ),
        }
        repo_patch, session_patch = self._patch_session()
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             repo_patch, session_patch:
            result = task(
                request_id="job-1",
                output_id="p0",
                legacy_video_execution_id="input-execution",
                legacy_video_consumer_key="p0",
            )

        self.assertEqual(result, cached_result)
        self.session.acquire_consumer_handoff.assert_not_called()
        self.session.finish_consumer_handoff.assert_not_called()



if __name__ == "__main__":
    unittest.main()
