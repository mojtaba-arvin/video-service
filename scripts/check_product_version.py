#!/usr/bin/env python3
"""Validate and expose the canonical Video Service product version."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def is_valid_semver(value: str) -> bool:
    match = SEMVER.fullmatch(value)
    if match is None:
        return False
    prerelease = match.group(4)
    return prerelease is None or all(
        not (identifier.isdigit() and len(identifier) > 1 and identifier.startswith("0"))
        for identifier in prerelease.split(".")
    )


def is_valid_semver(value: str) -> bool:
    return SEMVER.fullmatch(value) is not None


def read_product_version(path: Path) -> str:
    raw = path.read_text(encoding="utf-8")
    if not raw.endswith("\n") or raw.count("\n") != 1 or "\r" in raw:
        raise ValueError("VERSION must contain exactly one LF-terminated line")
    value = raw[:-1]
    if not value or value.strip() != value:
        raise ValueError("VERSION must contain one non-empty, unpadded value")
    if not is_valid_semver(value):
        raise ValueError("VERSION must contain a valid SemVer 2.0.0 value")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version-file", type=Path, default=Path("VERSION"))
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args()
    try:
        version = read_product_version(args.version_file)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as output:
            output.write(f"product_version={version}\n")
    print(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
