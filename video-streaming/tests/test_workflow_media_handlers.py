"""Contract tests for durable thumbnail and watermark handlers."""
import hashlib
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from video_streaming import settings
from video_streaming.workflows.media_handlers import build_media_handlers
from video_streaming.workflows.errors import PermanentOperationError
from video_streaming.execution.process_control import ProcessTreeTerminationError
from video_streaming.ffmpeg.package_validation import validate_package


class _Context:
    def __init__(self, artifacts):
        self.job_id = "job-media"
        self.attempt_id = "attempt-media"
        self.node_id = "media-node"
        self.input_artifacts = artifacts
        self.heartbeat_calls = 0
        self.cancelled = False

    def heartbeat(self):
        self.heartbeat_calls += 1
        return True

    def is_terminal(self):
        return self.cancelled

    def cancel(self, reason=None):
        self.cancelled = True


class _ArtifactStore:
    def __init__(self):
        self.objects = {}

    def add(self, uri, payload, logical_name=None):
        self.objects[uri] = payload
        return {
            "uri": uri,
            "size_bytes": len(payload),
            "checksum_sha256": hashlib.sha256(payload).hexdigest(),
            "logical_name": logical_name,
        }

    def download_file(
            self, uri, destination_path, expected_sha256=None, on_chunk=None):
        payload = self.objects[uri]
        digest = hashlib.sha256(payload).hexdigest()
        if expected_sha256 and expected_sha256 != digest:
            raise ValueError("checksum mismatch")
        with open(destination_path, "wb") as target:
            target.write(payload)
        if on_chunk and payload:
            on_chunk(len(payload))
        return {
            "path": destination_path,
            "size_bytes": len(payload),
            "checksum_sha256": digest,
        }

    def put_bytes(
            self, payload, logical_key, attempt_id, media_type=None, on_chunk=None):
        descriptor, path = tempfile.mkstemp(prefix="media-test-artifact-")
        try:
            with os.fdopen(descriptor, "wb") as target:
                target.write(payload)
            return self.put_file(
                path, logical_key, attempt_id,
                media_type=media_type, on_chunk=on_chunk,
            )
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def put_file(
            self, path, logical_key, attempt_id, media_type=None, on_chunk=None):
        with open(path, "rb") as source:
            payload = source.read()
        if on_chunk and payload:
            on_chunk(len(payload))
        digest = hashlib.sha256(payload).hexdigest()
        uri = "s3://artifacts/{}/{}".format(attempt_id, logical_key)
        self.objects[uri] = payload
        return {
            "uri": uri,
            "size_bytes": len(payload),
            "checksum_sha256": digest,
            "media_type": media_type,
            "readback_verified": True,
            "measurement_source": "object_store_head_object",
        }


def _raise_process_tree_termination():
    raise ProcessTreeTerminationError("Attempt cgroup remained populated")


def _context_with_manifest(store, include_watermark=False):
    video = store.add("s3://inputs/video", b"video-input")
    inputs = {
        "video": {
            "file_artifact": {
                **video,
                "logical_name": "input.video.file_artifact",
            },
            "probe_metadata": {},
        }
    }
    if include_watermark:
        watermark = store.add("s3://inputs/watermark", b"watermark-input")
        inputs["watermark"] = {
            "file_artifact": {
                **watermark,
                "logical_name": "input.watermark.file_artifact",
            },
            "probe_metadata": {},
        }
    manifest = store.add(
        "s3://inputs/manifest",
        json.dumps({"schema_version": 1, "inputs": inputs}).encode("utf-8"),
    )
    return _Context({"inputs-funnel": [{
        **manifest,
        "logical_name": "inputs.manifest",
        "artifact_type": "input_manifest",
    }]})


