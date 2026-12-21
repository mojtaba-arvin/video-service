from __future__ import annotations

import json
import re
import subprocess
import sys
from typing import Any

EXPECTED_MESSAGE = (
    'unexpected key "queue" for "concurrency" section. '
    'expected one of "cancel-in-progress", "group"'
)
EXPECTED_FILES = {
    ".github/workflows/pending-actions.yml",
    ".github/workflows/pending-actions-manual.yml",
}
EXPECTED_SNIPPET = re.compile(r"(?m)^\s*queue:\s*single\s*$")


def is_expected_queue_diagnostic(diagnostic: Any) -> bool:
    """Match only the known actionlint false positive for managed queue workflows."""
    return (
        isinstance(diagnostic, dict)
        and diagnostic.get("kind") == "syntax-check"
        and diagnostic.get("message") == EXPECTED_MESSAGE
        and diagnostic.get("filepath") in EXPECTED_FILES
        and isinstance(diagnostic.get("snippet"), str)
        and EXPECTED_SNIPPET.search(diagnostic["snippet"]) is not None
    )


def partition_diagnostics(diagnostics: list[Any]) -> tuple[list[Any], list[Any]]:
    ignored = [item for item in diagnostics if is_expected_queue_diagnostic(item)]
    unexpected = [item for item in diagnostics if not is_expected_queue_diagnostic(item)]
    return unexpected, ignored


def main() -> int:
    command = ["actionlint", "-format", "{{json .}}", *sys.argv[1:]]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as exc:
        print(f"actionlint could not be started: {exc}", file=sys.stderr)
        return 2

    if completed.stderr:
        print(completed.stderr, file=sys.stderr, end="" if completed.stderr.endswith("\n") else "\n")
        return completed.returncode or 2
    if completed.returncode not in (0, 1):
        print(f"actionlint exited with status {completed.returncode}", file=sys.stderr)
        return completed.returncode

    try:
        diagnostics = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        print(f"actionlint did not return valid JSON diagnostics: {exc}", file=sys.stderr)
        return 2
    if not isinstance(diagnostics, list):
        print("actionlint JSON output must be an array", file=sys.stderr)
        return 2

    unexpected, ignored = partition_diagnostics(diagnostics)
    if unexpected:
        print(json.dumps(unexpected, indent=2), file=sys.stderr)
        return 1
    if completed.returncode == 1 and not ignored:
        print("actionlint failed without a recognized queue diagnostic", file=sys.stderr)
        return 1
    if ignored:
        print(
            f"actionlint: ignored {len(ignored)} verified concurrency.queue compatibility diagnostic(s); all other checks passed",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
