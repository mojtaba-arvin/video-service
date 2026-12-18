"""Tests for legacy task input metadata propagation."""
import importlib
import inspect
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from video_streaming import settings
from video_streaming.core.constants import CacheKeysTemplates
from video_streaming.ffmpeg.constants import InputType
from video_streaming.ffmpeg.tasks.download_input import download_input
from video_streaming.ffmpeg.tasks.inputs_funnel import inputs_funnel

from video_streaming.ffmpeg.tasks.check_input_key import check_input_key
from video_streaming.grpc.protos import streaming_pb2
from video_streaming.grpc.servicers.mixins.create_job import (
    CreateJobMixin,
    _rebind_request_id_in_canvas,
)
from video_streaming.ffmpeg.tasks.mixins.analyze_input import AnalyzeInputMixin
from video_streaming.ffmpeg.tasks.analyze_input import (
    analyze_input,
    _sanitize_ffprobe_output,
)

download_input_module = importlib.import_module(
    "video_streaming.ffmpeg.tasks.download_input"
)
inputs_funnel_module = importlib.import_module(
    "video_streaming.ffmpeg.tasks.inputs_funnel"
)


class FakeCache:
    def __init__(self):
        self.values = {}

    def get(self, key, decode=True):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = str(value) if isinstance(value, int) else value
        return True


class FakeRequest:
    kwargs = {}


class FakeFunnelTask:
    def __init__(self):
        self.cache = FakeCache()
        self.request = FakeRequest()
        self.cache.set(
            CacheKeysTemplates.JOB_DETAILS.format(request_id="job-1"),
            {"total_inputs": 1},
        )

    def is_forced_to_stop(self, _request_id):
        return False

    def incr(self, _key, _request_id):
        return 1


