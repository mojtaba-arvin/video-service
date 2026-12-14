"""Tests for no-follow filesystem-allocated scratch accounting."""
import os
import tempfile
import unittest
from unittest.mock import patch

from video_streaming.scratch_accounting import (
    ScratchAccountingError,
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


if __name__ == "__main__":
    unittest.main()
