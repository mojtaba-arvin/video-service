"""Integration tests for bounded FFmpeg scene analysis."""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from video_streaming.ffmpeg.scene_detection import (
    SceneDetectionError,
    SceneDetectionLimits,
    SceneAnalysisResult,
    analyze_scene,
    validate_scene_analysis_result,
)


IMAGE_DIGEST = "sha256:" + ("a" * 64)


class SceneDetectionIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            raise unittest.SkipTest("FFmpeg and ffprobe are required for scene fixtures")
        cls.temp_dir = tempfile.TemporaryDirectory(prefix="video-service-scene-")
        cls.root = Path(cls.temp_dir.name)
        cls.cuts = cls.root / "cuts.mkv"
        cls.fade = cls.root / "fade.mkv"
        cls.low_motion = cls.root / "low-motion.mkv"
        cls.high_motion = cls.root / "high-motion.mkv"
        cls._make_cuts(cls.cuts)
        cls._make_single_source(cls.fade, "color=c=white:s=64x64:r=10:d=2",
                                "fade=t=in:st=0:d=1,fade=t=out:st=1:d=1")
        cls._make_single_source(cls.low_motion, "color=c=gray:s=64x64:r=10:d=2")
        cls._make_single_source(cls.high_motion, "testsrc2=s=64x64:r=10:d=2")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_dir.cleanup()

    @classmethod
    def _run_ffmpeg(cls, command: list[str]) -> None:
        subprocess.run(
            command,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=30,
        )

    @classmethod
    def _make_cuts(cls, output: Path) -> None:
        cls._run_ffmpeg([
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=red:s=64x64:r=10:d=1",
            "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10:d=1",
            "-f", "lavfi", "-i", "color=c=green:s=64x64:r=10:d=1",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "ffv1", "-pix_fmt", "yuv420p",
            "-y", str(output),
        ])

    @classmethod
    def _make_single_source(
        cls, output: Path, source: str, video_filter: str | None = None
    ) -> None:
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", source,
        ]
        if video_filter:
            command.extend(["-vf", video_filter])
        command.extend([
            "-c:v", "ffv1", "-pix_fmt", "yuv420p", "-y", str(output),
        ])
        cls._run_ffmpeg(command)

    def _assert_contiguous(self, result: SceneAnalysisResult) -> None:
        self.assertTrue(result.shots)
        self.assertEqual(result.shots[0].start_ms, 0)
        self.assertEqual(result.shots[-1].end_ms, result.source_duration_ms)
        previous_end = 0
        for shot in result.shots:
            self.assertEqual(shot.start_ms, previous_end)
            self.assertGreater(shot.end_ms, shot.start_ms)
            self.assertTrue(math.isfinite(shot.complexity_score))
            self.assertGreaterEqual(shot.complexity_score, 0)
            self.assertLessEqual(shot.complexity_score, 1)
            previous_end = shot.end_ms

    def test_hard_cuts_create_three_contiguous_shots(self) -> None:
        result = analyze_scene(self.cuts)
        self.assertEqual(len(result.shots), 3)
        self.assertEqual(result.frame_count, 30)
        self.assertAlmostEqual(result.shots[1].start_ms, 1000, delta=100)
        self.assertAlmostEqual(result.shots[2].start_ms, 2000, delta=100)
        self.assertEqual(result.scene_model_version, "scdet-entropy-v1")
        self.assertEqual(result.sampling_policy, "all-decoded-frames-v1")
        self.assertRegex(result.source_sha256, r"^[0-9a-f]{64}$")
        self.assertRegex(result.ffmpeg_buildconf_sha256, r"^[0-9a-f]{64}$")
        self._assert_contiguous(result)

    def test_fades_are_deterministic_and_do_not_create_empty_shots(self) -> None:
        first = analyze_scene(self.fade)
        second = analyze_scene(self.fade)
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(first.analysis_fingerprint, second.analysis_fingerprint)
        self._assert_contiguous(first)

    def test_spatiotemporal_entropy_distinguishes_low_and_high_motion(self) -> None:
        low = analyze_scene(self.low_motion)
        high = analyze_scene(self.high_motion)
        low_score = sum(s.complexity_score for s in low.shots) / len(low.shots)
        high_score = sum(s.complexity_score for s in high.shots) / len(high.shots)
        self.assertLessEqual(low_score, 0.05)
        self.assertGreater(high_score, low_score + 0.1)

    def test_analysis_is_unqualified_without_verified_image_digest(self) -> None:
        result = analyze_scene(self.cuts)
        self.assertFalse(result.qualified_for_planning)
        with self.assertRaises(SceneDetectionError):
            result.to_planner_shots()

    def test_planner_export_requires_explicit_image_qualification(self) -> None:
        result = analyze_scene(
            self.cuts,
            image_identity=IMAGE_DIGEST,
            image_qualification_verified=True,
        )
        self.assertTrue(result.qualified_for_planning)
        planner_shots = result.to_planner_shots()
        self.assertEqual(len(planner_shots), len(result.shots))
        self.assertEqual(
            set(planner_shots[0]),
            {"shot_id", "start_ms", "end_ms", "complexity_score"},
        )

    def test_frame_count_shot_count_and_scratch_limits_fail_closed(self) -> None:
        with self.assertRaises(SceneDetectionError):
            analyze_scene(self.low_motion, limits=SceneDetectionLimits(max_frames=1))
        with self.assertRaises(SceneDetectionError):
            analyze_scene(self.cuts, limits=SceneDetectionLimits(max_shots=1))
        with self.assertRaises(SceneDetectionError):
            analyze_scene(self.low_motion, limits=SceneDetectionLimits(max_input_bytes=1))
        with self.assertRaises(SceneDetectionError):
            analyze_scene(self.low_motion, limits=SceneDetectionLimits(max_scratch_bytes=1))

    def test_timeout_and_invalid_image_identity_fail_closed(self) -> None:
        with self.assertRaises(SceneDetectionError):
            analyze_scene(
                self.low_motion,
                limits=SceneDetectionLimits(timeout_seconds=0.000001),
            )
        with self.assertRaises(ValueError):
            analyze_scene(self.low_motion, image_identity="mutable:latest")


