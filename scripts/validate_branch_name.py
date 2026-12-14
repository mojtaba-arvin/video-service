#!/usr/bin/env python3
"""Validate the canonical human-authored Git branch naming contract."""
from __future__ import annotations
import argparse
import re
import sys

BRANCH_NAME_PATTERN = re.compile(
    r"^(main|work/issue-[0-9]+-execution|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/"
    r"issue-[0-9]+-[a-z0-9]+(-[a-z0-9]+)*)$"
)

def is_valid_branch_name(branch_name: str) -> bool:
    """Return whether branch_name exactly matches the canonical contract."""
    return BRANCH_NAME_PATTERN.fullmatch(branch_name) is not None

def self_test() -> int:
    allowed = ("feat", "fix", "test", "docs", "refactor", "perf", "ci", "build", "chore", "audit", "quality")
    valid = ["main", "work/issue-123-execution"] + [f"{prefix}/issue-123-add-audio-ingestion" for prefix in allowed]
    invalid = [
        "develop", "master", "feature/issue-123-new-feature", "experiment/issue-81-prototype",
        "ops/issue-239-harness", "work/issue-123-implementation", "agent/issue-123-run",
        "release/issue-123-release", "dependabot/pip/example-1.2.3",
        "feat/add-audio-ingestion", "feat/issue-add-audio-ingestion", "feat/issue-123",
        "feat/issue-123-", "feat/issue--slug", "Feat/issue-123-new-feature",
        "feat/issue-123-New-Feature", "feat/issue-123-new_feature", "feat/issue-123-new feature",
        "feat/issue-123--new-feature", "feat/issue-123-new-feature-", "feat/issue-123-new-feature/extra",
        " feat/issue-123-new-feature", "feat/issue-123-new-feature ", "feat/issue-123-new-feature\n",
    ]
    failures = [f"expected valid: {name}" for name in valid if not is_valid_branch_name(name)]
    failures.extend(f"expected invalid: {name!r}" for name in invalid if is_valid_branch_name(name))
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    print(f"branch naming self-test passed ({len(valid)} valid, {len(invalid)} invalid)")
    return 0

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("branch_name", nargs="?")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        if args.branch_name is not None:
            parser.error("--self-test cannot be combined with branch_name")
        return self_test()
    if args.branch_name is None:
        parser.error("branch_name is required unless --self-test is used")
    if is_valid_branch_name(args.branch_name):
        print(f"valid branch name: {args.branch_name}")
        return 0
    print("invalid branch name: expected 'main', 'work/issue-<number>-execution', or '<allowed-type>/issue-<number>-<lowercase-kebab-slug>'", file=sys.stderr)
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
