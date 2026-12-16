"""Unit tests for safe legacy task scratch sessions."""
import hashlib
import os
import tempfile
import unittest

from video_streaming.execution.legacy_task_scratch import (
    LegacyTaskScratchDownloadError,
    LegacyTaskScratchSession,
    source_reference_sha256,
)
from video_streaming.scratch_paths import ScratchPathIdentityError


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


if __name__ == "__main__":
    unittest.main()
