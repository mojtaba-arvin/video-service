#!/usr/bin/env python3
"""Inspect a worker scratch path without claiming or enabling disk quotas.

This is a read-only host diagnostic. It reports mount and process capability
observations; it never selects a backend, changes mount settings, or proves
that a project quota or per-Attempt bounded volume is enforceable.
"""

import argparse
import json
import os
import re
import stat
import sys


_OCTAL_ESCAPE = re.compile(r"\\([0-7]{3})")
_CAP_SYS_ADMIN = 21


def _unescape_mount_field(value):
    """Decode the octal escapes used by /proc/self/mountinfo."""
    return _OCTAL_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), value)


def parse_mountinfo(content):
    """Parse Linux mountinfo rows into their observable mount fields."""
    mounts = []
    for line_number, line in enumerate(content.splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split()
        try:
            separator = fields.index("-")
        except ValueError as exc:
            raise ValueError(
                "mountinfo line {} has no filesystem separator".format(line_number)
            ) from exc
        if separator < 6 or len(fields) < separator + 4:
            raise ValueError(
                "mountinfo line {} is incomplete".format(line_number)
            )
        mounts.append({
            "mount_id": int(fields[0]),
            "parent_id": int(fields[1]),
            "device": fields[2],
            "root": _unescape_mount_field(fields[3]),
            "mount_point": _unescape_mount_field(fields[4]),
            "mount_options": fields[5].split(","),
            "filesystem_type": fields[separator + 1],
            "mount_source": _unescape_mount_field(fields[separator + 2]),
            "super_options": fields[separator + 3].split(","),
        })
    return mounts


def _contains(parent, child):
    try:
        return os.path.commonpath((parent, child)) == parent
    except ValueError:
        return False


def _mount_id_for_path(path):
    """Read the kernel mount ID attached to an open descriptor for path."""
    path_flag = getattr(os, "O_PATH", os.O_RDONLY)
    flags = path_flag | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(path, flags)
    try:
        fdinfo_path = "/proc/self/fdinfo/{}".format(descriptor)
        with open(fdinfo_path, "r", encoding="ascii") as stream:
            for line in stream:
                key, separator, value = line.partition(":")
                if separator and key == "mnt_id":
                    return int(value.strip())
    finally:
        os.close(descriptor)
    raise ValueError("open descriptor did not expose a mount ID")


def _read_capabilities(status_path):
    result = {}
    with open(status_path, "r", encoding="utf-8") as stream:
        for line in stream:
            key, separator, value = line.partition(":")
            if separator and key in ("CapEff", "CapPrm", "CapBnd"):
                result[key] = value.strip()
    effective = result.get("CapEff")
    if effective:
        try:
            result["cap_sys_admin_effective"] = bool(
                int(effective, 16) & (1 << _CAP_SYS_ADMIN)
            )
        except ValueError:
            result["cap_sys_admin_effective"] = None
    else:
        result["cap_sys_admin_effective"] = None
    return result


def _quota_observation(mount):
    options = set(mount["mount_options"]) | set(mount["super_options"])
    filesystem = mount["filesystem_type"]
    if filesystem == "xfs" and options.intersection(("prjquota", "pquota")):
        candidate = "XFS_PROJECT_QUOTA_MOUNT_OPTION_OBSERVED"
    elif filesystem == "ext4" and "prjquota" in options:
        candidate = "EXT4_PROJECT_QUOTA_MOUNT_OPTION_OBSERVED"
    else:
        candidate = "NO_PROJECT_QUOTA_MOUNT_OPTION_OBSERVED"
    return {
        "backend_candidate": candidate,
        "backend_selection": "PENDING_WORKER_HOST_ACCEPTANCE",
        "hard_quota_enforcement": "NOT_PROVEN",
        "configured_hard_limit_bytes": None,
        "current_allocated_bytes": None,
        "high_water_allocated_bytes": None,
        "note": (
            "Mount options and process capabilities are observations only. "
            "They do not prove quota feature activation, project assignment, "
            "write-path enforcement, or permission to manage quotas."
        ),
    }


def inspect_scratch_path(path, mountinfo_path="/proc/self/mountinfo",
                         status_path="/proc/self/status"):
    """Return a JSON-safe, read-only snapshot for an existing directory."""
    report = {
        "schema_version": 1,
        "status": "INSPECTION_FAILED",
        "path": os.path.abspath(os.fspath(path)),
        "quota": {
            "backend_candidate": "UNKNOWN",
            "backend_selection": "PENDING_WORKER_HOST_ACCEPTANCE",
            "hard_quota_enforcement": "NOT_PROVEN",
            "configured_hard_limit_bytes": None,
            "current_allocated_bytes": None,
            "high_water_allocated_bytes": None,
        },
        "warnings": [],
    }

    if not sys.platform.startswith("linux"):
        report["status"] = "UNSUPPORTED_PLATFORM"
        report["warnings"].append(
            "Linux /proc/self/mountinfo is required for this diagnostic."
        )
        return report

    resolved_path = os.path.realpath(report["path"])
    report["resolved_path"] = resolved_path
    try:
        info = os.stat(resolved_path)
    except OSError as exc:
        report["status"] = "INVALID_PATH"
        report["error"] = "{}: {}".format(type(exc).__name__, str(exc))
        return report

    if not stat.S_ISDIR(info.st_mode):
        report["status"] = "INVALID_PATH"
        report["error"] = "scratch path must resolve to an existing directory"
        return report

    partial = False
    try:
        writable_and_searchable = os.access(
            resolved_path, os.W_OK | os.X_OK, effective_ids=True
        )
        permission_check_identity = "effective"
    except (NotImplementedError, OSError, TypeError) as exc:
        writable_and_searchable = None
        permission_check_identity = "unavailable"
        partial = True
        report["warnings"].append(
            "effective-ID permission check unavailable: {}: {}".format(
                type(exc).__name__, str(exc)
            )
        )
    report["directory"] = {
        "owner_uid": info.st_uid,
        "owner_gid": info.st_gid,
        "mode": stat.S_IMODE(info.st_mode),
        "worker_uid": os.geteuid(),
        "worker_gid": os.getegid(),
        "permission_check_identity": permission_check_identity,
        "writable_and_searchable": writable_and_searchable,
    }
    try:
        usage = os.statvfs(resolved_path)
        fragment_size = usage.f_frsize or usage.f_bsize
        report["filesystem_capacity"] = {
            "fragment_size_bytes": fragment_size,
            "total_bytes": usage.f_blocks * fragment_size,
            "free_bytes": usage.f_bfree * fragment_size,
            "available_to_unprivileged_bytes": usage.f_bavail * fragment_size,
        }
    except OSError as exc:
        partial = True
        report["warnings"].append(
            "statvfs unavailable: {}: {}".format(type(exc).__name__, str(exc))
        )

    try:
        with open(mountinfo_path, "r", encoding="utf-8") as stream:
            mounts = parse_mountinfo(stream.read())
    except (OSError, UnicodeError, ValueError) as exc:
        partial = True
        report["warnings"].append(
            "mountinfo unavailable or invalid: {}: {}".format(
                type(exc).__name__, str(exc)
            )
        )
        mounts = []

    try:
        visible_mount_id = _mount_id_for_path(resolved_path)
    except (OSError, ValueError) as exc:
        visible_mount_id = None
        partial = True
        report["warnings"].append(
            "visible mount identity unavailable: {}: {}".format(
                type(exc).__name__, str(exc)
            )
        )

    matching = [
        mount for mount in mounts
        if visible_mount_id is not None
        and mount["mount_id"] == visible_mount_id
        and _contains(os.path.normpath(mount["mount_point"]), resolved_path)
    ]
    if len(matching) == 1:
        mount = matching[0]
        report["mount"] = mount
        report["quota"] = _quota_observation(mount)
    else:
        partial = True
        report["warnings"].append(
            "The visible mount ID could not be matched uniquely to mountinfo."
        )

    try:
        capabilities = _read_capabilities(status_path)
        report["process_capabilities"] = capabilities
        if capabilities.get("cap_sys_admin_effective") is None:
            partial = True
            report["warnings"].append(
                "effective process capabilities could not be determined."
            )
    except (OSError, UnicodeError) as exc:
        partial = True
        report["warnings"].append(
            "process capabilities unavailable: {}: {}".format(
                type(exc).__name__, str(exc)
            )
        )

    report["status"] = "PARTIAL" if partial else "INSPECTED"
    if report["directory"]["writable_and_searchable"] is False:
        report["warnings"].append(
            "The effective worker identity cannot write and search this directory."
        )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--path",
        default=os.environ.get("WORKFLOW_ATTEMPT_SCRATCH_ROOT") or None,
        help=(
            "Existing worker scratch directory to inspect "
            "(required if no configured root exists)."
        ),
    )
    parser.add_argument(
        "--mountinfo",
        default="/proc/self/mountinfo",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--proc-status",
        default="/proc/self/status",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)
    if not args.path:
        parser.error(
            "--path is required when WORKFLOW_ATTEMPT_SCRATCH_ROOT is unset"
        )
    report = inspect_scratch_path(
        args.path, mountinfo_path=args.mountinfo, status_path=args.proc_status
    )
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report["status"] == "INSPECTED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
