#!/usr/bin/env python3
"""Fail the aggregate gate when PR commit-message validation did not pass."""
import argparse
import sys


def validate_gate_result(is_pull_request, result):
    if is_pull_request and result != "success":
        return f"Commit message validation result was {result!r}; expected 'success'"
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("is_pull_request", choices=("true", "false"))
    parser.add_argument("result")
    args = parser.parse_args()
    error = validate_gate_result(args.is_pull_request == "true", args.result)
    if error:
        print("ERROR: " + error, file=sys.stderr)
        return 1
    print("PASS: commit-message result is compatible with this event")
    return 0


if __name__ == "__main__":
    sys.exit(main())
