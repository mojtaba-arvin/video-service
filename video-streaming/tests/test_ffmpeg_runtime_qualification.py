"""Unit tests for FFmpeg runtime inventory parsing."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

from qualify_ffmpeg_runtime import listed_capabilities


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

    def test_empty_inventory_is_empty(self):
        self.assertEqual(listed_capabilities("Encoders:\\n"), [])


if __name__ == "__main__":
    unittest.main()
