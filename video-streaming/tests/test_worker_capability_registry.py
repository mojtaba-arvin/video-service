"""Worker lifecycle tests for the short-lived FFmpeg capability registry."""
import json
import platform
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from video_streaming.workflows import worker_capability_registry as registry


IMAGE = "sha256:" + ("a" * 64)
VERSION = "ffmpeg version 6.1.2"
PROFILE = {
    "profile_id": "h264-hls-144p",
    "codec": "h264",
    "encoder": "libx264",
    "width": 256,
    "height": 144,
    "pixel_format": "yuv420p",
    "packaging": "hls",
    "path": "software",
}


def config(path):
    return SimpleNamespace(
        FFMPEG_CAPABILITY_REGISTRY_PATH=str(path),
        VIDEO_SERVICE_IMAGE_IDENTITY=IMAGE,
        FFMPEG_BIN_PATH="ffmpeg",
        FFMPEG_CAPABILITY_SMOKE_TIMEOUT_SECONDS=5.0,
        FFMPEG_CAPABILITY_EVIDENCE_MAX_AGE_SECONDS=3600.0,
        FFMPEG_CAPABILITY_HEARTBEAT_MAX_AGE_SECONDS=120.0,
    )


def verified_document(now=1000):
    record = dict(
        PROFILE,
        status="verified",
        reason="synthetic smoke test passed",
        ffmpeg_version=VERSION,
        image_identity=IMAGE,
        worker_architecture=platform.machine(),
        smoke_test_id="b" * 64,
    )
    return {
        "schema_version": 2,
        "generated_at_unix": now,
        "last_heartbeat_unix": now,
        "image_identity": IMAGE,
        "ffmpeg_version": VERSION,
        "worker_architecture": platform.machine(),
        "records": [record],
        "advertised_capabilities": [record],
    }


class WorkerCapabilityRegistryTests(unittest.TestCase):
    def test_configured_ffmpeg_must_match_the_probe_executable(self):
        cfg = SimpleNamespace(FFMPEG_BIN_PATH="/opt/ffmpeg")
        def resolve(path):
            return {
                "/opt/ffmpeg": "/opt/ffmpeg",
                "ffmpeg": "/usr/bin/ffmpeg",
            }.get(path)
        with patch.object(registry.shutil, "which", side_effect=resolve):
            with self.assertRaisesRegex(RuntimeError, "does not resolve"):
                registry._configured_ffmpeg_executable(cfg)

    @patch("video_streaming.workflows.worker_capability_registry.probe_capabilities", return_value={
        "status": "candidate_inventory", "records": [], "devices": []
    })
    @patch("video_streaming.workflows.worker_capability_registry.build_capability_matrix")
    @patch("video_streaming.workflows.worker_capability_registry._current_ffmpeg_version", return_value=VERSION)
    def test_worker_registration_writes_atomic_provenance_registry(self, version, build, probe):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "runtime" / "capabilities.json"
            build.return_value = verified_document(1000)
            result = registry.register_worker_capabilities(
                config(path), profiles=[PROFILE], now_unix=1000
            )
            self.assertEqual(result["status"], "registered")
            self.assertEqual(result["verified_profile_count"], 1)
            document = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(document["last_heartbeat_unix"], 1000)
            self.assertTrue(document["worker_registration_id"])
            self.assertEqual(document["image_identity"], IMAGE)
            self.assertFalse(path.with_name(path.name + ".tmp").exists())
            build.assert_called_once()
            probe.assert_called_once_with(IMAGE)

    @patch("video_streaming.workflows.worker_capability_registry._current_ffmpeg_version")
    def test_missing_immutable_image_identity_removes_stale_registry(self, version):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capabilities.json"
            path.write_text("stale", encoding="utf-8")
            cfg = config(path)
            cfg.VIDEO_SERVICE_IMAGE_IDENTITY = "mutable:latest"
            result = registry.register_worker_capabilities(
                cfg, profiles=[PROFILE], now_unix=1000
            )
            self.assertEqual(result["status"], "unavailable")
            self.assertFalse(path.exists())
            version.assert_not_called()

    def test_heartbeat_refresh_changes_liveness_not_smoke_evidence_time(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capabilities.json"
            document = verified_document(1000)
            path.write_text(json.dumps(document), encoding="utf-8")
            self.assertTrue(registry.refresh_worker_capability_heartbeat(
                config(path), now_unix=1050
            ))
            refreshed = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(refreshed["generated_at_unix"], 1000)
            self.assertEqual(refreshed["last_heartbeat_unix"], 1050)

    @patch("video_streaming.workflows.worker_capability_registry._current_ffmpeg_version", return_value=VERSION)
    def test_api_loader_requires_exact_image_and_live_worker_heartbeat(self, version):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capabilities.json"
            path.write_text(json.dumps(verified_document(1000)), encoding="utf-8")
            self.assertEqual(
                len(registry.load_verified_runtime_capabilities(
                    config(path), now_unix=1050
                )),
                1,
            )
            stale = verified_document(1000)
            stale["last_heartbeat_unix"] = 900
            path.write_text(json.dumps(stale), encoding="utf-8")
            self.assertEqual(
                registry.load_verified_runtime_capabilities(
                    config(path), now_unix=1050
                ),
                [],
            )
            stale["last_heartbeat_unix"] = 1050
            stale["image_identity"] = "sha256:" + ("c" * 64)
            path.write_text(json.dumps(stale), encoding="utf-8")
            self.assertEqual(
                registry.load_verified_runtime_capabilities(
                    config(path), now_unix=1050
                ),
                [],
            )

    def test_worker_shutdown_removes_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capabilities.json"
            path.write_text("registered", encoding="utf-8")
            registry.unregister_worker_capabilities(config(path))
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
