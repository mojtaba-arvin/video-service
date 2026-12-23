"""Deterministic tests for runtime capability discovery."""
import unittest
from unittest.mock import patch

from video_streaming.ffmpeg import capability_probe


class TestCapabilityProbe(unittest.TestCase):
    @patch("video_streaming.ffmpeg.capability_probe.os.access", return_value=True)
    @patch("video_streaming.ffmpeg.capability_probe.os.path.exists", return_value=True)
    @patch("video_streaming.ffmpeg.capability_probe._run")
    def test_compiled_encoders_are_not_advertised_without_smoke_test(
        self, run, exists, access
    ):
        run.side_effect = [
            (0, "ffmpeg version 6.1.2"),
            (0, " V..... libx264 H.264\n V..... h264_nvenc NVIDIA"),
        ]
        result = capability_probe.probe_capabilities("sha256:abc")
        self.assertEqual(result["advertised_capabilities"], [])
        self.assertEqual(
            [r["status"] for r in result["records"]],
            ["unprobed", "unprobed"],
        )

    @patch("video_streaming.ffmpeg.capability_probe.os.path.exists", return_value=False)
    @patch("video_streaming.ffmpeg.capability_probe._run")
    def test_missing_hardware_device_is_unavailable(self, run, exists):
        run.side_effect = [
            (0, "ffmpeg version 6.1.2"),
            (0, " V..... h264_nvenc NVIDIA"),
        ]
        result = capability_probe.probe_capabilities("image@sha")
        self.assertEqual(result["records"][0]["status"], "unavailable")
        self.assertEqual(result["advertised_capabilities"], [])

    @patch("video_streaming.ffmpeg.capability_probe.os.access", return_value=False)
    @patch("video_streaming.ffmpeg.capability_probe.os.path.exists", return_value=True)
    @patch("video_streaming.ffmpeg.capability_probe._run")
    def test_hardware_device_permission_error_is_unavailable(
        self, run, exists, access
    ):
        run.side_effect = [
            (0, "ffmpeg version 6.1.2"),
            (0, " V..... h264_nvenc NVIDIA"),
        ]
        result = capability_probe.probe_capabilities("image@sha")
        self.assertEqual(result["records"][0]["status"], "unavailable")
        self.assertIn("permissions", result["records"][0]["reason"])
        self.assertEqual(
            {item["path"] for item in result["devices"]},
            {"/dev/nvidia0", "/dev/nvidiactl"},
        )

    @patch("video_streaming.ffmpeg.capability_probe._run")
    def test_missing_encoder_inventory_has_no_candidates(self, run):
        run.side_effect = [
            (0, "ffmpeg version 6.1.2"),
            (0, "Encoders:\\n V..... = Video"),
        ]
        result = capability_probe.probe_capabilities("image@sha")
        self.assertEqual(result["records"], [])
        self.assertEqual(result["advertised_capabilities"], [])

    def test_rejects_unbounded_timeout_and_missing_image_identity(self):
        with self.assertRaises(ValueError):
            capability_probe.probe_capabilities("")
        with self.assertRaises(ValueError):
            capability_probe.probe_capabilities("image@sha", timeout=30)

    @patch("video_streaming.ffmpeg.capability_probe._run")
    def test_failed_inventory_is_unavailable(self, run):
        run.side_effect = [(127, "missing ffmpeg"), (127, "missing ffmpeg")]
        result = capability_probe.probe_capabilities("image@sha")
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["records"], [])


if __name__ == "__main__":
    unittest.main()
