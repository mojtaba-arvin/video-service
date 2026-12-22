"""Tests for no-follow filesystem-allocated scratch accounting."""
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from video_streaming.scratch_accounting import (
    ScratchAccountingError,
    ScratchUsageSampler,
    allocated_bytes,
)


class ScratchAccountingTests(unittest.TestCase):
    def test_counts_allocated_blocks_without_double_counting_hardlinks(self):
        with tempfile.TemporaryDirectory() as root:
            nested = os.path.join(root, "nested")
            os.mkdir(nested)
            source = os.path.join(nested, "payload.bin")
            with open(source, "wb") as stream:
                stream.write(b"x" * (1024 * 1024))
            alias = os.path.join(root, "payload-alias.bin")
            os.link(source, alias)

            expected = (
                os.stat(root).st_blocks
                + os.stat(nested).st_blocks
                + os.stat(source).st_blocks
            ) * 512
            self.assertEqual(allocated_bytes(root), expected)

    def test_counts_symlink_entry_without_following_external_target(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            target = os.path.join(outside, "large.bin")
            with open(target, "wb") as stream:
                stream.write(b"y" * (1024 * 1024))
            link = os.path.join(root, "external-link")
            os.symlink(target, link)

            expected = (
                os.stat(root).st_blocks + os.lstat(link).st_blocks
            ) * 512
            self.assertEqual(allocated_bytes(root), expected)

    def test_rejects_regular_file_replaced_by_symlink_before_open(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            payload = os.path.join(root, "payload.bin")
            target = os.path.join(outside, "outside.bin")
            with open(payload, "wb") as stream:
                stream.write(b"inside")
            with open(target, "wb") as stream:
                stream.write(b"outside" * 4096)

            original_open = os.open
            original_unlink = os.unlink
            original_symlink = os.symlink
            replaced = False

            def replace_before_open(path, flags, *args, **kwargs):
                nonlocal replaced
                if path == "payload.bin" and kwargs.get("dir_fd") is not None and not replaced:
                    directory_fd = kwargs["dir_fd"]
                    original_unlink(path, dir_fd=directory_fd)
                    original_symlink(target, path, dir_fd=directory_fd)
                    replaced = True
                return original_open(path, flags, *args, **kwargs)

            with patch("video_streaming.scratch_accounting.os.open", side_effect=replace_before_open):
                with self.assertRaises(ScratchAccountingError):
                    allocated_bytes(root)
            self.assertTrue(replaced)

    def test_rejects_nonexistent_root(self):
        with tempfile.TemporaryDirectory() as parent:
            with self.assertRaises(ValueError):
                allocated_bytes(os.path.join(parent, "missing"))

    def test_rejects_symlink_root(self):
        with tempfile.TemporaryDirectory() as parent:
            real = os.path.join(parent, "real")
            os.mkdir(real)
            link = os.path.join(parent, "link")
            os.symlink(real, link)
            with self.assertRaises(ValueError):
                allocated_bytes(link)


    def test_rejects_replaced_root_identity(self):
        with tempfile.TemporaryDirectory() as root:
            info = os.stat(root, follow_symlinks=False)
            with self.assertRaisesRegex(ScratchAccountingError, "root identity changed"):
                allocated_bytes(
                    root,
                    expected_device=info.st_dev,
                    expected_inode=info.st_ino + 1,
                )
            with self.assertRaisesRegex(ValueError, "must include device and inode"):
                allocated_bytes(root, expected_device=info.st_dev)

    def test_rejects_entry_and_depth_budget_exhaustion(self):
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(os.path.join(root, "nested"))
            with open(os.path.join(root, "first.bin"), "wb") as stream:
                stream.write(b"one")
            with open(os.path.join(root, "nested", "second.bin"), "wb") as stream:
                stream.write(b"two")
            with self.assertRaisesRegex(ScratchAccountingError, "entry count"):
                allocated_bytes(root, max_entries=1)
            with self.assertRaisesRegex(ScratchAccountingError, "directory depth"):
                allocated_bytes(root, max_depth=0)

    def test_sampler_persists_initial_periodic_and_final_observations(self):
        with tempfile.TemporaryDirectory() as root:
            observations = []
            second_sample = threading.Event()

            def record(current, sampled_at, interval_ms, error_code):
                observations.append((current, sampled_at, interval_ms, error_code))
                if len(observations) >= 2:
                    second_sample.set()
                return True

            sampler = ScratchUsageSampler(root, record, interval_seconds=0.5)
            with patch(
                "video_streaming.scratch_accounting.allocated_bytes",
                side_effect=[10, 20, 5],
            ):
                sampler.start()
                self.assertTrue(second_sample.wait(timeout=3))
                last = sampler.stop()

            self.assertEqual([item[0] for item in observations], [10, 20, 5])
            self.assertTrue(all(item[1].tzinfo is not None for item in observations))
            self.assertTrue(all(item[2] == 500 for item in observations))
            self.assertTrue(all(item[3] is None for item in observations))
            self.assertEqual(last["current_allocated_bytes"], 5)
            self.assertEqual(last["accounting_status"], "AVAILABLE")

    def test_sampler_records_unavailable_measurements_without_zero_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            observations = []
            sampler = ScratchUsageSampler(
                root,
                lambda current, sampled_at, interval_ms, error_code: (
                    observations.append((current, error_code)) or True
                ),
            )
            with patch(
                "video_streaming.scratch_accounting.allocated_bytes",
                side_effect=ScratchAccountingError("incomplete walk"),
            ):
                self.assertTrue(sampler.sample_once())
            self.assertEqual(
                observations,
                [(None, "ScratchAccountingError")],
            )

    def test_sampler_stops_when_lease_fenced_recorder_rejects_sample(self):
        with tempfile.TemporaryDirectory() as root:
            calls = []
            sampler = ScratchUsageSampler(
                root,
                lambda *args: calls.append(args) or False,
            )
            with patch(
                "video_streaming.scratch_accounting.allocated_bytes",
                return_value=123,
            ):
                sampler.start()
                sampler.stop()
            self.assertEqual(len(calls), 1)
            self.assertIsNone(sampler.last_observation)

    def test_sampler_shutdown_is_bounded_when_filesystem_walk_blocks(self):
        with tempfile.TemporaryDirectory() as root:
            observations = []
            calls = [0]
            walk_entered = threading.Event()
            release_walk = threading.Event()

            def allocated_walk(*_args, **_kwargs):
                calls[0] += 1
                if calls[0] == 1:
                    return 10
                walk_entered.set()
                release_walk.wait(timeout=2)
                return 20

            sampler = ScratchUsageSampler(
                root,
                lambda current, sampled_at, interval_ms, error_code: (
                    observations.append(current) or True
                ),
                interval_seconds=0.1,
                stop_timeout_seconds=0.1,
            )
            with patch(
                "video_streaming.scratch_accounting.allocated_bytes",
                side_effect=allocated_walk,
            ):
                sampler.start()
                self.assertTrue(walk_entered.wait(timeout=2))
                sampler.stop()
                self.assertTrue(sampler._closed)
                release_walk.set()
                sampler._thread.join(timeout=1)

            self.assertFalse(sampler._thread.is_alive())
            self.assertEqual(observations, [10])
            self.assertEqual(
                sampler.last_observation["current_allocated_bytes"], 10
            )

    def test_sampler_start_failure_is_recorded_without_blocking_cleanup(self):
        with tempfile.TemporaryDirectory() as root:
            observations = []
            sampler = ScratchUsageSampler(
                root,
                lambda current, sampled_at, interval_ms, error_code: (
                    observations.append((current, error_code)) or True
                ),
            )
            with patch(
                "video_streaming.scratch_accounting.allocated_bytes",
                return_value=123,
            ):
                with patch(
                    "video_streaming.scratch_accounting.threading.Thread.start",
                    side_effect=RuntimeError("thread unavailable"),
                ):
                    sampler.start()
                    sampler.stop()
            self.assertEqual(
                observations,
                [(123, None), (None, "sampler_start_failed")],
            )
            self.assertEqual(sampler.last_observation["accounting_status"], "UNAVAILABLE")

    def test_sampler_rejects_unbounded_intervals(self):
        with tempfile.TemporaryDirectory() as root:
            for interval in (0, 0.01, 301, float("nan")):
                with self.subTest(interval=interval):
                    with self.assertRaises(ValueError):
                        ScratchUsageSampler(root, lambda *_args: True, interval)

if __name__ == "__main__":
    unittest.main()
