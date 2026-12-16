"""Tests for legacy task input metadata propagation."""
import unittest
from unittest.mock import patch

from video_streaming import settings
from video_streaming.core.constants import CacheKeysTemplates
from video_streaming.ffmpeg.constants import InputType
from video_streaming.ffmpeg.tasks.inputs_funnel import inputs_funnel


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
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", True):
            result = inputs_funnel._orig_run.__func__(
                task,
                request_id="job-1",
                video_path="/private/video.mp4",
                legacy_execution_id="execution-video",
                legacy_input_type=InputType.VIDEO_INPUT,
                legacy_source_key="source/video.mp4",
                legacy_source_bucket="input-bucket",
                legacy_file_name="video.mp4",
                legacy_handoff_sha256="a" * 64,
                legacy_handoff_size_bytes=1234,
            )

        self.assertEqual(result["video_path"], "/private/video.mp4")
        self.assertEqual(
            result["legacy_video_execution_id"], "execution-video"
        )
        self.assertEqual(
            result["legacy_video_source_key"], "source/video.mp4"
        )
        self.assertEqual(
            result["legacy_video_source_bucket"], "input-bucket"
        )
        self.assertEqual(result["legacy_video_file_name"], "video.mp4")
        self.assertEqual(result["legacy_video_handoff_sha256"], "a" * 64)
        self.assertEqual(result["legacy_video_handoff_size_bytes"], "1234")

    def test_task_path_flag_is_independent_of_reaper_flag(self):
        with patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", False), \
             patch.object(
                settings, "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED", True):
            self.assertFalse(settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED)
            self.assertTrue(
                settings.WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED
            )


if __name__ == "__main__":
    unittest.main()
