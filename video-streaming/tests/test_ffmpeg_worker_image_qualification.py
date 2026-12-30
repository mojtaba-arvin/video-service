"""Tests for FFmpeg worker-image capability manifest parsing."""
from __future__ import annotations

import subprocess
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

from qualify_ffmpeg_worker_image import (
    listed_pixel_formats,
    parse_encoder_capabilities,
    pixel_format_bit_depth,
    require_package_versions,
    require_runtime_identity,
    run,
)


class TestFfmpegWorkerImageQualification(unittest.TestCase):
    def test_exact_installed_codec_package_versions_are_required(self):
        require_package_versions([
            "ffmpeg7-7.1.6-r0",
            "x264-libs-0.164.3108-r1",
            "x265-libs-4.2-r0",
            "libSvtAv1Enc-4.3.1-r0",
        ])

    def test_missing_or_drifted_codec_package_is_rejected(self):
        with self.assertRaises(SystemExit):
            require_package_versions([
                "ffmpeg7-7.1.6-r0",
                "x264-libs-0.164.3108-r1",
                "x265-libs-4.2-r0",
                "libSvtAv1Enc-4.3.0-r0",
            ])

    def test_pixel_format_bit_depth_is_explicit(self):
        self.assertEqual(pixel_format_bit_depth("yuv420p"), 8)
        self.assertEqual(pixel_format_bit_depth("yuv420p10le"), 10)
        self.assertEqual(pixel_format_bit_depth("yuv420p12le"), 12)
        self.assertEqual(pixel_format_bit_depth("p010le"), 10)
        self.assertEqual(pixel_format_bit_depth("p012le"), 12)

    def test_encoder_capabilities_use_only_encoder_advertised_formats(self):
        help_output = (
            "Encoder libsvtav1 [SVT-AV1]:\n"
            "    Supported pixel formats: yuv420p yuv420p10le\n"
        )
        capabilities = parse_encoder_capabilities("libsvtav1", help_output)
        self.assertEqual(
            capabilities,
            {
                "pixel_formats": ["yuv420p", "yuv420p10le"],
                "bit_depths": [8, 10],
            },
        )

    def test_av1_does_not_inherit_unadvertised_global_12_bit_formats(self):
        global_pixel_formats = ["yuv420p", "yuv420p10le", "yuv420p12le"]
        help_output = "Supported pixel formats: yuv420p yuv420p10le\n"
        capabilities = parse_encoder_capabilities("libsvtav1", help_output)
        self.assertIn("yuv420p12le", global_pixel_formats)
        self.assertNotIn(12, capabilities["bit_depths"])

    def test_x265_reports_12_bit_only_when_encoder_advertises_it(self):
        help_output = (
            "Supported pixel formats: yuv420p yuv420p10le yuv420p12le\n"
        )
        capabilities = parse_encoder_capabilities("libx265", help_output)
        self.assertEqual(capabilities["bit_depths"], [8, 10, 12])

    def test_missing_encoder_pixel_format_inventory_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_encoder_capabilities("libsvtav1", "Encoder libsvtav1: no formats")

    def test_run_reports_failed_command_output(self):
        failure = subprocess.CalledProcessError(
            2, ["ffmpeg", "-version"], output="ffmpeg diagnostic output"
        )
        with patch("qualify_ffmpeg_worker_image.subprocess.run", side_effect=failure):
            with self.assertRaises(SystemExit) as raised:
                run(["ffmpeg", "-version"])
        self.assertIn("exit code 2", str(raised.exception))
        self.assertIn("ffmpeg diagnostic output", str(raised.exception))

    def test_run_reports_timeout_output(self):
        timeout = subprocess.TimeoutExpired(
            ["ffmpeg", "-version"], 3, output=b"ffmpeg timed out"
        )
        with patch("qualify_ffmpeg_worker_image.subprocess.run", side_effect=timeout):
            with self.assertRaises(SystemExit) as raised:
                run(["ffmpeg", "-version"], timeout=3)
        self.assertIn("timed out after 3 seconds", str(raised.exception))
        self.assertIn("ffmpeg timed out", str(raised.exception))

    def test_global_pixel_format_parser_accepts_all_ffmpeg_flag_columns(self):
        output = (
            "IO... yuv420p description\n"
            "IO.H. cuda description\n"
            "IO.P. pal8 description\n"
            "IO.B. bitstream description\n"
        )
        self.assertEqual(
            listed_pixel_formats(output),
            ["bitstream", "cuda", "pal8", "yuv420p"],
        )

    def test_qualification_checks_actual_ffmpeg_video_runtime_identity(self):
        with ExitStack() as stack:
            stack.enter_context(
                patch("qualify_ffmpeg_worker_image.os.geteuid", return_value=10001)
            )
            stack.enter_context(
                patch("qualify_ffmpeg_worker_image.os.getegid", return_value=44)
            )
            stack.enter_context(
                patch(
                    "qualify_ffmpeg_worker_image.pwd.getpwuid",
                    return_value=SimpleNamespace(pw_name="ffmpeg", pw_uid=10001),
                )
            )
            stack.enter_context(
                patch(
                    "qualify_ffmpeg_worker_image.grp.getgrgid",
                    return_value=SimpleNamespace(gr_name="video"),
                )
            )
            self.assertEqual(
                require_runtime_identity(),
                {"user": "ffmpeg", "uid": 10001, "group": "video", "gid": 44},
            )

    def test_qualification_rejects_root_runtime_identity(self):
        with patch("qualify_ffmpeg_worker_image.os.geteuid", return_value=0):
            with self.assertRaises(SystemExit):
                require_runtime_identity()

    def test_candidate_image_uses_non_root_runtime_user(self):
        dockerfile = (
            REPOSITORY_ROOT / ".docker-compose" / "video-streaming" / "Dockerfile.ffmpeg7"
        ).read_text(encoding="utf-8")
        self.assertIn("USER ffmpeg:video", dockerfile)
        qualification_script = (
            REPOSITORY_ROOT / "scripts" / "qualify_ffmpeg_worker_image.py"
        ).read_text(encoding="utf-8")
        self.assertIn("runtime_identity = require_runtime_identity()", qualification_script)
        self.assertIn('"runtime_identity": runtime_identity', qualification_script)
        self.assertIn("args.output.chmod(0o666)", qualification_script)


if __name__ == "__main__":
    unittest.main()
