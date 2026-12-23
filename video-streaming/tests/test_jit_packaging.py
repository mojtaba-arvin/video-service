"""Regression tests for the isolated JIT CMAF packaging prototype."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import subprocess
import hashlib
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from tools.benchmark_jit_packaging import probe_media, validate_packaged_media

from video_streaming.ffmpeg.jit_packaging import (
    AtomicPackageCache,
    PackageIdentity,
    ffmpeg_copy_command,
    package_or_fallback,
    validate_track_timing,
    run_ffmpeg_copy_package,
    validate_package_files,
)


class JitPackageCacheTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.identity = PackageIdentity(
            asset_id="asset-1",
            asset_version="v3",
            profile_version="h264-720p-v1",
            source_sha256="a" * 64,
            protocol="hls",
        )
        self.cache = AtomicPackageCache(self.root / "cache")

    def build(self, directory):
        (directory / "segment_00001.m4s").write_bytes(b"segment")
        (directory / "master.m3u8").write_text(
            "#EXTM3U\n#EXT-X-MAP:URI=\"init.mp4\"\nsegment_00001.m4s\n#EXT-X-ENDLIST\n",
            encoding="utf-8",
        )
        (directory / "init.mp4").write_bytes(b"init")
        return "master.m3u8"

    def validate(self, directory, manifest):
        self.assertTrue(manifest.is_file())
        self.assertTrue((directory / "segment_00001.m4s").is_file())
        self.assertTrue((directory / "init.mp4").is_file())

    def test_identity_is_stable_and_versions_protocol_and_drm_are_keyed(self):
        self.assertEqual(self.identity.cache_key(), self.identity.cache_key())
        self.assertNotEqual(
            self.identity.cache_key(),
            PackageIdentity(**dict(
                asset_id="asset-1", asset_version="v4",
                profile_version="h264-720p-v1", source_sha256="a" * 64,
                protocol="hls",
            )).cache_key(),
        )
        self.assertNotEqual(
            self.identity.cache_key(),
            PackageIdentity(
                asset_id="asset-1", asset_version="v3",
                profile_version="h264-720p-v1", source_sha256="a" * 64,
                protocol="dash",
            ).cache_key(),
        )

        rotated_key = PackageIdentity(
            asset_id="asset-1", asset_version="v3",
            profile_version="h264-720p-v1", source_sha256="a" * 64,
            protocol="hls", drm_profile="cbcs", drm_key_version="key-v2",
        )
        self.assertNotEqual(self.identity.cache_key(), rotated_key.cache_key())

    def test_concurrent_cache_fills_publish_one_complete_package(self):
        calls = []
        calls_lock = threading.Lock()

        def slow_build(directory):
            with calls_lock:
                calls.append(1)
            (directory / "init.mp4").write_bytes(b"init")
            (directory / "segment_00001.m4s").write_bytes(b"segment")
            time.sleep(0.08)
            (directory / "master.m3u8").write_text(
                "#EXTM3U\nsegment_00001.m4s\n#EXT-X-ENDLIST\n", encoding="utf-8"
            )
            return "master.m3u8"

        def get():
            return self.cache.get_or_create(
                self.identity, slow_build, self.validate
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: get(), range(8)))

        self.assertEqual(len(calls), 1)
        self.assertEqual(sum(not item.cache_hit for item in results), 1)
        for result in results:
            self.assertTrue(result.manifest.is_file())
            self.assertTrue((result.directory / "segment_00001.m4s").is_file())

    def test_manifest_bytes_are_deterministic_for_fixed_inputs(self):
        first_cache = AtomicPackageCache(self.root / "one")
        second_cache = AtomicPackageCache(self.root / "two")
        first = first_cache.get_or_create(self.identity, self.build)
        second = second_cache.get_or_create(self.identity, self.build)
        self.assertEqual(
            hashlib.sha256(first.manifest.read_bytes()).hexdigest(),
            hashlib.sha256(second.manifest.read_bytes()).hexdigest(),
        )

    def test_version_change_creates_an_independent_cache_entry(self):
        first = self.cache.get_or_create(self.identity, self.build)
        newer = PackageIdentity(
            asset_id="asset-1", asset_version="v4",
            profile_version="h264-720p-v1", source_sha256="a" * 64,
            protocol="hls",
        )
        second = self.cache.get_or_create(newer, self.build)
        self.assertNotEqual(first.directory, second.directory)
        self.assertTrue(first.manifest.is_file())
        self.assertTrue(second.manifest.is_file())

    def test_invalidation_removes_only_the_selected_version(self):
        first = self.cache.get_or_create(self.identity, self.build)
        newer = PackageIdentity(
            asset_id="asset-1", asset_version="v4",
            profile_version="h264-720p-v1", source_sha256="a" * 64,
            protocol="hls",
        )
        second = self.cache.get_or_create(newer, self.build)
        self.assertTrue(self.cache.invalidate(self.identity))
        self.assertFalse(first.directory.exists())
        self.assertTrue(second.directory.exists())
        self.assertTrue(second.manifest.is_file())
        self.assertTrue(self.cache.get_or_create(newer, self.build).cache_hit)
        self.assertFalse(self.cache.invalidate(self.identity))

    def test_failed_build_never_publishes_partial_directory(self):
        def fail(directory):
            (directory / "partial.m4s").write_bytes(b"partial")
            raise RuntimeError("simulated packaging failure")

        with self.assertRaises(RuntimeError):
            self.cache.get_or_create(self.identity, fail)
        self.assertEqual(
            [path for path in (self.root / "cache").iterdir()
             if path.is_dir()],
            [],
        )


    def test_hls_manifest_references_must_exist_before_publication(self):
        package = self.root / "hls"
        package.mkdir()
        (package / "init.mp4").write_bytes(b"init")
        (package / "segment.m4s").write_bytes(b"segment")
        manifest = package / "master.m3u8"
        manifest.write_text(
            '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\nsegment.m4s\n#EXT-X-ENDLIST\n',
            encoding="utf-8",
        )
        self.assertTrue(validate_package_files(package, manifest))
        manifest.write_text(
            '#EXTM3U\n#EXT-X-MAP:URI="missing.mp4"\nsegment.m4s\n#EXT-X-ENDLIST\n',
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            validate_package_files(package, manifest)


    def test_dash_template_references_are_resolved_per_adaptation_set(self):
        package = self.root / "dash"
        package.mkdir()
        for name in ("init-video.m4s", "video-00001.m4s",
                     "init-audio.m4s", "audio-00001.m4s"):
            (package / name).write_bytes(b"segment")
        manifest = package / "manifest.mpd"
        manifest.write_text(
            '<MPD><Period>'
            '<AdaptationSet><SegmentTemplate initialization="init-video.m4s" media="video-$Number%05d$.m4s">'
            '<SegmentTimeline><S d="4" r="0"/></SegmentTimeline></SegmentTemplate>'
            '<Representation id="video"/></AdaptationSet>'
            '<AdaptationSet><SegmentTemplate initialization="init-audio.m4s" media="audio-$Number%05d$.m4s">'
            '<SegmentTimeline><S d="4" r="0"/></SegmentTimeline></SegmentTemplate>'
            '<Representation id="audio"/></AdaptationSet>'
            '</Period></MPD>',
            encoding="utf-8",
        )
        self.assertTrue(validate_package_files(package, manifest))

    def test_hls_follows_m3u_variant_playlists_and_requires_endlist_for_vod(self):
        package = self.root / "hls-m3u"
        (package / "video").mkdir(parents=True)
        (package / "video" / "segment.m4s").write_bytes(b"segment")
        (package / "video" / "index.m3u").write_text(
            "#EXTM3U\n#EXTINF:4.0,\nsegment.m4s\n#EXT-X-ENDLIST\n",
            encoding="utf-8",
        )
        manifest = package / "master.m3u8"
        manifest.write_text(
            "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nvideo/index.m3u\n",
            encoding="utf-8",
        )
        self.assertTrue(validate_package_files(package, manifest))

        (package / "video" / "index.m3u").write_text(
            "#EXTM3U\n#EXTINF:4.0,\nsegment.m4s\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "missing #EXT-X-ENDLIST"):
            validate_package_files(package, manifest)

    def test_hls_iframe_playlist_references_are_resolved_recursively(self):
        root = self.root / "iframe-package"
        nested = root / "iframes"
        nested.mkdir(parents=True)
        (root / "master.m3u8").write_text(
            "#EXTM3U\n"
            "#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=200000,"
            "URI=\"iframes/iframe.m3u8\"\n",
            encoding="utf-8",
        )
        (nested / "iframe.m3u8").write_text(
            "#EXTM3U\n#EXTINF:2.0,\niframe-000.ts\n#EXT-X-ENDLIST\n",
            encoding="utf-8",
        )
        (nested / "iframe-000.ts").write_bytes(b"iframe-segment")

        self.assertTrue(validate_package_files(root, root / "master.m3u8"))

    def test_hls_nested_renditions_resolve_references_from_each_playlist(self):
        package = self.root / "hls-nested"
        (package / "video").mkdir(parents=True)
        (package / "audio").mkdir(parents=True)
        (package / "video" / "init.mp4").write_bytes(b"video-init")
        (package / "video" / "segment.m4s").write_bytes(b"video-segment")
        (package / "audio" / "segment.aac").write_bytes(b"audio-segment")
        (package / "audio" / "index.m3u8").write_text(
            "#EXTM3U\n#EXTINF:4.0,\nsegment.aac\n#EXT-X-ENDLIST\n",
            encoding="utf-8",
        )
        (package / "video" / "index.m3u8").write_text(
            '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:4.0,\nsegment.m4s\n#EXT-X-ENDLIST\n',
            encoding="utf-8",
        )
        manifest = package / "master.m3u8"
        manifest.write_text(
            '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",URI="audio/index.m3u8"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=1000000,AUDIO="audio"\nvideo/index.m3u8\n',
            encoding="utf-8",
        )
        self.assertTrue(validate_package_files(package, manifest))

    def test_hls_rejects_empty_manifest_and_package_escape(self):
        package = self.root / "hls-invalid"
        package.mkdir()
        manifest = package / "master.m3u8"
        manifest.write_text("#EXTM3U\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no media segment"):
            validate_package_files(package, manifest)

        (package / "nested").mkdir()
        (package / "nested" / "index.m3u8").write_text(
            "#EXTM3U\n#EXTINF:4.0,\n../../outside.m4s\n",
            encoding="utf-8",
        )
        manifest.write_text(
            "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nnested/index.m3u8\n",
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            validate_package_files(package, manifest)

    def test_dash_rejects_missing_timeline_segment(self):
        package = self.root / "dash-missing"
        package.mkdir()
        (package / "init.m4s").write_bytes(b"init")
        (package / "segment-00001.m4s").write_bytes(b"one")
        (package / "segment-00003.m4s").write_bytes(b"three")
        manifest = package / "manifest.mpd"
        manifest.write_text(
            '<MPD><Period><AdaptationSet><SegmentTemplate startNumber="1" '
            'initialization="init.m4s" media="segment-$Number%05d$.m4s">'
            '<SegmentTimeline><S d="4000" r="2"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v" bandwidth="1000"/>'
            '</AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "missing or empty"):
            validate_package_files(package, manifest)

    def test_dash_wildcard_template_cannot_escape_package_root(self):
        package = self.root / "dash-escape"
        package.mkdir()
        (package / "init.m4s").write_bytes(b"init")
        (self.root / "external-00001.m4s").write_bytes(b"outside")
        manifest = package / "manifest.mpd"
        manifest.write_text(
            '<MPD><Period><AdaptationSet><SegmentTemplate '
            'initialization="init.m4s" media="../external-$Number%05d$.m4s">'
            '<SegmentTimeline><S d="4000" r="0"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v"/>'
            '</AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "escapes its root"):
            validate_package_files(package, manifest)

    def test_dash_representation_overrides_inherit_parent_template(self):
        package = self.root / "dash-representation-inheritance"
        package.mkdir()
        (package / "init.m4s").write_bytes(b"init")
        (package / "segment-00005.m4s").write_bytes(b"segment")
        manifest = package / "manifest.mpd"
        manifest.write_text(
            '<MPD><Period><AdaptationSet>'
            '<SegmentTemplate startNumber="1" initialization="init.m4s" '
            'media="segment-$Number%05d$.m4s">'
            '<SegmentTimeline><S d="4000" r="0"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v">'
            '<SegmentTemplate startNumber="5"/>'
            '</Representation></AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        self.assertTrue(validate_package_files(package, manifest))

    def test_dash_references_are_relative_to_the_mpd_and_baseurl_requires_directory(self):
        package = self.root / "dash-mpd-directory"
        subdir = package / "sub"
        subdir.mkdir(parents=True)
        (subdir / "init.m4s").write_bytes(b"init")
        (subdir / "segment-00001.m4s").write_bytes(b"segment")
        manifest = subdir / "manifest.mpd"
        manifest.write_text(
            '<MPD><Period><AdaptationSet><SegmentTemplate '
            'initialization="init.m4s" media="segment-$Number%05d$.m4s">'
            '<SegmentTimeline><S d="4000" r="0"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v"/>'
            '</AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        self.assertTrue(validate_package_files(package, manifest))

        manifest.write_text(
            '<MPD><BaseURL>media</BaseURL><Period><AdaptationSet>'
            '<SegmentTemplate initialization="init.m4s" media="segment-$Number$.m4s">'
            '<SegmentTimeline><S d="4000" r="0"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v"/>'
            '</AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "BaseURL form"):
            validate_package_files(package, manifest)

    def test_dash_number_format_width_is_bounded_before_padding(self):
        package = self.root / "dash-wide-number"
        package.mkdir()
        (package / "init.m4s").write_bytes(b"init")
        manifest = package / "manifest.mpd"
        manifest.write_text(
            '<MPD><Period><AdaptationSet><SegmentTemplate '
            'initialization="init.m4s" media="segment-$Number%099999999d$.m4s">'
            '<SegmentTimeline><S d="4000" r="0"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v"/>'
            '</AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "width exceeds"):
            validate_package_files(package, manifest)

    def test_dash_rejects_manifest_without_media_references(self):
        package = self.root / "dash-empty"
        package.mkdir()
        manifest = package / "manifest.mpd"
        manifest.write_text("<MPD><Period/></MPD>", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no media segment"):
            validate_package_files(package, manifest)

    def test_hls_empty_rendition_playlist_cannot_be_masked_by_another(self):
        package = self.root / "hls-empty-rendition"
        (package / "video").mkdir(parents=True)
        (package / "audio").mkdir(parents=True)
        (package / "audio" / "segment.aac").write_bytes(b"audio")
        (package / "audio" / "index.m3u8").write_text(
            "#EXTM3U\n#EXTINF:4.0,\nsegment.aac\n#EXT-X-ENDLIST\n",
            encoding="utf-8",
        )
        (package / "video" / "index.m3u8").write_text(
            "#EXTM3U\n#EXT-X-ENDLIST\n",
            encoding="utf-8",
        )
        manifest = package / "master.m3u8"
        manifest.write_text(
            '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",URI="audio/index.m3u8"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=1000\nvideo/index.m3u8\n',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "HLS playlist contains no media"):
            validate_package_files(package, manifest)

    def test_dash_timeline_expansion_is_bounded_before_allocating_points(self):
        package = self.root / "dash-huge-timeline"
        package.mkdir()
        (package / "init.m4s").write_bytes(b"init")
        manifest = package / "manifest.mpd"
        manifest.write_text(
            '<MPD><Period><AdaptationSet><SegmentTemplate '
            'initialization="init.m4s" media="segment-$Number$.m4s">'
            '<SegmentTimeline><S d="1" r="1000000000"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v"/>'
            '</AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "expansion limit"):
            validate_package_files(package, manifest)

    def test_dash_baseurl_ancestry_resolves_inside_package_and_rejects_escape(self):
        package = self.root / "dash-baseurl"
        media_dir = package / "media" / "video"
        media_dir.mkdir(parents=True)
        (media_dir / "init.m4s").write_bytes(b"init")
        (media_dir / "segment-00001.m4s").write_bytes(b"segment")
        manifest = package / "manifest.mpd"
        manifest.write_text(
            '<MPD><BaseURL>media/</BaseURL><Period><AdaptationSet>'
            '<SegmentTemplate initialization="init.m4s" media="segment-$Number%05d$.m4s">'
            '<SegmentTimeline><S d="4000" r="0"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v"><BaseURL>video/</BaseURL></Representation>'
            '</AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        self.assertTrue(validate_package_files(package, manifest))

        manifest.write_text(
            '<MPD><BaseURL>../outside/</BaseURL><Period><AdaptationSet>'
            '<SegmentTemplate initialization="init.m4s" media="segment-$Number$.m4s">'
            '<SegmentTimeline><S d="4000" r="0"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v"/>'
            '</AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "BaseURL escapes"):
            validate_package_files(package, manifest)

        manifest.write_text(
            '<MPD><BaseURL>https://cdn.invalid/</BaseURL><Period><AdaptationSet>'
            '<SegmentTemplate initialization="init.m4s" media="segment-$Number$.m4s">'
            '<SegmentTimeline><S d="4000" r="0"/></SegmentTimeline>'
            '</SegmentTemplate><Representation id="v"/>'
            '</AdaptationSet></Period></MPD>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "unsupported DASH BaseURL"):
            validate_package_files(package, manifest)

    def test_manifest_path_cannot_escape_staging_directory(self):
        with self.assertRaises(ValueError):
            self.cache.get_or_create(
                self.identity,
                lambda directory: "../outside.m3u8",
            )

    def test_cache_always_validates_and_reclaims_abandoned_staging(self):
        key = self.identity.cache_key()
        abandoned = self.root / "cache" / (key + ".tmp-abandoned")
        abandoned.mkdir()
        (abandoned / "partial.m4s").write_bytes(b"partial")
        result = self.cache.get_or_create(self.identity, self.build)
        self.assertTrue(result.manifest.is_file())
        self.assertFalse(abandoned.exists())

        invalid_identity = PackageIdentity(
            asset_id="asset-invalid", asset_version="v1",
            profile_version="h264-v1", source_sha256="b" * 64,
            protocol="hls",
        )
        def invalid_build(directory):
            (directory / "master.m3u8").write_text(
                "#EXTM3U\n", encoding="utf-8"
            )
            return "master.m3u8"
        with self.assertRaisesRegex(ValueError, "no media segment"):
            self.cache.get_or_create(invalid_identity, invalid_build)
        self.assertFalse(
            (self.root / "cache" / invalid_identity.cache_key()).exists()
        )

    def test_cache_rejects_noncanonical_manifest_names_and_symlinks(self):
        def nested_manifest(directory):
            nested = directory / "nested"
            nested.mkdir()
            (nested / "master.m3u8").write_text(
                "#EXTM3U\n#EXTINF:4.0,\nsegment.m4s\n#EXT-X-ENDLIST\n",
                encoding="utf-8",
            )
            (nested / "segment.m4s").write_bytes(b"segment")
            return "nested/master.m3u8"
        with self.assertRaisesRegex(ValueError, "canonical root name"):
            self.cache.get_or_create(self.identity, nested_manifest)

        external = self.root / "external.m3u8"
        external.write_text(
            "#EXTM3U\n#EXTINF:4.0,\nsegment.m4s\n#EXT-X-ENDLIST\n",
            encoding="utf-8",
        )
        def symlink_manifest(directory):
            (directory / "segment.m4s").write_bytes(b"segment")
            (directory / "master.m3u8").symlink_to(external)
            return "master.m3u8"
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.cache.get_or_create(self.identity, symlink_manifest)

    def test_copy_command_never_reencodes(self):
        command = ffmpeg_copy_command(
            "ffmpeg", self.root / "encoded.mp4", self.root / "out", "hls"
        )
        self.assertIn("-c", command)
        self.assertIn("copy", command)
        self.assertNotIn("libx264", command)
        self.assertNotIn("-preset", command)

        codec_index = command.index("-c")
        self.assertEqual(command[codec_index:codec_index + 2], ["-c", "copy"])
        self.assertFalse(any(
            token.startswith("-c:") or token.startswith("-codec:")
            for token in command
        ))

    def test_drm_is_rejected_for_conventional_fallback(self):
        with self.assertRaises(ValueError):
            ffmpeg_copy_command(
                "ffmpeg", "encoded.mp4", "out", "dash", drm_profile="cbcs"
            )
        self.assertEqual(
            package_or_fallback(
                lambda: (_ for _ in ()).throw(RuntimeError("no DRM adapter")),
                lambda: "pre-packaged",
            ),
            "pre-packaged",
        )

    def test_audio_video_and_subtitle_start_times_must_align(self):
        streams = [
            {"codec_type": "video", "start_time": "0.000"},
            {"codec_type": "audio", "start_time": "0.040"},
            {"codec_type": "subtitle", "start_time": "0.080"},
        ]
        self.assertTrue(validate_track_timing(streams, 0.1))
        streams[-1]["start_time"] = "0.500"
        with self.assertRaises(ValueError):
            validate_track_timing(streams, 0.1)

    def test_missing_track_timing_is_not_treated_as_zero(self):
        with self.assertRaises(ValueError):
            validate_track_timing([
                {"codec_type": "video", "start_time": "0"},
                {"codec_type": "audio"},
            ])


    def test_non_finite_track_start_times_are_rejected(self):
        for value in ("nan", "inf", "-inf"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "non-finite"):
                    validate_track_timing([
                        {"codec_type": "video", "start_time": value},
                        {"codec_type": "audio", "start_time": "0"},
                    ])


    def test_ffmpeg_runner_bounds_stderr_and_reports_per_process_cpu(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fake = root / "fake-ffmpeg"
            capture = root / "correlation.txt"
            fake.write_text(
                "#!/usr/bin/env python3\\n"
                "import os, pathlib, sys\\n"
                "pathlib.Path(os.environ['CORRELATION_CAPTURE_PATH']).write_text('\\\\n'.join("
                "os.environ.get(key, '') for key in "
                "('VIDEO_SERVICE_JOB_ID', 'VIDEO_SERVICE_ATTEMPT_ID', 'TRACEPARENT')))\\n"
                "sys.stderr.write('x' * 20000)\\n",
                encoding="utf-8",
            )
            fake.chmod(0o755)
            context = {
                "VIDEO_SERVICE_JOB_ID": "11111111-1111-4111-8111-111111111111",
                "VIDEO_SERVICE_ATTEMPT_ID": "22222222-2222-4222-8222-222222222222",
                "TRACEPARENT": (
                    "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
                ),
            }
            with patch.dict(
                os.environ, {"CORRELATION_CAPTURE_PATH": str(capture)}
            ), patch(
                "video_streaming.ffmpeg.jit_packaging.process_context_environment",
                return_value=context,
            ):
                metrics = run_ffmpeg_copy_package(
                    str(fake), root / "input.mp4", root / "output", "hls"
                )
            self.assertGreaterEqual(metrics["process_cpu_seconds"], 0.0)
            self.assertEqual(
                capture.read_text(encoding="utf-8").splitlines(),
                [
                    context["VIDEO_SERVICE_JOB_ID"],
                    context["VIDEO_SERVICE_ATTEMPT_ID"],
                    context["TRACEPARENT"],
                ],
            )

            failing = root / "failing-ffmpeg"
            failing.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "sys.stderr.write('y' * 20000)\n"
                "raise SystemExit(7)\n",
                encoding="utf-8",
            )
            failing.chmod(0o755)
            with self.assertRaisesRegex(RuntimeError, "exit 7") as raised:
                run_ffmpeg_copy_package(
                    str(failing), root / "input.mp4", root / "output-fail", "hls"
                )
            self.assertLess(len(str(raised.exception)), 2200)


class JitFfmpegIntegrationTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = shutil.which("ffmpeg")
        cls.ffprobe = shutil.which("ffprobe")
        fixture = Path("/tmp/synthetic-vod-v1/portrait-audio-30fps.mp4")
        if not cls.ffmpeg or not cls.ffprobe or not fixture.is_file():
            raise unittest.SkipTest(
                "requires generated synthetic-vod-v1 fixture and FFmpeg/FFprobe"
            )
        cls.encoded_temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.encoded_temp.cleanup)
        cls.source = Path(cls.encoded_temp.name) / "h264-aac.mp4"
        subprocess.run(
            [cls.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(fixture), "-c:v", "libx264", "-preset", "ultrafast",
             "-c:a", "copy", "-movflags", "+faststart", str(cls.source)],
            check=True, capture_output=True, text=True, timeout=60,
        )

    def test_hls_and_dash_package_existing_encoded_audio_video_without_encoding(self):
        for protocol, manifest_name in (
            ("hls", "master.m3u8"),
            ("dash", "manifest.mpd"),
        ):
            with self.subTest(protocol=protocol):
                with tempfile.TemporaryDirectory() as temporary:
                    output = Path(temporary)
                    metrics = run_ffmpeg_copy_package(
                        self.ffmpeg, self.source, output, protocol,
                        segment_seconds=2,
                    )
                    manifest = output / manifest_name
                    with tempfile.TemporaryDirectory() as repeated:
                        repeated_output = Path(repeated)
                        run_ffmpeg_copy_package(
                            self.ffmpeg, self.source, repeated_output, protocol,
                            segment_seconds=2,
                        )
                        self.assertEqual(
                            manifest.read_bytes(),
                            (repeated_output / manifest_name).read_bytes(),
                        )
                    self.assertTrue(manifest.is_file())
                    source_streams, source_duration = probe_media(
                        self.ffprobe, self.source
                    )
                    validate_packaged_media(
                        self.ffprobe, manifest, source_streams, source_duration
                    )
                    self.assertGreater(manifest.stat().st_size, 0)
                    self.assertGreater(len(list(output.glob("*.m4s"))), 0)
                    self.assertIn("-c", metrics["command"])
                    self.assertIn("copy", metrics["command"])
                    probed = subprocess.run(
                        [self.ffprobe, "-v", "error", "-show_entries",
                         "stream=codec_type,start_time,duration", "-of", "json",
                         str(manifest)],
                        check=True, capture_output=True, text=True, timeout=30,
                    )
                    streams = json.loads(probed.stdout).get("streams", [])
                    kinds = {item.get("codec_type") for item in streams}
                    self.assertIn("video", kinds)
                    self.assertIn("audio", kinds)
                    self.assertTrue(validate_track_timing(streams, 0.25))
                    self.assertTrue(validate_package_files(output, manifest))


class BenchmarkEvidenceDocumentationTests(unittest.TestCase):
    def test_synthetic_ci_report_keeps_production_claim_boundary_explicit(self):
        repository_root = Path(__file__).resolve().parents[2]
        research_doc = repository_root / (
            "docs/research/2026-11-28-jit-cmaf-packaging-evaluation.md"
        )
        content = research_doc.read_text(encoding="utf-8")
        for required_statement in (
                "not HTTP/CDN TTFB",
                "not the five-run representative-corpus gate",
                "does not establish multi-rendition behavior",
                "The conventional pre-packaged path remains the production path",
        ):
            with self.subTest(statement=required_statement):
                self.assertIn(required_statement, content)


if __name__ == "__main__":
    unittest.main()