if __name__ == "__main__":
    unittest.main()


class SceneDetectionValidationTests(unittest.TestCase):
    @staticmethod
    def _qualified_document():
        document = {
            "schema_version": 1,
            "status": "qualified",
            "qualified_for_planning": True,
            "source_sha256": "a" * 64,
            "source_size_bytes": 1024,
            "source_duration_ms": 1000,
            "width": 1280,
            "height": 720,
            "frame_count": 1,
            "observed_cut_count": 0,
            "suppressed_cut_count": 0,
            "merged_short_tail": False,
            "scene_model_version": "scene-v1",
            "complexity_model_version": "complexity-v1",
            "sampling_policy": "bounded-uniform-v1",
            "scdet_filter": "scdet=threshold=15",
            "scdet_threshold": 15.0,
            "min_shot_duration_ms": 500,
            "complexity_formula": "entropy-v1",
            "ffmpeg_version": "ffmpeg-test",
            "ffprobe_version": "ffprobe-test",
            "ffmpeg_buildconf_sha256": "b" * 64,
            "container_image_digest": IMAGE_DIGEST,
            "image_qualification_verified": True,
            "scratch_space_peak_bytes": 1024,
            "shots": [{
                "shot_id": "shot-0001",
                "start_ms": 0,
                "end_ms": 1000,
                "frame_count": 1,
                "complexity_score": 0.5,
                "mean_luma_spatial_entropy": 0.5,
                "mean_luma_temporal_entropy": 0.5,
                "cut_score_at_start": 0.0,
            }],
        }
        fingerprint_payload = dict(document)
        document["analysis_fingerprint"] = hashlib.sha256(
            json.dumps(
                fingerprint_payload,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        return document

    def test_scene_shot_timestamps_must_be_integers_not_booleans(self):
        for invalid in (500.5, True, "500"):
            with self.subTest(invalid=invalid):
                document = self._qualified_document()
                document["shots"][0]["end_ms"] = invalid
                fingerprint_payload = dict(document)
                fingerprint_payload.pop("analysis_fingerprint")
                document["analysis_fingerprint"] = hashlib.sha256(
                    json.dumps(
                        fingerprint_payload,
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode("utf-8")
                ).hexdigest()
                with self.assertRaisesRegex(SceneDetectionError, "integer timestamp"):
                    validate_scene_analysis_result(document)

    def test_scene_shot_timestamps_accept_contiguous_integers(self):
        result = validate_scene_analysis_result(self._qualified_document())
        self.assertEqual(result.shots[0].start_ms, 0)
        self.assertEqual(result.shots[0].end_ms, 1000)