class LegacyInputFunnelTests(unittest.TestCase):
    def test_durable_input_references_survive_funnel_aggregation(self):
        task = FakeFunnelTask()
        repository = Mock()
        task.cache.set(
            CacheKeysTemplates.JOB_DETAILS.format(request_id="job-1"),
            {
                "total_inputs": 1,
                "watermarked_outputs_ids": [],
                "no_watermarked_playlists_ids": ["playlist-0"],
                "no_watermarked_thumbnails_ids": [],
            },
        )
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.object(
                inputs_funnel_module,
                "get_workflow_repository",
                return_value=repository):
            result = inputs_funnel._orig_run.__func__(
                task,
                request_id="job-1",
                video_path="/private/video.mp4",
                legacy_video_execution_id="execution-video",
                legacy_video_consumer_keys=["playlist-0"],
                legacy_watermark_consumer_keys=[],
            )

        self.assertNotIn("video_path", result)
        self.assertNotIn("/private/video.mp4", task.cache.values.values())
        self.assertEqual(
            result["legacy_video_execution_id"], "execution-video"
        )
        repository.register_legacy_task_consumers.assert_called_once_with(
            "execution-video", ["playlist-0"]
        )
        self.assertFalse(any(
            "source/video.mp4" == value or "input-bucket" == value
            for value in result.values()
        ))
        self.assertFalse(any(
            "source/video.mp4" == value or "input-bucket" == value
            for value in task.cache.values.values()
        ))
        self.assertFalse(any(
            key.endswith(("_source_key", "_source_bucket", "_file_name",
                          "_handoff_sha256", "_handoff_size_bytes"))
            for key in result
        ))

    def test_check_input_key_resolves_source_from_opaque_execution_id(self):
        object_details = {"ContentLength": 4096, "ETag": '"abc"'}
        task = SimpleNamespace(
            request=SimpleNamespace(id="check-task-1", kwargs={}),
            primary_status=SimpleNamespace(CHECKING="checking", FAILED="failed"),
            stop_reason=SimpleNamespace(INPUT_VIDEO_ON_S3_IS_404_OR_403="missing"),
            error_messages=SimpleNamespace(INPUT_VIDEO_404_OR_403="missing"),
            check_input_key_requirements=Mock(),
            is_forced_to_stop=Mock(return_value=False),
            save_primary_status=Mock(),
            save_job_stop_reason=Mock(),
            get_object_details=Mock(return_value=object_details),
            incr_passed_checks=Mock(),
            raise_ignore=Mock(side_effect=AssertionError("unexpected ignore")),
        )
        repository = Mock()
        repository.get_legacy_task_source_reference.return_value = {
            "bucket_name": "input-bucket",
            "object_key": "source/video.mp4",
            "file_name": "video.mp4",
            "input_type": "video",
            "source_ref_sha256": "b" * 64,
        }
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.dict(
                check_input_key._orig_run.__globals__,
                {"get_workflow_repository": Mock(return_value=repository)}):
            result = check_input_key._orig_run.__func__(
                task,
                request_id="job-1",
                input_type=InputType.VIDEO_INPUT,
                legacy_video_execution_id="execution-1",
            )

        self.assertEqual(result, {"video_details": object_details})
        self.assertNotIn("source/video.mp4", result.values())
        self.assertNotIn("input-bucket", result.values())
        task.get_object_details.assert_called_once_with(
            "source/video.mp4", "input-bucket"
        )
        repository.get_legacy_task_source_reference.assert_called_once_with(
            "execution-1",
            allow_pending=True,
            allow_failed=True,
        )

    def test_download_result_contains_only_the_opaque_execution_identifier(self):
        task = SimpleNamespace(
            request=SimpleNamespace(id="task-1", kwargs={}),
            primary_status=SimpleNamespace(INPUTS_DOWNLOADING="downloading"),
            input_status=SimpleNamespace(
                PREPARATION_DOWNLOAD="preparing",
                DOWNLOADING_FINISHED="downloaded",
                INPUT_FAILED="failed",
            ),
            stop_reason=SimpleNamespace(INPUT_VIDEO_ON_S3_IS_404_OR_403="missing"),
            error_messages=SimpleNamespace(INPUT_VIDEO_404_OR_403="missing"),
            s3_service=object(),
            check_download_requirements=Mock(),
            is_forced_to_stop=Mock(return_value=False),
            save_primary_status=Mock(),
            save_input_status=Mock(),
            save_job_stop_reason=Mock(),
            incr_ready_inputs=Mock(),
            raise_ignore=Mock(side_effect=AssertionError("unexpected ignore")),
        )
        repository = Mock()
        repository.get_legacy_task_execution.return_value = {"state": "PENDING"}
        repository.get_legacy_task_source_reference.return_value = {
            "bucket_name": "input-bucket",
            "object_key": "source/video.mp4",
            "file_name": "video.mp4",
            "input_type": "video",
            "source_ref_sha256": "b" * 64,
        }
        repository.claim_legacy_task_execution.return_value = {
            "lease_token": "private-lease-token"
        }
        session = Mock()
        session.worker_id = "worker-a"
        session.boot_id = "boot-a"
        session.process_identity = {
            "pid": 4312,
            "start_ticks": 123512,
            "pid_namespace_inode": 40,
        }
        session.download.return_value = {
            "file_path": "/private/scratch/video.mp4",
            "sha256": "a" * 64,
            "size_bytes": 4096,
        }
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.dict(
                download_input._orig_run.__globals__,
                {"get_workflow_repository": Mock(return_value=repository)}), \
             patch.dict(
                download_input._orig_run.__globals__,
                {"current_legacy_task_scratch_session": Mock(return_value=session)}), \
             patch.dict(
                download_input._orig_run.__globals__,
                {"LegacyTaskExecutionHeartbeat": Mock()}), \
             patch.object(
                download_input._orig_run.__globals__["S3Service"],
                "get_object_size",
                return_value=4096), \
             patch.dict(
                download_input._orig_run.__globals__,
                {"S3DownloadCallback": Mock(return_value=SimpleNamespace(progress=None))}):
            result = download_input._orig_run.__func__(
                task,
                request_id="job-1",
                input_number=0,
                video_details={"ContentLength": 4096},
                input_type=InputType.VIDEO_INPUT,
                legacy_video_execution_id="execution-1",
            )

        self.assertEqual(result["legacy_video_execution_id"], "execution-1")
        self.assertNotIn("video_path", result)
        self.assertNotIn("/private/scratch/video.mp4", result.values())
        self.assertNotIn("source/video.mp4", result.values())
        self.assertNotIn("input-bucket", result.values())
        self.assertNotIn("private-lease-token", result.values())
        repository.get_legacy_task_source_reference.assert_called_once_with(
            "execution-1",
            allow_pending=True,
            allow_failed=True,
        )
        repository.set_legacy_task_source_reference.assert_not_called()
        repository.create_legacy_task_execution.assert_not_called()

    def test_download_retry_creates_new_execution_from_private_source_reference(self):
        repository = Mock()
        repository.get_legacy_task_execution.return_value = {
            "state": "FAILED",
            "source_ref_sha256": "b" * 64,
        }
        repository.get_legacy_task_execution_by_stage.return_value = None
        source_reference = {
            "bucket_name": "input-bucket",
            "object_key": "source/video.mp4",
            "file_name": "video.mp4",
            "input_type": "video",
            "source_ref_sha256": "b" * 64,
        }
        repository.get_legacy_task_source_reference.return_value = source_reference
        repository.create_legacy_task_execution.return_value = {
            "id": "retry-execution-2",
            "state": "PENDING",
        }
        repository.claim_legacy_task_execution.return_value = {
            "lease_token": "retry-lease-token"
        }
        task = SimpleNamespace(
            request=SimpleNamespace(
                id="celery-task-2",
                retries=2,
                kwargs={},
            ),
            primary_status=SimpleNamespace(INPUTS_DOWNLOADING="downloading"),
            input_status=SimpleNamespace(
                PREPARATION_DOWNLOAD="preparing",
                DOWNLOADING_FINISHED="downloaded",
                INPUT_FAILED="failed",
            ),
            stop_reason=SimpleNamespace(INPUT_VIDEO_ON_S3_IS_404_OR_403="missing"),
            error_messages=SimpleNamespace(INPUT_VIDEO_404_OR_403="missing"),
            s3_service=object(),
            check_download_requirements=Mock(),
            is_forced_to_stop=Mock(return_value=False),
            save_primary_status=Mock(),
            save_input_status=Mock(),
            save_job_stop_reason=Mock(),
            incr_ready_inputs=Mock(),
            raise_ignore=Mock(side_effect=AssertionError("unexpected ignore")),
        )
        session = Mock()
        session.worker_id = "worker"
        session.boot_id = "boot"
        session.process_identity = {
            "pid": 42,
            "start_ticks": 123,
            "pid_namespace_inode": 5,
        }
        session.download.return_value = {
            "file_path": "/private/scratch/video.mp4",
            "sha256": "a" * 64,
            "size_bytes": 4096,
        }
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             patch.object(
                download_input_module,
                "get_workflow_repository",
                return_value=repository), \
             patch.object(
                download_input_module,
                "current_legacy_task_scratch_session",
                return_value=session), \
             patch.object(
                download_input_module, "LegacyTaskExecutionHeartbeat"), \
             patch.object(
                download_input_module.S3Service,
                "get_object_size",
                return_value=4096), \
             patch.object(
                download_input_module,
                "S3DownloadCallback",
                return_value=SimpleNamespace(progress=None)):
            result = download_input._orig_run.__func__(
                task,
                request_id="job-1",
                input_number=0,
                video_details={"ContentLength": 4096},
                input_type=InputType.VIDEO_INPUT,
                legacy_video_execution_id="original-execution",
            )

        self.assertEqual(
            result,
            {"legacy_video_execution_id": "retry-execution-2"},
        )
        repository.create_legacy_task_execution.assert_called_once_with(
            "job-1",
            "legacy-input:video:0:download-retry:celery-task-2:2",
            "DOWNLOAD_INPUT",
            "b" * 64,
            source_reference=source_reference,
        )
        repository.clear_legacy_task_source_reference.assert_called_once_with(
            "original-execution"
        )
        session.download.assert_called_once()

    def test_download_retry_replay_returns_handoff_without_original_locator(self):
        repository = Mock()
        repository.get_legacy_task_execution.return_value = {
            "state": "FAILED",
            "source_ref_sha256": "b" * 64,
        }
        repository.get_legacy_task_source_reference.return_value = None
        repository.get_legacy_task_execution_by_stage.return_value = {
            "id": "retry-execution-2",
            "state": "HANDED_OFF",
        }
        task = SimpleNamespace(
            request=SimpleNamespace(id="celery-task-2", retries=2),
        )
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             patch.object(
                download_input_module,
                "get_workflow_repository",
                return_value=repository):
            result = download_input._orig_run.__func__(
                task,
                request_id="job-1",
                input_number=0,
                video_details={"ContentLength": 4096},
                input_type=InputType.VIDEO_INPUT,
                legacy_video_execution_id="original-execution",
            )

        self.assertEqual(
            result,
            {"legacy_video_execution_id": "retry-execution-2"},
        )
        repository.get_legacy_task_execution_by_stage.assert_called_once_with(
            "job-1",
            "legacy-input:video:0:download-retry:celery-task-2:2",
        )
        repository.create_legacy_task_execution.assert_not_called()

    def test_ffprobe_cache_payload_does_not_retain_worker_local_filename(self):
        original = {
            "format": {
                "filename": "/private/scratch/video.mp4",
                "duration": "1.0",
                "size": "4096",
            },
            "streams": [{"codec_type": "video"}],
        }

        sanitized = _sanitize_ffprobe_output(original)

        self.assertNotIn("filename", sanitized["format"])
        self.assertEqual(sanitized["format"]["duration"], "1.0")
        self.assertEqual(
            original["format"]["filename"],
            "/private/scratch/video.mp4",
        )

    def test_inputs_funnel_registers_complete_video_and_watermark_consumers(self):
        repository = Mock()
        task = FakeFunnelTask()
        task.cache.set(
            CacheKeysTemplates.JOB_DETAILS.format(request_id="job-1"),
            {
                "total_inputs": 2,
                "watermarked_outputs_ids": ["watermarked-video-0"],
                "no_watermarked_playlists_ids": ["playlist-0"],
                "no_watermarked_thumbnails_ids": ["thumbnail-0"],
            },
        )
        task.cache.set(
            CacheKeysTemplates.INPUT_LEGACY_EXECUTION_ID.format(
                request_id="job-1",
                input_type=InputType.VIDEO_INPUT,
            ),
            "video-execution",
        )
        task.cache.set(
            CacheKeysTemplates.INPUT_LEGACY_EXECUTION_ID.format(
                request_id="job-1",
                input_type=InputType.WATERMARK_INPUT,
            ),
            "watermark-execution",
        )
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             patch.object(
                inputs_funnel_module,
                "get_workflow_repository",
                return_value=repository):
            result = inputs_funnel._orig_run.__func__(
                task,
                request_id="job-1",
                legacy_video_execution_id="video-execution",
                legacy_watermark_execution_id="watermark-execution",
                legacy_video_consumer_keys=[
                    "playlist-0",
                    "thumbnail-0",
                    "watermark-transform",
                ],
                legacy_watermark_consumer_keys=["watermark-transform"],
            )

        self.assertEqual(
            result["legacy_video_execution_id"], "video-execution"
        )
        self.assertEqual(
            result["legacy_watermark_execution_id"], "watermark-execution"
        )
        repository.register_legacy_task_consumers.assert_any_call(
            "video-execution",
            [
                "playlist-0",
                "thumbnail-0",
                "watermark-transform",
            ],
        )
        repository.register_legacy_task_consumers.assert_any_call(
            "watermark-execution", ["watermark-transform"]
        )
        self.assertEqual(
            repository.register_legacy_task_consumers.call_count, 2
        )

    def test_inputs_funnel_rejects_incomplete_consumer_set_before_registration(self):
        repository = Mock()
        task = FakeFunnelTask()
        task.cache.set(
            CacheKeysTemplates.JOB_DETAILS.format(request_id="job-1"),
            {
                "total_inputs": 1,
                "watermarked_outputs_ids": [],
                "no_watermarked_playlists_ids": ["playlist-0"],
                "no_watermarked_thumbnails_ids": ["thumbnail-0"],
            },
        )
        task.cache.set(
            CacheKeysTemplates.INPUT_LEGACY_EXECUTION_ID.format(
                request_id="job-1",
                input_type=InputType.VIDEO_INPUT,
            ),
            "video-execution",
        )
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             patch.object(
                inputs_funnel_module,
                "get_workflow_repository",
                return_value=repository):
            with self.assertRaises(RuntimeError):
                inputs_funnel._orig_run.__func__(
                    task,
                    request_id="job-1",
                    legacy_video_consumer_keys=["playlist-0"],
                    legacy_watermark_consumer_keys=[],
                )

        repository.register_legacy_task_consumers.assert_not_called()

    def test_analyze_input_accepts_execution_ids_not_raw_source_locators(self):
        parameters = inspect.signature(
            analyze_input._orig_run.__func__
        ).parameters
        self.assertIn("legacy_video_execution_id", parameters)
        self.assertIn("legacy_watermark_execution_id", parameters)
        for forbidden in (
                "legacy_source_key",
                "legacy_source_bucket",
                "legacy_file_name",
                "legacy_handoff_sha256",
                "legacy_handoff_size_bytes"):
            self.assertNotIn(forbidden, parameters)

    def test_analyze_input_drains_queued_execution_when_scratch_is_disabled(self):
        input_path = "/private/scratch/video.mp4"
        ffprobe = SimpleNamespace(
            streams=lambda: SimpleNamespace(
                video=lambda: {"codec_type": "video"}
            ),
            out={"format": {"filename": input_path, "duration": "1.0"}},
        )
        task = SimpleNamespace(
            request=SimpleNamespace(retries=0, kwargs={}),
            input_status=SimpleNamespace(
                ANALYZING="analyzing",
                ANALYZING_FINISHED="analyzed",
            ),
            stop_reason=SimpleNamespace(
                INPUT_VIDEO_CODEC_TYPE_IN_NOT_VIDEO="not-video"
            ),
            error_messages=SimpleNamespace(
                INPUT_CODEC_TYPE_IN_NOT_VIDEO="not-video"
            ),
            save_job_stop_reason=Mock(),
            raise_ignore=Mock(side_effect=AssertionError("unexpected ignore")),
            raise_revoke=Mock(side_effect=AssertionError("unexpected revoke")),
            is_forced_to_stop=Mock(return_value=False),
            save_input_status=Mock(),
            cache=SimpleNamespace(set=Mock()),
            s3_service=object(),
            analyze_video=Mock(return_value=ffprobe),
        )
        task.check_analyze_requirements = lambda **kwargs: (
            AnalyzeInputMixin.check_analyze_requirements(task, **kwargs)
        )
        repository = Mock()
        repository.get_legacy_task_handoff.return_value = {
            "execution": {
                "handoff_sha256": "a" * 64,
                "handoff_size_bytes": 4096,
            }
        }
        repository.get_legacy_task_source_reference.return_value = {
            "bucket_name": "input-bucket",
            "object_key": "source/video.mp4",
            "file_name": "video.mp4",
            "input_type": "video",
        }
        repository.claim_legacy_task_execution.return_value = {
            "lease_token": "private-lease-token"
        }
        session = Mock()
        session.worker_id = "worker-a"
        session.boot_id = "boot-a"
        session.process_identity = {
            "pid": 4312,
            "start_ticks": 123512,
            "pid_namespace_inode": 40,
        }
        session.verify_handoff.return_value = input_path
        heartbeat = SimpleNamespace(assert_owned=Mock())

        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.dict(
                analyze_input._orig_run.__globals__,
                {"get_workflow_repository": Mock(return_value=repository),
                 "current_legacy_task_scratch_session": Mock(return_value=session),
                 "LegacyTaskExecutionHeartbeat": Mock(return_value=heartbeat)}):
            result = analyze_input._orig_run.__func__(
                task,
                request_id="job-1",
                input_number=0,
                input_type=InputType.VIDEO_INPUT,
                legacy_video_execution_id="execution-1",
            )

        self.assertEqual(
            result, {"legacy_video_execution_id": "execution-1"}
        )
        task.analyze_video.assert_called_once_with(input_path)
        task.save_input_status.assert_any_call("analyzing", 0, "job-1")
        task.save_input_status.assert_any_call("analyzed", 0, "job-1")
        repository.complete_legacy_task_handoff.assert_called_once_with(
            "execution-1", "private-lease-token", "a" * 64, 4096
        )
        repository.mark_legacy_task_scratch_cleanup_pending.assert_not_called()
        heartbeat.assert_owned.assert_called()

    def test_check_input_key_uses_legacy_locator_when_scratch_is_disabled(self):
        object_details = {"ContentLength": 4096, "ETag": '"abc"'}
        task = SimpleNamespace(
            request=SimpleNamespace(id="legacy-check-task", kwargs={}),
            primary_status=SimpleNamespace(CHECKING="checking", FAILED="failed"),
            stop_reason=SimpleNamespace(INPUT_VIDEO_ON_S3_IS_404_OR_403="missing"),
            error_messages=SimpleNamespace(INPUT_VIDEO_404_OR_403="missing"),
            check_input_key_requirements=Mock(),
            is_forced_to_stop=Mock(return_value=False),
            save_primary_status=Mock(),
            save_job_stop_reason=Mock(),
            get_object_details=Mock(return_value=object_details),
            incr_passed_checks=Mock(),
            raise_ignore=Mock(side_effect=AssertionError("unexpected ignore")),
        )
        repository_lookup = Mock(
            side_effect=AssertionError(
                "disabled scratch must not resolve a durable source"
            )
        )
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.dict(
                check_input_key._orig_run.__globals__,
                {"get_workflow_repository": repository_lookup}):
            result = check_input_key._orig_run.__func__(
                task,
                request_id="job-1",
                s3_input_key="source/video.mp4",
                s3_input_bucket="input-bucket",
                input_type=InputType.VIDEO_INPUT,
            )

        self.assertEqual(result, {"video_details": object_details})
        task.get_object_details.assert_called_once_with(
            "source/video.mp4", "input-bucket"
        )
        repository_lookup.assert_not_called()

    def test_download_uses_legacy_shared_path_when_scratch_is_disabled(self):
        input_path = "/legacy/inputs/job-1/0/video.mp4"
        task = SimpleNamespace(
            request=SimpleNamespace(id="legacy-download-task", retries=0, kwargs={}),
            primary_status=SimpleNamespace(INPUTS_DOWNLOADING="downloading"),
            input_status=SimpleNamespace(
                PREPARATION_DOWNLOAD="preparing",
                DOWNLOADING_FINISHED="downloaded",
                INPUT_FAILED="failed",
            ),
            stop_reason=SimpleNamespace(INPUT_VIDEO_ON_S3_IS_404_OR_403="missing"),
            error_messages=SimpleNamespace(INPUT_VIDEO_404_OR_403="missing"),
            check_download_requirements=Mock(),
            is_forced_to_stop=Mock(return_value=False),
            save_primary_status=Mock(),
            save_input_status=Mock(),
            save_job_stop_reason=Mock(),
            incr_ready_inputs=Mock(),
            generate_input_path=Mock(return_value=input_path),
            download_video=Mock(return_value=True),
            raise_ignore=Mock(side_effect=AssertionError("unexpected ignore")),
        )
        repository_lookup = Mock(
            side_effect=AssertionError(
                "disabled scratch must not resolve a durable source"
            )
        )
        session_lookup = Mock(
            side_effect=AssertionError("disabled scratch must not create a session")
        )
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.object(
                 download_input_module.os.path, "exists", return_value=False
             ), \
             patch.dict(
                download_input._orig_run.__globals__,
                {"get_workflow_repository": repository_lookup,
                 "current_legacy_task_scratch_session": session_lookup}):
            result = download_input._orig_run.__func__(
                task,
                request_id="job-1",
                s3_input_key="source/video.mp4",
                s3_input_bucket="input-bucket",
                input_number=0,
                video_details={"ContentLength": 4096},
                input_type=InputType.VIDEO_INPUT,
            )

        self.assertEqual(result, {"video_path": input_path})
        task.check_download_requirements.assert_called_once_with(
            request_id="job-1",
            input_number=0,
            video_details={"ContentLength": 4096},
            watermark_details=None,
            input_type=InputType.VIDEO_INPUT,
            s3_input_key="source/video.mp4",
            s3_input_bucket="input-bucket",
        )
        task.generate_input_path.assert_called_once_with(
            "source/video.mp4", "job-1", 0
        )
        task.download_video.assert_called_once()
        repository_lookup.assert_not_called()
        session_lookup.assert_not_called()

    def test_inputs_funnel_preserves_legacy_paths_when_scratch_is_disabled(self):
        task = FakeFunnelTask()
        video_path = "/legacy/inputs/job-1/0/video.mp4"
        watermark_path = "/legacy/inputs/job-1/0/watermark.png"
        repository_lookup = Mock(
            side_effect=AssertionError(
                "disabled scratch must not register consumers"
            )
        )
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.object(
                inputs_funnel_module,
                "get_workflow_repository",
                repository_lookup):
            result = inputs_funnel._orig_run.__func__(
                task,
                request_id="job-1",
                video_path=video_path,
                watermark_path=watermark_path,
            )

        self.assertEqual(
            result,
            {"video_path": video_path, "watermark_path": watermark_path},
        )
        self.assertIn(video_path, task.cache.values.values())
        self.assertIn(watermark_path, task.cache.values.values())
        repository_lookup.assert_not_called()

    def test_task_path_flag_is_independent_of_reaper_flag(self):
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED", True):
            self.assertFalse(settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED)
            self.assertTrue(
                settings.WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED
            )


    def test_scratch_funnel_aggregates_video_and_watermark_from_one_callback(self):
        task = FakeFunnelTask()
        repository = Mock()
        task.cache.set(
            CacheKeysTemplates.JOB_DETAILS.format(request_id="job-1"),
            {
                "total_inputs": 2,
                "watermarked_outputs_ids": ["watermarked-video-0"],
                "no_watermarked_playlists_ids": ["playlist-0"],
                "no_watermarked_thumbnails_ids": [],
            },
        )
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True), \
             patch.object(
                inputs_funnel_module,
                "get_workflow_repository",
                return_value=repository):
            result = inputs_funnel._orig_run.__func__(
                task,
                request_id="job-1",
                legacy_video_execution_id="video-execution",
                legacy_watermark_execution_id="watermark-execution",
                legacy_video_consumer_keys=[
                    "playlist-0", "watermark-transform"
                ],
                legacy_watermark_consumer_keys=["watermark-transform"],
            )

        self.assertEqual(
            result,
            {
                "legacy_video_execution_id": "video-execution",
                "legacy_watermark_execution_id": "watermark-execution",
            },
        )
        self.assertEqual(repository.register_legacy_task_consumers.call_count, 2)