class DurableMediaHandlerTests(unittest.TestCase):
    def test_thumbnail_consumes_manifest_and_publishes_artifact(self):
        store = _ArtifactStore()
        context = _context_with_manifest(store)
        renderer_calls = []

        def renderer(**kwargs):
            renderer_calls.append(kwargs)
            with open(kwargs["output_path"], "wb") as target:
                target.write(b"jpeg-image")
            if kwargs["usage_callback"]:
                kwargs["usage_callback"]({
                    "process_id": "ffmpeg-thumbnail",
                    "cpu_seconds": 0.25,
                    "peak_memory_bytes": 1024,
                    "memory_duration_ms": 100,
                })

        def probe(path, **kwargs):
            self.assertTrue(os.path.isfile(path))
            return {"streams": [{
                "codec_type": "video", "width": 320, "height": 180,
            }]}

        handlers = build_media_handlers(
            store, thumbnail_renderer=renderer, media_probe=probe
        )
        result = handlers["video.thumbnail.generate"](
            {"parameters": {
                "thumbnail_time": "00:00:02",
                "scale_width": 320,
                "scale_height": 180,
                "use_watermark": False,
            }},
            context,
        )
        self.assertEqual(len(renderer_calls), 1)
        self.assertEqual(
            result["artifacts"][0]["logical_name"], "thumbnail.image"
        )
        self.assertIs(
            result["artifacts"][0]["metadata"]["readback_verified"], True
        )
        self.assertEqual(
            result["artifacts"][0]["metadata"]["measurement_source"],
            "object_store_head_object",
        )
        self.assertEqual(result["validation_report"]["width"], 320)
        self.assertEqual(result["metrics"]["cpu_seconds"], 0.25)
        self.assertGreaterEqual(context.heartbeat_calls, 4)

    def test_package_validation_rethrows_unverified_process_termination(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = os.path.join(directory, "master.m3u8")
            with patch(
                "video_streaming.ffmpeg.package_validation.validate_streaming_package",
                return_value={"rendition_names": [], "segments": 0},
            ), patch(
                "video_streaming.ffmpeg.package_validation._probe_package_metadata",
                side_effect=ProcessTreeTerminationError(
                    "Attempt cgroup remained populated"
                ),
            ):
                with self.assertRaises(ProcessTreeTerminationError):
                    validate_package(
                        directory,
                        "hls",
                        [],
                        manifest,
                        ffprobe_bin_path="ffprobe",
                    )

    def test_thumbnail_preserves_unverified_process_termination_failure(self):
        store = _ArtifactStore()
        context = _context_with_manifest(store)
        with tempfile.TemporaryDirectory() as parent:
            scratch_root = os.path.join(parent, "scratch")
            with patch.object(
                settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", scratch_root
            ):
                handlers = build_media_handlers(
                    store,
                    thumbnail_renderer=lambda **_kwargs: (
                        _raise_process_tree_termination()
                    ),
                )
                with self.assertRaises(ProcessTreeTerminationError):
                    handlers["video.thumbnail.generate"](
                        {"parameters": {
                            "thumbnail_time": 0,
                            "scale_width": 0,
                            "scale_height": 0,
                            "use_watermark": False,
                        }},
                        context,
                    )
            remaining = os.listdir(scratch_root)
            self.assertEqual(len(remaining), 1)
            self.assertTrue(os.path.isdir(os.path.join(scratch_root, remaining[0])))

    def test_thumbnail_consumes_watermark_video_dependency(self):
        store = _ArtifactStore()
        context = _context_with_manifest(store)
        watermarked = store.add("s3://outputs/watermarked", b"watermarked-video")
        context.input_artifacts["watermark-apply"] = [{
            **watermarked,
            "logical_name": "watermark.video",
            "artifact_type": "media_file",
        }]
        consumed = []

        def renderer(**kwargs):
            with open(kwargs["video_path"], "rb") as source:
                consumed.append(source.read())
            with open(kwargs["output_path"], "wb") as target:
                target.write(b"jpeg-image")

        handlers = build_media_handlers(
            store,
            thumbnail_renderer=renderer,
            media_probe=lambda *_args, **_kwargs: {
                "streams": [{
                    "codec_type": "video", "width": 10, "height": 10,
                }]
            },
        )
        handlers["video.thumbnail.generate"](
            {"parameters": {
                "thumbnail_time": 0,
                "scale_width": 0,
                "scale_height": 0,
                "use_watermark": True,
            }},
            context,
        )
        self.assertEqual(consumed, [b"watermarked-video"])

    def test_hls_and_dash_package_handlers_publish_directory_manifests(self):
        store = _ArtifactStore()
        context = _context_with_manifest(store)

        class _Representation:
            class _Size:
                height = 720
            size = _Size()

        class _Protocol:
            def __init__(self):
                self.reps = [_Representation()]

            def fragmented_mp4(self):
                return None

            def representations(self, *representations):
                self.reps = list(representations)

            def output(self, output_path, run_command=False):
                self.output_ = output_path
                with open(output_path, "wb") as target:
                    target.write(b"master-manifest")
                with open(os.path.join(os.path.dirname(output_path), "segment-1"), "wb") as target:
                    target.write(b"segment")
                return self

        class _Video:
            def hls(self, _format):
                return _Protocol()

            def dash(self, _format):
                return _Protocol()

        def ordered_files(directory, manifest_name, protocol):
            entries = []
            for root, _directories, filenames in os.walk(directory):
                for filename in filenames:
                    path = os.path.join(root, filename)
                    relative = os.path.relpath(path, directory).replace(os.sep, "/")
                    entries.append((path, relative, os.path.getsize(path)))
            return sorted(entries, key=lambda item: item[1] == manifest_name)

        class _Format:
            def multiply(self):
                return 2

        class _FormatFactory:
            def get_format_class(self, *_args, **_kwargs):
                return _Format()

        class _Validation:
            def require_valid(self):
                return None

            def as_dict(self):
                return {"valid": True, "errors": []}

        probe_calls = []

        def managed_probe(path, **kwargs):
            probe_calls.append((path, kwargs))
            return {
                "streams": [
                    {
                        "codec_type": "video",
                        "width": 1920,
                        "height": 1080,
                        "bit_rate": "4000000",
                    },
                    {"codec_type": "audio", "bit_rate": "128000"},
                ],
                "format": {"bit_rate": "4128000"},
            }

        commands = []
        results = []

        def capture_command(command, **_kwargs):
            commands.append(command)

        with tempfile.TemporaryDirectory() as scratch_parent:
            scratch_root = os.path.join(
                scratch_parent, "attempt'scratch__COLON__with\\backslash"
            )
            input_path = os.path.join(
                scratch_root, "source__COLON__with\\backslash"
            )
            with patch.object(
                settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", scratch_root
            ):
                handlers = build_media_handlers(store, media_probe=managed_probe)
                for protocol in ("hls", "dash"):
                    with self.subTest(protocol=protocol), \
                         patch("video_streaming.workflows.media_handlers.ffmpeg_streaming.input",
                               return_value=_Video()), \
                         patch("video_streaming.workflows.media_handlers.VideoEncodingFormats",
                               return_value=_FormatFactory()), \
                         patch("video_streaming.workflows.media_handlers.input_args",
                               return_value=["-i", input_path]), \
                         patch("video_streaming.workflows.media_handlers.stream_args",
                               side_effect=lambda media: [media.output_]), \
                         patch("video_streaming.workflows.media_handlers.run_streaming_process",
                               side_effect=capture_command), \
                         patch("video_streaming.workflows.media_handlers.validate_package",
                               return_value=_Validation()), \
                         patch("video_streaming.workflows.media_handlers.ordered_package_files",
                               side_effect=ordered_files):
                        result = handlers["video.{}.package".format(protocol)](
                            {"parameters": {
                                "protocol": protocol,
                                "key": "exports/master.{}".format(
                                    "m3u8" if protocol == "hls" else "mpd"
                                ),
                                "quality_names": [],
                                "custom_qualities": [],
                                "use_watermark": False,
                                "fragmented": protocol == "hls",
                            }},
                            context,
                        )
                        results.append((protocol, result))
            self.assertEqual(len(commands), 2)
            for command in commands:
                self.assertEqual(command[1:3], ["-i", input_path])
                self.assertTrue(command[-1].startswith(scratch_root + os.sep))
                self.assertIn("attempt'scratch", command[-1])
                self.assertIn("__COLON__", command[-1])
                self.assertIn(chr(92), command[-1])
                self.assertEqual(command[-1].count("'"), 1)
                self.assertNotIn('"', command[-1])
                self.assertIn("__COLON__", command[2])
                self.assertIn(chr(92), command[2])
            for protocol, result in results:
                logical_names = {
                    artifact["logical_name"] for artifact in result["artifacts"]
                }
                self.assertIn("package.{}_manifest".format(protocol), logical_names)
                self.assertIn("package.directory_manifest", logical_names)
                directory_record = next(
                    item for item in result["artifacts"]
                    if item["logical_name"] == "package.directory_manifest"
                )
                manifest = json.loads(
                    store.objects[directory_record["uri"]].decode("utf-8")
                )
                self.assertEqual(manifest["protocol"], protocol)
                self.assertGreaterEqual(len(manifest["files"]), 2)
                self.assertNotIn(
                    "video-source", [item["path"] for item in manifest["files"]]
                )
                self.assertEqual(
                    manifest["files"][-1]["path"],
                    os.path.basename("exports/master.{}".format(
                        "m3u8" if protocol == "hls" else "mpd"
                    )),
                )
                self.assertTrue(any(
                    item["path"].endswith(
                        ".m3u8" if protocol == "hls" else ".mpd"
                    ) for item in manifest["files"]
                ))
        self.assertEqual(len(probe_calls), 2)
        self.assertTrue(all(
            isinstance(call[1]["ffprobe_bin_path"], str)
            and call[1]["ffprobe_bin_path"]
            and call[1]["timeout_seconds"] > 0
            and callable(call[1]["should_cancel"])
            and callable(call[1]["on_usage"])
            for call in probe_calls
        ))

    def test_package_preserves_unverified_process_termination_failure(self):
        store = _ArtifactStore()
        context = _context_with_manifest(store)

        class _Representation:
            class _Size:
                height = 720
            size = _Size()

        class _Protocol:
            def __init__(self):
                self.reps = [_Representation()]

            def fragmented_mp4(self):
                return None

            def representations(self, *representations):
                self.reps = list(representations)

            def output(self, output_path, run_command=False):
                self.output_ = output_path
                with open(output_path, "wb") as target:
                    target.write(b"master-manifest")
                with open(
                    os.path.join(os.path.dirname(output_path), "segment-1"), "wb"
                ) as target:
                    target.write(b"segment")
                return self

        class _Video:
            def hls(self, _format):
                return _Protocol()

        class _Format:
            def multiply(self):
                return 2

        class _FormatFactory:
            def get_format_class(self, *_args, **_kwargs):
                return _Format()

        handlers = build_media_handlers(
            store,
            media_probe=lambda *_args, **_kwargs: {
                "streams": [{
                    "codec_type": "video", "width": 1920, "height": 1080,
                    "bit_rate": "4000000",
                }, {"codec_type": "audio", "bit_rate": "128000"}],
                "format": {"bit_rate": "4128000"},
            },
        )
        with tempfile.TemporaryDirectory() as parent:
            scratch_root = os.path.join(parent, "scratch")
            with patch.object(
                settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", scratch_root
            ), patch(
                "video_streaming.workflows.media_handlers.ffmpeg_streaming.input",
                return_value=_Video(),
            ), patch(
                "video_streaming.workflows.media_handlers.VideoEncodingFormats",
                return_value=_FormatFactory(),
            ), patch(
                "video_streaming.workflows.media_handlers.input_args",
                return_value=["-i", "video-source"],
            ), patch(
                "video_streaming.workflows.media_handlers.stream_args",
                side_effect=lambda media: [media.output_],
            ), patch(
                "video_streaming.workflows.media_handlers.run_streaming_process",
                side_effect=ProcessTreeTerminationError(
                    "Attempt cgroup remained populated"
                ),
            ):
                with self.assertRaises(ProcessTreeTerminationError):
                    handlers["video.hls.package"](
                        {"parameters": {
                            "protocol": "hls",
                            "key": "exports/master.m3u8",
                            "quality_names": [],
                            "custom_qualities": [],
                            "use_watermark": False,
                            "fragmented": True,
                        }},
                        context,
                    )
            remaining = os.listdir(scratch_root)
            self.assertEqual(len(remaining), 1)
            self.assertTrue(os.path.isdir(os.path.join(scratch_root, remaining[0])))

    def test_watermark_preserves_unverified_process_termination_failure(self):
        store = _ArtifactStore()
        context = _context_with_manifest(store, include_watermark=True)
        handlers = build_media_handlers(
            store,
            media_probe=lambda *_args, **_kwargs: {
                "streams": [
                    {"codec_type": "video", "width": 1920, "height": 1080},
                    {"codec_type": "audio"},
                ]
            },
        )

        class _Stream:
            def __init__(self, path=None):
                self.path = path

            def output(self, path):
                self.path = path
                return self

        class _Input:
            audio = "source-audio-stream"

        with tempfile.TemporaryDirectory() as parent:
            scratch_root = os.path.join(parent, "scratch")
            with patch.object(
                settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", scratch_root
            ), patch(
                "video_streaming.workflows.media_handlers.ffmpeg.input",
                side_effect=lambda *_args, **_kwargs: _Input(),
            ), patch(
                "video_streaming.workflows.media_handlers.ffmpeg.filter",
                return_value=_Stream(),
            ), patch(
                "video_streaming.workflows.media_handlers.ffmpeg.output",
                side_effect=lambda *_streams: _Stream(_streams[-1]),
            ), patch(
                "video_streaming.workflows.media_handlers.ffmpeg.compile",
                side_effect=lambda stream, **_kwargs: ["ffmpeg", stream.path],
            ), patch(
                "video_streaming.workflows.media_handlers.run_cancellable_process",
                side_effect=ProcessTreeTerminationError(
                    "Attempt cgroup remained populated"
                ),
            ):
                with self.assertRaises(ProcessTreeTerminationError):
                    handlers["video.watermark.apply"](
                        {"parameters": {}}, context
                    )
            remaining = os.listdir(scratch_root)
            self.assertEqual(len(remaining), 1)
            self.assertTrue(os.path.isdir(os.path.join(scratch_root, remaining[0])))

    def test_watermark_process_publishes_video_artifact_without_celery(self):
        store = _ArtifactStore()
        context = _context_with_manifest(store, include_watermark=True)
        handlers = build_media_handlers(
            store,
            media_probe=lambda *_args, **_kwargs: {
                "streams": [{
                    "codec_type": "video",
                    "width": 1920,
                    "height": 1080,
                    "codec_name": "h264",
                }, {
                    "codec_type": "audio",
                    "codec_name": "aac",
                }]
            },
        )

        class _Stream:
            def __init__(self, path=None):
                self.path = path

            def output(self, path):
                self.path = path
                return self

        class _Input:
            audio = "source-audio-stream"

        def fake_run(command, **kwargs):
            output_path = command[-1]
            with open(output_path, "wb") as target:
                target.write(b"watermarked-mp4")
            if kwargs["on_usage"]:
                kwargs["on_usage"]({
                    "process_id": "ffmpeg-watermark",
                    "cpu_seconds": 1.0,
                    "peak_memory_bytes": 4096,
                    "memory_duration_ms": 250,
                })

        with patch(
            "video_streaming.workflows.media_handlers.ffmpeg.input",
            side_effect=lambda *_args, **_kwargs: _Input(),
        ), patch(
            "video_streaming.workflows.media_handlers.ffmpeg.filter",
            return_value=_Stream(),
        ), patch(
            "video_streaming.workflows.media_handlers.ffmpeg.output",
            side_effect=lambda *_streams: _Stream(_streams[-1]),
        ) as output, patch(
            "video_streaming.workflows.media_handlers.ffmpeg.compile",
            side_effect=lambda stream, **_kwargs: ["ffmpeg", stream.path],
        ), patch(
            "video_streaming.workflows.media_handlers.run_cancellable_process",
            side_effect=fake_run,
        ):
            result = handlers["video.watermark.apply"](
                {"parameters": {}}, context
            )

        self.assertEqual(output.call_args.args[1], "source-audio-stream")
        self.assertEqual(result["artifacts"][0]["logical_name"], "watermark.video")
        self.assertEqual(result["validation_report"]["width"], 1920)
        self.assertEqual(result["metrics"]["output_bytes"], len(b"watermarked-mp4"))

    def test_package_handler_rejects_direct_plan_over_rendition_limit(self):
        store = _ArtifactStore()
        context = _context_with_manifest(store)
        handlers = build_media_handlers(store)

        with self.assertRaisesRegex(
                PermanentOperationError, "at most 127 total renditions"):
            handlers["video.hls.package"](
                {"parameters": {
                    "protocol": "hls",
                    "quality_names": ["360p"] * 128,
                    "custom_qualities": [],
                }},
                context,
            )

        self.assertEqual(context.heartbeat_calls, 0)

    def test_thumbnail_rejects_missing_manifest_dependency(self):
        store = _ArtifactStore()
        handlers = build_media_handlers(store)
        with self.assertRaises(Exception):
            handlers["video.thumbnail.generate"](
                {"parameters": {"thumbnail_time": 0}},
                _Context({}),
            )


if __name__ == "__main__":
    unittest.main()
