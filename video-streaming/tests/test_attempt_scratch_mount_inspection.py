"""Read-only tests for Attempt scratch filesystem capability inspection."""

import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

from inspect_attempt_scratch_mount import (
    _mount_id_for_path,
    inspect_scratch_path,
    main,
    parse_mountinfo,
)


class AttemptScratchMountInspectionTests(unittest.TestCase):
    def _inspect(self, path, mount_id, **kwargs):
        with mock.patch(
            "inspect_attempt_scratch_mount._mount_id_for_path",
            return_value=mount_id,
        ):
            return inspect_scratch_path(path, **kwargs)

    def _fixtures(self, root, mount_row):
        mountinfo = os.path.join(root, "mountinfo")
        status = os.path.join(root, "status")
        with open(mountinfo, "w", encoding="utf-8") as stream:
            stream.write(mount_row)
        with open(status, "w", encoding="utf-8") as stream:
            stream.write(
                "Uid: 1000 1000 1000 1000\n"
                "Gid: 1000 1000 1000 1000\n"
                "CapEff: 0000000000200000\n"
                "CapPrm: 0000000000200000\n"
                "CapBnd: 0000000000200000\n"
            )
        return mountinfo, status

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux fdinfo is required")
    def test_reads_visible_mount_id_from_open_path_descriptor(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsInstance(_mount_id_for_path(root), int)

    def test_parse_mountinfo_unescapes_mountpoint_and_source(self):
        mounts = parse_mountinfo(
            "36 25 8:1 / /mnt/scratch\\040volume rw,relatime "
            "shared:1 - xfs /dev/mapper/scratch\\040disk rw,prjquota\n"
        )
        self.assertEqual(mounts[0]["mount_point"], "/mnt/scratch volume")
        self.assertEqual(mounts[0]["mount_source"], "/dev/mapper/scratch disk")
        self.assertIn("prjquota", mounts[0]["super_options"])

    def test_selects_visible_mount_id_instead_of_longest_path_prefix(self):
        with tempfile.TemporaryDirectory() as root:
            volume = os.path.join(root, "volume")
            scratch = os.path.join(volume, "attempts")
            os.makedirs(scratch)
            mountinfo, status = self._fixtures(
                root,
                "1 0 8:1 / / rw,relatime - ext4 /dev/root rw\n"
                "2 1 8:2 / {} rw,relatime - xfs /dev/visible rw,prjquota\n".format(
                    volume
                )
                # This older child mount is hidden by the overmount at volume.
                + "3 1 8:3 / {} rw,relatime - ext4 /dev/hidden rw\n".format(
                    scratch
                ),
            )
            report = self._inspect(
                scratch, 2, mountinfo_path=mountinfo, status_path=status
            )
            self.assertEqual(report["status"], "INSPECTED")
            self.assertEqual(report["mount"]["mount_id"], 2)
            self.assertEqual(report["mount"]["filesystem_type"], "xfs")
            self.assertEqual(
                report["quota"]["backend_candidate"],
                "XFS_PROJECT_QUOTA_MOUNT_OPTION_OBSERVED",
            )
            self.assertEqual(report["quota"]["hard_quota_enforcement"], "NOT_PROVEN")
            self.assertIsNone(report["quota"]["configured_hard_limit_bytes"])
            self.assertIsNone(report["quota"]["current_allocated_bytes"])
            self.assertIsNone(report["quota"]["high_water_allocated_bytes"])
            self.assertTrue(report["process_capabilities"]["cap_sys_admin_effective"])

    def test_ext4_without_project_quota_option_is_not_a_candidate(self):
        with tempfile.TemporaryDirectory() as root:
            mountinfo, status = self._fixtures(
                root,
                "1 0 8:1 / {} rw,relatime - ext4 /dev/root rw\n".format(root)
            )
            report = self._inspect(
                root, 1, mountinfo_path=mountinfo, status_path=status
            )
            self.assertEqual(report["status"], "INSPECTED")
            self.assertEqual(
                report["quota"]["backend_candidate"],
                "NO_PROJECT_QUOTA_MOUNT_OPTION_OBSERVED",
            )
            self.assertEqual(report["quota"]["hard_quota_enforcement"], "NOT_PROVEN")

    def test_invalid_path_fails_closed(self):
        with tempfile.TemporaryDirectory() as root:
            missing = os.path.join(root, "does-not-exist")
            report = inspect_scratch_path(missing)
            self.assertEqual(report["status"], "INVALID_PATH")
            self.assertEqual(report["quota"]["hard_quota_enforcement"], "NOT_PROVEN")

    def test_statvfs_failure_marks_report_partial(self):
        with tempfile.TemporaryDirectory() as root:
            mountinfo, status = self._fixtures(
                root,
                "1 0 8:1 / {} rw,relatime - ext4 /dev/root rw\n".format(root),
            )
            with mock.patch(
                "inspect_attempt_scratch_mount.os.statvfs",
                side_effect=OSError("statvfs denied"),
            ):
                report = self._inspect(
                    root, 1, mountinfo_path=mountinfo, status_path=status
                )
            self.assertEqual(report["status"], "PARTIAL")
            self.assertTrue(any("statvfs unavailable" in item for item in report["warnings"]))

    def test_process_capability_read_failure_marks_report_partial(self):
        with tempfile.TemporaryDirectory() as root:
            mountinfo, _ = self._fixtures(
                root,
                "1 0 8:1 / {} rw,relatime - ext4 /dev/root rw\n".format(root),
            )
            report = self._inspect(
                root,
                1,
                mountinfo_path=mountinfo,
                status_path=os.path.join(root, "missing-status"),
            )
            self.assertEqual(report["status"], "PARTIAL")
            self.assertTrue(any("process capabilities unavailable" in item for item in report["warnings"]))

    def test_malformed_effective_capability_marks_report_partial(self):
        with tempfile.TemporaryDirectory() as root:
            mountinfo, status = self._fixtures(
                root,
                "1 0 8:1 / {} rw,relatime - ext4 /dev/root rw\n".format(root),
            )
            with open(status, "w", encoding="utf-8") as stream:
                stream.write("CapEff: not-hex\n")
            report = self._inspect(
                root, 1, mountinfo_path=mountinfo, status_path=status
            )
            self.assertEqual(report["status"], "PARTIAL")
            self.assertIsNone(
                report["process_capabilities"]["cap_sys_admin_effective"]
            )
            self.assertTrue(
                any("effective process capabilities" in item for item in report["warnings"])
            )

    def test_visible_mount_id_unavailable_fails_closed(self):
        with tempfile.TemporaryDirectory() as root:
            mountinfo, status = self._fixtures(
                root,
                "1 0 8:1 / {} rw,relatime - xfs /dev/root rw,prjquota\n".format(root),
            )
            with mock.patch(
                "inspect_attempt_scratch_mount._mount_id_for_path",
                side_effect=OSError("fdinfo unavailable"),
            ):
                report = inspect_scratch_path(
                    root, mountinfo_path=mountinfo, status_path=status
                )
            self.assertEqual(report["status"], "PARTIAL")
            self.assertNotIn("mount", report)
            self.assertEqual(report["quota"]["backend_candidate"], "UNKNOWN")

    def test_permission_check_uses_effective_ids(self):
        with tempfile.TemporaryDirectory() as root:
            mountinfo, status = self._fixtures(
                root,
                "1 0 8:1 / {} rw,relatime - ext4 /dev/root rw\n".format(root),
            )
            with mock.patch(
                "inspect_attempt_scratch_mount.os.access", return_value=True
            ) as access:
                report = self._inspect(
                    root, 1, mountinfo_path=mountinfo, status_path=status
                )
            access.assert_called_once_with(
                os.path.realpath(root), os.W_OK | os.X_OK, effective_ids=True
            )
            self.assertEqual(
                report["directory"]["permission_check_identity"], "effective"
            )
            self.assertTrue(report["directory"]["writable_and_searchable"])

    def test_unsupported_effective_id_check_marks_report_partial(self):
        with tempfile.TemporaryDirectory() as root:
            mountinfo, status = self._fixtures(
                root,
                "1 0 8:1 / {} rw,relatime - ext4 /dev/root rw\n".format(root),
            )
            with mock.patch(
                "inspect_attempt_scratch_mount.os.access",
                side_effect=NotImplementedError("effective IDs unsupported"),
            ):
                report = self._inspect(
                    root, 1, mountinfo_path=mountinfo, status_path=status
                )
            self.assertEqual(report["status"], "PARTIAL")
            self.assertIsNone(report["directory"]["writable_and_searchable"])
            self.assertEqual(
                report["directory"]["permission_check_identity"], "unavailable"
            )

    def test_cli_requires_path_when_no_configured_root_exists(self):
        with mock.patch.dict(os.environ, {"WORKFLOW_ATTEMPT_SCRATCH_ROOT": ""}):
            with self.assertRaises(SystemExit) as raised:
                main([])
        self.assertEqual(raised.exception.code, 2)

    def test_malformed_mountinfo_is_partial_not_a_quota_success(self):
        with tempfile.TemporaryDirectory() as root:
            scratch = os.path.join(root, "scratch")
            os.mkdir(scratch)
            mountinfo, status = self._fixtures(root, "malformed mount row\n")
            report = self._inspect(
                scratch, 1, mountinfo_path=mountinfo, status_path=status
            )
            self.assertEqual(report["status"], "PARTIAL")
            self.assertEqual(report["quota"]["hard_quota_enforcement"], "NOT_PROVEN")
            self.assertTrue(report["warnings"])


if __name__ == "__main__":
    unittest.main()
