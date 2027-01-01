"""Tests for smoke-tested FFmpeg profile matrices and stale evidence rejection."""
import unittest
from pathlib import Path
from unittest.mock import patch

from video_streaming.ffmpeg.capability_matrix import (
    build_capability_matrix,
    load_verified_capabilities,
    smoke_test_profile,
    _validate_profile,
)


IMAGE = "sha256:" + ("a" * 64)
VERSION = "ffmpeg version 6.1.2"
ARCH = "x86_64"


def profile(**overrides):
    result = {
        "codec": "h264",
        "encoder": "libx264",
        "width": 320,
        "height": 180,
        "pixel_format": "yuv420p",
        "packaging": "hls",
        "path": "software",
    }
    result.update(overrides)
    return result


class TestFfmpegCapabilityMatrix(unittest.TestCase):
    @patch("video_streaming.ffmpeg.capability_matrix._run")
    def test_successful_encode_and_packaging_produces_verified_record(self, run):
        def fake_run(command, timeout):
            output_dir = Path(command[-1]).parent
            (output_dir / "master.m3u8").write_text("#EXTM3U\nsegment_000.ts\n", encoding="utf-8")
            (output_dir / "segment_000.ts").write_bytes(b"segment")
            return 0, "ok"

        run.side_effect = fake_run
        result = smoke_test_profile(profile(), IMAGE, VERSION, ARCH)
        self.assertEqual(result["status"], "verified")
        self.assertRegex(result["smoke_test_id"], r"^[0-9a-f]{64}$")
        self.assertEqual(run.call_count, 1)

    @patch("video_streaming.ffmpeg.capability_matrix._run", return_value=(1, "encoder unavailable"))
    def test_failed_encoder_smoke_test_is_not_advertised(self, run):
        result = smoke_test_profile(profile(), IMAGE, VERSION, ARCH)
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["smoke_test_id"])

    @patch("video_streaming.ffmpeg.capability_matrix._run")
    def test_dash_packaging_is_verified_only_with_manifest_and_segment(self, run):
        def fake_run(command, timeout):
            output_dir = Path(command[-1]).parent
            (output_dir / "manifest.mpd").write_text("<MPD/>", encoding="utf-8")
            (output_dir / "chunk-1.m4s").write_bytes(b"segment")
            return 0, "ok"

        run.side_effect = fake_run
        result = smoke_test_profile(profile(packaging="dash"), IMAGE, VERSION, ARCH)
        self.assertEqual(result["status"], "verified")

    def test_av1_software_and_hardware_encoders_are_valid_profile_candidates(self):
        _validate_profile(profile(codec="av1", encoder="libsvtav1", path="software"))
        _validate_profile(profile(codec="av1", encoder="av1_nvenc", path="hardware"))
        with patch("video_streaming.ffmpeg.capability_matrix._run") as run:
            result = smoke_test_profile(
                profile(codec="av1", encoder="av1_nvenc", path="hardware"),
                IMAGE, VERSION, ARCH,
            )
        self.assertEqual(result["status"], "unprobed")
        run.assert_not_called()

    def test_hardware_path_remains_unprobed_without_hardware_adapter(self):
        with patch("video_streaming.ffmpeg.capability_matrix._run") as run:
            result = smoke_test_profile(
                profile(path="hardware", encoder="h264_nvenc"),
                IMAGE, VERSION, ARCH,
            )
        self.assertEqual(result["status"], "unprobed")
        run.assert_not_called()

    def test_rejects_invalid_dimensions_pixel_format_and_timeout(self):
        with self.assertRaises(ValueError):
            smoke_test_profile(profile(width=4097), IMAGE, VERSION, ARCH)
        with self.assertRaises(ValueError):
            smoke_test_profile(profile(pixel_format="unknown"), IMAGE, VERSION, ARCH)
        with self.assertRaises(ValueError):
            smoke_test_profile(profile(), IMAGE, VERSION, ARCH, timeout=31)

    @patch("video_streaming.ffmpeg.capability_matrix._run")
    def test_only_fresh_exact_runtime_verified_records_are_loaded(self, run):
        def fake_run(command, timeout):
            output_dir = Path(command[-1]).parent
            (output_dir / "master.m3u8").write_text("#EXTM3U\nsegment_000.ts\n", encoding="utf-8")
            (output_dir / "segment_000.ts").write_bytes(b"segment")
            return 0, "ok"

        run.side_effect = fake_run
        document = build_capability_matrix(
            [profile()], IMAGE, VERSION, ARCH, generated_at_unix=9000
        )
        self.assertEqual(
            len(load_verified_capabilities(
                document, IMAGE, VERSION, ARCH, now_unix=9500
            )),
            1,
        )
        self.assertEqual(
            load_verified_capabilities(
                document, IMAGE, VERSION, ARCH, now_unix=13001
            ),
            [],
        )
        self.assertEqual(
            load_verified_capabilities(
                document, "sha256:" + ("b" * 64), VERSION, ARCH, now_unix=9500
            ),
            [],
        )
        self.assertEqual(
            load_verified_capabilities(
                document, IMAGE, "ffmpeg version 7.0", ARCH, now_unix=9500
            ),
            [],
        )

    def test_live_worker_heartbeat_is_required_when_requested(self):
        document = {
            "schema_version": 2,
            "generated_at_unix": 9000,
            "last_heartbeat_unix": 9400,
            "image_identity": IMAGE,
            "ffmpeg_version": VERSION,
            "worker_architecture": ARCH,
            "records": [{
                "profile_id": "h264-hls-144p",
                "codec": "h264",
                "encoder": "libx264",
                "width": 256,
                "height": 144,
                "pixel_format": "yuv420p",
                "packaging": "hls",
                "path": "software",
                "status": "verified",
                "image_identity": IMAGE,
                "ffmpeg_version": VERSION,
                "worker_architecture": ARCH,
                "smoke_test_id": "a" * 64,
            }],
        }
        self.assertEqual(
            len(load_verified_capabilities(
                document, IMAGE, VERSION, ARCH, now_unix=9500,
                require_live_heartbeat=True,
            )),
            1,
        )
        document["last_heartbeat_unix"] = 9200
        self.assertEqual(
            load_verified_capabilities(
                document, IMAGE, VERSION, ARCH, now_unix=9500,
                require_live_heartbeat=True,
            ),
            [],
        )
        document.pop("last_heartbeat_unix")
        self.assertEqual(
            load_verified_capabilities(
                document, IMAGE, VERSION, ARCH, now_unix=9500,
                require_live_heartbeat=True,
            ),
            [],
        )

    def test_unverified_or_malformed_records_are_never_loaded(self):
        document = {
            "schema_version": 2,
            "generated_at_unix": 1000,
            "image_identity": IMAGE,
            "ffmpeg_version": VERSION,
            "worker_architecture": ARCH,
            "records": [
                dict(profile(), status="unprobed", image_identity=IMAGE,
                     ffmpeg_version=VERSION, worker_architecture=ARCH),
                dict(profile(), status="verified", image_identity=IMAGE,
                     ffmpeg_version=VERSION, worker_architecture=ARCH,
                     smoke_test_id="not-a-digest"),
                dict(profile(path="hardware", encoder="h264_nvenc"),
                     status="verified", image_identity=IMAGE,
                     ffmpeg_version=VERSION, worker_architecture=ARCH,
                     smoke_test_id="c" * 64, profile_id="hardware-profile"),
            ],
        }
        self.assertEqual(
            load_verified_capabilities(
                document, IMAGE, VERSION, ARCH, now_unix=1100
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
