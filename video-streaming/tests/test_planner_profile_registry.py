import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from video_streaming.workflows.pareto_planner import _choose_profiles
from video_streaming.workflows.planner_profile_registry import load_verified_planner_profiles


IMAGE = "sha256:" + "a" * 64
FFMPEG = "ffmpeg version test"
NOW = 1000


def _profile(encoder, path):
    profile = {
        "profile_id": encoder + "-qualified",
        "codec_family": "av1",
        "encoder": encoder,
        "path": path,
        "status": "verified",
        "enabled": True,
        "image_identity": IMAGE,
        "worker_architecture": "x86_64",
        "smoke_test_id": "b" * 64,
        "smoke_evidence_sha256": "c" * 64,
        "smoke_evidence_created_at_unix": 900,
        "smoke_evidence_expires_at_unix": 1800,
        "ffmpeg_version": FFMPEG,
        "encoder_version": "encoder-test",
        "packaging": "hls",
        "pixel_format": "yuv420p",
        "bit_depth": 8,
        "chroma": "4:2:0",
        "width": 1920,
        "height": 1080,
        "base_kbps": 2400,
        "preset": "p4" if path == "hardware" else "6",
        "cpu_seconds_per_minute": 12.5,
    }
    if path == "hardware":
        profile.update({
            "hardware_class": "gpu",
            "device_identity": "gpu-device-01",
            "driver_version": "driver-test",
            "runtime_version": "runtime-test",
            "hardware_evidence_id": "d" * 64,
            "gpu_seconds_per_minute": 4.2,
        })
    return profile


class PlannerProfileRegistryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, "profiles.json")
        self.config = SimpleNamespace(
            VIDEO_SERVICE_IMAGE_IDENTITY=IMAGE,
            PLAN_OUTPUTS_V3_PROFILE_REGISTRY_PATH=self.path,
            PLAN_OUTPUTS_V3_WORKER_ARCHITECTURE="",
        )
        self.document = {
            "schema_version": 1,
            "image_identity": IMAGE,
            "ffmpeg_version": FFMPEG,
            "worker_architecture": "x86_64",
            "generated_at_unix": 900,
            "expires_at_unix": 1800,
            "profiles": [
                _profile("av1_nvenc", "hardware"),
                _profile("libsvtav1", "software"),
            ],
        }

    def tearDown(self):
        self.directory.cleanup()

    def _write(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(self.document, handle)
        os.chmod(self.path, 0o600)

    @patch("video_streaming.workflows.planner_profile_registry.platform.machine", return_value="x86_64")
    @patch("video_streaming.workflows.planner_profile_registry._current_ffmpeg_version", return_value=FFMPEG)
    def test_loads_qualified_hardware_and_software_profiles_for_pareto_planner(self, _ffmpeg, _machine):
        self._write()
        profiles = load_verified_planner_profiles(self.config, now_unix=NOW)
        self.assertEqual(len(profiles), 2)
        speed, storage = _choose_profiles(profiles, IMAGE, NOW)
        self.assertEqual(speed["encoder"], "av1_nvenc")
        self.assertEqual(storage["encoder"], "libsvtav1")

    @patch("video_streaming.workflows.planner_profile_registry.platform.machine", return_value="x86_64")
    @patch("video_streaming.workflows.planner_profile_registry._current_ffmpeg_version", return_value=FFMPEG)
    def test_rejects_stale_runtime_identity_or_expired_registry(self, _ffmpeg, _machine):
        self.document["ffmpeg_version"] = "different ffmpeg"
        self._write()
        self.assertEqual(load_verified_planner_profiles(self.config, now_unix=NOW), [])
        self.document["ffmpeg_version"] = FFMPEG
        self.document["expires_at_unix"] = NOW
        self._write()
        self.assertEqual(load_verified_planner_profiles(self.config, now_unix=NOW), [])

    @patch("video_streaming.workflows.planner_profile_registry.platform.machine", return_value="x86_64")
    @patch("video_streaming.workflows.planner_profile_registry._current_ffmpeg_version", return_value=FFMPEG)
    def test_hardware_profile_requires_dedicated_host_evidence(self, _ffmpeg, _machine):
        self.document["profiles"][0].pop("hardware_evidence_id")
        self._write()
        profiles = load_verified_planner_profiles(self.config, now_unix=NOW)
        self.assertEqual([item["encoder"] for item in profiles], ["libsvtav1"])

    @patch("video_streaming.workflows.planner_profile_registry.platform.machine", return_value="x86_64")
    @patch("video_streaming.workflows.planner_profile_registry._current_ffmpeg_version", return_value=FFMPEG)
    def test_rejects_group_or_world_writable_registry_file(self, _ffmpeg, _machine):
        self._write()
        os.chmod(self.path, 0o666)
        self.assertEqual(load_verified_planner_profiles(self.config, now_unix=NOW), [])


if __name__ == "__main__":
    unittest.main()
