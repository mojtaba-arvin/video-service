"""Filesystem-boundary tests for descriptor-relative scratch operations."""
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from video_streaming.scratch_paths import (
    ScratchPathIdentityError,
    create_private_scratch_directory,
    ensure_safe_scratch_root,
    open_safe_scratch_root,
    open_private_scratch_file,
    hash_private_scratch_file,
    remove_private_scratch_directory,
    read_process_identity,
)


class ScratchPathSafetyTests(unittest.TestCase):
    def _create(self, root, child_name="scratch-child"):
        root_path, root_fd, root_info = open_safe_scratch_root(root)
        os.close(root_fd)
        path, child_info = create_private_scratch_directory(
            root_path,
            child_name,
            root_info.st_dev,
            root_info.st_ino,
        )
        return root_path, root_info, path, child_info

    def _remove(self, root_path, root_info, child_name, child_info):
        remove_private_scratch_directory(
            root_path,
            child_name,
            root_info.st_dev,
            root_info.st_ino,
            child_info.st_dev,
            child_info.st_ino,
        )

    def test_current_process_identity_includes_start_ticks_and_pid_namespace(self):
        identity = read_process_identity(os.getpid())
        self.assertIsNotNone(identity)
        self.assertEqual(identity["pid"], os.getpid())
        self.assertGreater(identity["start_ticks"], 0)
        self.assertGreater(identity["pid_namespace_inode"], 0)
        self.assertEqual(
            identity["pid_namespace_inode"],
            identity["current_pid_namespace_inode"],
        )

    def test_missing_process_identity_returns_none(self):
        with patch(
            "video_streaming.scratch_paths._read_process_stat",
            return_value=None,
        ):
            self.assertIsNone(read_process_identity(2147483000))

    def test_invalid_process_id_is_rejected(self):
        with self.assertRaises(ScratchPathIdentityError):
            read_process_identity(0)

    def test_descriptor_relative_cleanup_handles_nested_unicode_names(self):
        with tempfile.TemporaryDirectory() as root:
            root_path, root_info, path, child_info = self._create(root)
            nested = Path(path, "frames 01")
            nested.mkdir()
            Path(nested, "source media ü.mp4").write_bytes(b"video")
            self._remove(root_path, root_info, "scratch-child", child_info)
            self.assertFalse(os.path.exists(path))

    def test_child_inode_replacement_is_quarantined(self):
        with tempfile.TemporaryDirectory() as root:
            root_path, root_info, path, child_info = self._create(root)
            original = path + ".original"
            os.rename(path, original)
            os.mkdir(path, 0o700)
            with self.assertRaises(ScratchPathIdentityError):
                self._remove(root_path, root_info, "scratch-child", child_info)
            self.assertTrue(os.path.isdir(path))
            self.assertTrue(os.path.isdir(original))

    def test_nested_symlink_is_not_followed_or_unlinked(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            marker = Path(outside, "keep.txt")
            marker.write_text("outside", encoding="utf-8")
            root_path, root_info, path, child_info = self._create(root)
            os.symlink(outside, os.path.join(path, "outside-link"))
            with self.assertRaises(ScratchPathIdentityError):
                self._remove(root_path, root_info, "scratch-child", child_info)
            self.assertTrue(marker.is_file())
            self.assertTrue(os.path.islink(os.path.join(path, "outside-link")))
            shutil.rmtree(path)

    def test_hardlinked_file_is_quarantined(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            external = Path(outside, "keep.txt")
            external.write_text("outside", encoding="utf-8")
            root_path, root_info, path, child_info = self._create(root)
            os.link(external, Path(path, "linked.txt"))
            with self.assertRaises(ScratchPathIdentityError):
                self._remove(root_path, root_info, "scratch-child", child_info)
            self.assertTrue(external.is_file())
            self.assertEqual(external.read_text(encoding="utf-8"), "outside")
            shutil.rmtree(path)

    def test_root_symlink_component_is_rejected(self):
        with tempfile.TemporaryDirectory() as parent:
            actual = os.path.join(parent, "actual")
            os.mkdir(actual, 0o700)
            alias = os.path.join(parent, "alias")
            os.symlink(actual, alias)
            with self.assertRaisesRegex(ValueError, "symlink component"):
                ensure_safe_scratch_root(alias, create=False)

    def test_partial_child_creation_is_removed_when_child_open_fails(self):
        with tempfile.TemporaryDirectory() as root:
            real_open = os.open

            def fail_child_open(path, flags, *args, **kwargs):
                if kwargs.get("dir_fd") is not None:
                    raise OSError(24, "too many open files")
                return real_open(path, flags, *args, **kwargs)

            with patch("video_streaming.scratch_paths.os.open", side_effect=fail_child_open):
                with self.assertRaises(OSError):
                    create_private_scratch_directory(
                        root,
                        "partial-child",
                    )

            self.assertFalse(os.path.lexists(os.path.join(root, "partial-child")))

    def test_child_identity_is_required_for_deletion(self):
        with tempfile.TemporaryDirectory() as root:
            root_path, root_info, path, _ = self._create(root)
            with self.assertRaises(ScratchPathIdentityError):
                remove_private_scratch_directory(
                    root_path,
                    "scratch-child",
                    root_info.st_dev,
                    root_info.st_ino,
                    None,
                    None,
                )
            self.assertTrue(os.path.isdir(path))

    def test_root_device_and_inode_must_match(self):
        with tempfile.TemporaryDirectory() as root:
            root_path, root_info, path, child_info = self._create(root)
            with self.assertRaises(ScratchPathIdentityError):
                remove_private_scratch_directory(
                    root_path,
                    "scratch-child",
                    root_info.st_dev + 1,
                    root_info.st_ino,
                    child_info.st_dev,
                    child_info.st_ino,
                )
            self.assertTrue(os.path.isdir(path))


    def test_descriptor_safe_scratch_file_open_and_hash(self):
        with tempfile.TemporaryDirectory() as root:
            root_path, root_info, path, child_info = self._create(root)
            descriptor, _ = open_private_scratch_file(
                root_path,
                "scratch-child",
                "source media ü.mp4",
                root_info.st_dev,
                root_info.st_ino,
                child_info.st_dev,
                child_info.st_ino,
                flags=os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            )
            try:
                os.write(descriptor, b"verified video bytes")
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

            result = hash_private_scratch_file(
                root_path,
                "scratch-child",
                "source media ü.mp4",
                root_info.st_dev,
                root_info.st_ino,
                child_info.st_dev,
                child_info.st_ino,
            )
            self.assertEqual(
                result["sha256"],
                "2d0b1c82e6a9c2a12f8e71e5cb49b3f7c4c6b8f3a5dbdcf0e2e8a7e8d31b2c31",
            )
            self.assertEqual(result["size_bytes"], len(b"verified video bytes"))
            self.assertEqual(result["device"], child_info.st_dev)
            self.assertGreater(result["inode"], 0)
            self._remove(root_path, root_info, "scratch-child", child_info)

    def test_descriptor_safe_scratch_file_rejects_symlinks_hardlinks_and_paths(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            external = Path(outside, "outside.bin")
            external.write_bytes(b"keep")
            root_path, root_info, path, child_info = self._create(root)
            os.symlink(external, Path(path, "linked.bin"))
            with self.assertRaises(ScratchPathIdentityError):
                open_private_scratch_file(
                    root_path, "scratch-child", "linked.bin",
                    root_info.st_dev, root_info.st_ino,
                    child_info.st_dev, child_info.st_ino,
                )
            os.unlink(Path(path, "linked.bin"))
            os.link(external, Path(path, "hardlinked.bin"))
            with self.assertRaisesRegex(
                    ScratchPathIdentityError, "private, worker-owned regular file"):
                open_private_scratch_file(
                    root_path, "scratch-child", "hardlinked.bin",
                    root_info.st_dev, root_info.st_ino,
                    child_info.st_dev, child_info.st_ino,
                )
            with self.assertRaises(ScratchPathIdentityError):
                open_private_scratch_file(
                    root_path, "scratch-child", "../outside.bin",
                    root_info.st_dev, root_info.st_ino,
                    child_info.st_dev, child_info.st_ino,
                )
            self.assertEqual(external.read_bytes(), b"keep")
            shutil.rmtree(path)


if __name__ == "__main__":
    unittest.main()
