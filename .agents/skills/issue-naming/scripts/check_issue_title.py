#!/usr/bin/env python3
"""Validate human-authored GitHub Issue titles against the Bootstrap contract."""

from __future__ import annotations

import argparse
import re
import sys

HEADER = re.compile(
    r"^(?P<type>feat|fix|enhancement|refactor|security|perf|test|docs|ci|build|chore|research|release)"
    r"\((?P<scope>[a-z0-9]+(?:-[a-z0-9]+)*)\): "
    r"(?P<summary>[a-z0-9][a-z0-9 ,:'\"/()+=_-]*)$"
)
VAGUE_SUMMARIES = {
    "updates",
    "update",
    "work",
    "misc",
    "fix stuff",
    "wip",
    "changes",
    "various updates",
    "things",
    "improvements",
}


def validate(title: str) -> list[str]:
    if not isinstance(title, str) or not title.strip():
        return ["title is empty"]
    normalized = title.strip()
    errors: list[str] = []
    if len(normalized) > 100:
        errors.append("title exceeds 100 characters")
    match = HEADER.fullmatch(normalized)
    if not match:
        errors.append("title must use type(kebab-scope): lowercase action-oriented summary")
    else:
        summary = match.group("summary")
        if summary in VAGUE_SUMMARIES:
            errors.append("title summary is too vague")
        if summary.endswith("."):
            errors.append("title must not end with a period")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title", required=True)
    args = parser.parse_args()
    errors = validate(args.title)
    if errors:
        for error in errors:
            print(f"Invalid Issue title: {error}", file=sys.stderr)
        return 1
    print("Issue title is valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
