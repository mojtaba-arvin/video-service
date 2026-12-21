#!/usr/bin/env python3
"""Audit or enable the repository-level GitHub Auto-merge capability."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Any

REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def gh(args: list[str], payload: dict[str, Any] | None = None) -> Any:
    command = ["gh", "api", *args]
    result = subprocess.run(
        command,
        input=None if payload is None else json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"gh api {' '.join(args[:3])} failed: {result.stderr.strip()}")
    return json.loads(result.stdout) if result.stdout.strip() else None


def configure(repository: str, apply: bool = False) -> str:
    if not REPOSITORY.fullmatch(repository):
        raise ValueError("repository must be OWNER/REPOSITORY")
    subprocess.run(["gh", "auth", "status"], check=True, stdout=subprocess.DEVNULL)
    state = gh(["repos/" + repository])
    if (state.get("full_name") or "").casefold() != repository.casefold():
        raise RuntimeError("repository identity read-back mismatch")
    if state.get("permissions", {}).get("admin") is not True:
        raise RuntimeError("authenticated identity lacks repository admin permission")
    if state.get("allow_auto_merge") is True:
        return "ALREADY_CONFIGURED"
    if not apply:
        return "NEEDS_UPDATE"
    gh(["--method", "PATCH", "repos/" + repository, "--input", "-"], {"allow_auto_merge": True})
    verified = gh(["repos/" + repository])
    if verified.get("allow_auto_merge") is not True:
        raise RuntimeError("Auto-merge setting read-back failed")
    return "APPLIED_VERIFIED"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", help="OWNER/REPOSITORY")
    parser.add_argument("--apply", action="store_true", help="enable Auto-merge; default is read-only audit")
    args = parser.parse_args()
    try:
        result = configure(args.repository, args.apply)
        print(result)
        if result == "NEEDS_UPDATE":
            print("Run again with --apply using an authenticated repository administrator.")
        return 0
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