class FakeCreateJobMixin(CreateJobMixin):
    pb2 = streaming_pb2

    def _get_format(self, _output):
        return "h264", None, None

    def _parse_quality_names(self, _quality_names):
        return []

    def _parse_custom_qualities(self, _custom_qualities):
        return []


class LegacyTaskConsumerGraphTests(unittest.TestCase):
    def setUp(self):
        self.mixin = FakeCreateJobMixin()

    def test_non_watermarked_playlist_and_thumbnail_get_stable_consumer_keys(self):
        playlist = SimpleNamespace(
            use_watermark=False,
            protocol=streaming_pb2.Protocol.HLS,
            upload_to=SimpleNamespace(key="playlist.m3u8", bucket="output"),
            options=SimpleNamespace(
                fmp4=False,
                quality_names=[],
                custom_qualities=[],
            ),
        )
        thumbnail = SimpleNamespace(
            use_watermark=False,
            upload_to=SimpleNamespace(key="thumbnail.jpg", bucket="output"),
            thumbnail_time=2.0,
            options=SimpleNamespace(scale_width=320, scale_height=180),
        )
        no_watermarked_tasks = []
        watermarked_tasks = []
        playlist_ids = []
        thumbnail_ids = []

        with patch.object(settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True):
            self.mixin._append_playlists_tasks(
                "job-1", [playlist], no_watermarked_tasks, watermarked_tasks,
                False, playlist_ids, [],
            )
            self.mixin._append_thumbnails_tasks(
                "job-1", [thumbnail], no_watermarked_tasks, watermarked_tasks,
                False, thumbnail_ids, [],
            )

        playlist_task = no_watermarked_tasks[0].tasks[0]
        thumbnail_task = no_watermarked_tasks[1].tasks[0]
        self.assertEqual(
            playlist_task.kwargs["legacy_video_consumer_key"],
            playlist_ids[0],
        )
        self.assertEqual(
            thumbnail_task.kwargs["legacy_video_consumer_key"],
            thumbnail_ids[0],
        )

    def test_default_off_scratch_mode_omits_legacy_consumer_keys(self):
        playlist = SimpleNamespace(
            use_watermark=False,
            protocol=streaming_pb2.Protocol.HLS,
            upload_to=SimpleNamespace(key="playlist.m3u8", bucket="output"),
            options=SimpleNamespace(
                fmp4=False,
                quality_names=[],
                custom_qualities=[],
            ),
        )
        thumbnail = SimpleNamespace(
            use_watermark=False,
            upload_to=SimpleNamespace(key="thumbnail.jpg", bucket="output"),
            thumbnail_time=2.0,
            options=SimpleNamespace(scale_width=320, scale_height=180),
        )
        no_watermarked_tasks = []
        watermarked_tasks = []
        playlist_ids = []
        thumbnail_ids = []

        with patch.object(settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False):
            self.mixin._append_playlists_tasks(
                "job-1", [playlist], no_watermarked_tasks, watermarked_tasks,
                False, playlist_ids, [],
            )
            self.mixin._append_thumbnails_tasks(
                "job-1", [thumbnail], no_watermarked_tasks, watermarked_tasks,
                False, thumbnail_ids, [],
            )

        playlist_task = no_watermarked_tasks[0].tasks[0]
        thumbnail_task = no_watermarked_tasks[1].tasks[0]
        self.assertIsNone(playlist_task.kwargs["legacy_video_consumer_key"])
        self.assertIsNone(thumbnail_task.kwargs["legacy_video_consumer_key"])

    def test_prepared_nested_canvas_rebinds_every_request_id(self):
        from celery import chain, group
        from video_streaming.ffmpeg import tasks

        canvas = chain(
            tasks.add_watermark.s(
                request_id="provisional-job",
                legacy_video_consumer_key="watermark-transform",
            ),
            group(
                tasks.create_playlist.s(request_id="provisional-job"),
                tasks.generate_thumbnail.s(request_id="provisional-job"),
            ),
        )

        _rebind_request_id_in_canvas(canvas, "persisted-job")

        self.assertEqual(canvas.tasks[0].kwargs["request_id"], "persisted-job")
        self.assertEqual(
            canvas.tasks[1].tasks[0].kwargs["request_id"], "persisted-job"
        )
        self.assertEqual(
            canvas.tasks[1].tasks[1].kwargs["request_id"], "persisted-job"
        )
        self.assertEqual(
            canvas.tasks[0].kwargs["legacy_video_consumer_key"],
            "watermark-transform",
        )

    def test_watermarked_outputs_do_not_claim_original_video_consumer(self):
        playlist = SimpleNamespace(
            use_watermark=True,
            protocol=streaming_pb2.Protocol.HLS,
            upload_to=SimpleNamespace(key="watermarked.m3u8", bucket="output"),
            options=SimpleNamespace(
                fmp4=False,
                quality_names=[],
                custom_qualities=[],
            ),
        )
        thumbnail = SimpleNamespace(
            use_watermark=True,
            upload_to=SimpleNamespace(key="watermarked.jpg", bucket="output"),
            thumbnail_time=2.0,
            options=SimpleNamespace(scale_width=320, scale_height=180),
        )
        no_watermarked_tasks = []
        watermarked_tasks = []
        playlist_ids = []
        thumbnail_ids = []

        self.mixin._append_playlists_tasks(
            "job-1", [playlist], no_watermarked_tasks, watermarked_tasks,
            True, [], playlist_ids,
        )
        self.mixin._append_thumbnails_tasks(
            "job-1", [thumbnail], no_watermarked_tasks, watermarked_tasks,
            True, [], thumbnail_ids,
        )

        self.assertIsNone(
            watermarked_tasks[0].tasks[0].kwargs[
                "legacy_video_consumer_key"
            ]
        )
        self.assertIsNone(
            watermarked_tasks[1].tasks[0].kwargs[
                "legacy_video_consumer_key"
            ]
        )



if __name__ == "__main__":
    unittest.main()
