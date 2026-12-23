"""Unit tests for FFmpeg runtime inventory parsing."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

from qualify_ffmpeg_runtime import installed_apk_package_version, listed_capabilities


class TestFfmpegRuntimeQualification(unittest.TestCase):
    def test_lists_compiled_encoders_without_treating_headers_as_capabilities(self):
        output = """Encoders:
 V..... = Video
 V....D libx264              H.264 / AVC
 V..... h264_nvenc           NVIDIA NVENC H.264
 A..... aac                  AAC
 """
        self.assertEqual(
            listed_capabilities(output),
            ["aac", "h264_nvenc", "libx264"],
        )

    def test_reads_exact_package_version_from_alpine_database(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "installed"
            database.write_text(
                "P:busybox\\nV:1.36.1-r2\\n\\nP:ffmpeg\\nV:6.1.2-r2\\n",
                encoding="utf-8",
            )
            self.assertEqual(installed_apk_package_version("ffmpeg", database), "6.1.2-r2")

    def test_missing_package_is_rejected(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "installed"
            database.write_text("P:busybox\\nV:1.36.1-r2\\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                installed_apk_package_version("ffmpeg", database)

    def test_empty_inventory_is_empty(self):
        self.assertEqual(listed_capabilities("Encoders:\\n"), [])


if __name__ == "__main__":
    unittest.main()
