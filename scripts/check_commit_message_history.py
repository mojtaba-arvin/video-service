#!/usr/bin/env python3
"""Validate every PR commit message using complete local Git history."""
import argparse
import os
import subprocess
import sys

from check_commit_message import get_json, validate_pr


def _run_git(arguments, run=subprocess.run):
    # SHA arguments are validated before use; shell=False keeps Git arguments
    # separate from shell parsing and prevents command-string interpretation.
    return run(["git", *arguments], check=True, capture_output=True, text=True)


def local_commit_shas(base_sha, head_sha, run=subprocess.run):
    for label, sha in (("base", base_sha), ("head", head_sha)):
        if not isinstance(sha, str) or len(sha) != 40 or any(
            c not in "0123456789abcdef" for c in sha
        ):
            raise RuntimeError(f"invalid {label} commit SHA")
        _run_git(["cat-file", "-e", sha + "^{commit}"], run=run)

    shallow = _run_git(["rev-parse", "--is-shallow-repository"], run=run).stdout.strip()
    if shallow != "false":
        raise RuntimeError("refusing incomplete validation from a shallow Git repository")

    ancestry = run(
        ["git", "merge-base", "--is-ancestor", base_sha, head_sha],
        check=False,
        capture_output=True,
        text=True,
    )
    if ancestry.returncode != 0:
        raise RuntimeError(
            "PR base is not an ancestor of the PR head; refusing ambiguous commit coverage"
        )

    result = _run_git(
        ["rev-list", "--reverse", "--topo-order", base_sha + ".." + head_sha],
        run=run,
    )
    shas = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(shas) != len(set(shas)):
        raise RuntimeError("local Git history returned duplicate commits")
    if any(
        len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha)
        for sha in shas
    ):
        raise RuntimeError("local Git history returned an invalid commit SHA")
    return shas


def local_commit_metadata(sha, run=subprocess.run):
    if not isinstance(sha, str) or len(sha) != 40 or any(
        c not in "0123456789abcdef" for c in sha
    ):
        raise RuntimeError("invalid commit SHA for local metadata lookup")

    parents_line = _run_git(["rev-list", "--parents", "-n", "1", sha], run=run)
    fields = parents_line.stdout.split()
    if not fields or fields[0] != sha:
        raise RuntimeError("local Git returned mismatched commit-parent metadata")

    message = _run_git(["show", "-s", "--format=%B", sha], run=run).stdout.rstrip("\n")
    if not message:
        raise RuntimeError("local Git returned a commit without a message")

    return {
        "sha": sha,
        "commit": {"message": message},
        "parents": [{"sha": parent} for parent in fields[1:]],
    }


def self_test():
    class Result:
        def __init__(self, stdout="", returncode=0):
            self.stdout = stdout
            self.returncode = returncode

    base_sha = "a" * 40
    head_sha = "b" * 40
    shas = [f"{i:040x}" for i in range(1, 302)]
    calls = []

    def fake_run(args, check, capture_output, text):
        calls.append(args)
        if args[1:3] == ["cat-file", "-e"]:
            return Result()
        if args[1:4] == ["rev-parse", "--is-shallow-repository"]:
            return Result("false\n")
        if args[1:4] == ["merge-base", "--is-ancestor"]:
            return Result(returncode=0)
        if args[1:4] == ["rev-list", "--reverse", "--topo-order"]:
            assert args[4] == base_sha + ".." + head_sha
            return Result("\n".join(shas) + "\n")
        if args[1:5] == ["rev-list", "--parents", "-n", "1"]:
            return Result(f"{shas[0]} {'c' * 40} {'d' * 40}\n")
        if args[1:4] == ["show", "-s", "--format=%B"]:
            return Result("Merge branch 'develop' into feature/example\n\nmerge body\n")
        raise AssertionError(f"unexpected Git command: {args}")

    complete = local_commit_shas(base_sha, head_sha, run=fake_run)
    assert complete == shas and len(complete) == 301
    metadata = local_commit_metadata(shas[0], run=fake_run)
    assert metadata["sha"] == shas[0]
    assert len(metadata["parents"]) == 2
    assert metadata["commit"]["message"].startswith("Merge branch 'develop'")
    assert not validate_pr(
        "fix(ci): validate complete history",
        "",
        [metadata] + [
            {
                "sha": sha,
                "commit": {"message": "feat: add item"},
                "parents": [{"sha": "c" * 40}],
            }
            for sha in shas[1:]
        ],
    )
    invalid = {
        "sha": shas[-1],
        "commit": {"message": "bad subject"},
        "parents": [{"sha": "c" * 40}],
    }
    errors = validate_pr("fix(ci): validate complete history", "", [metadata, invalid])
    assert any("commit 2" in error for error in errors)

    def duplicate_run(args, check, capture_output, text):
        if args[1:3] == ["cat-file", "-e"]:
            return Result()
        if args[1:4] == ["rev-parse", "--is-shallow-repository"]:
            return Result("false\n")
        if args[1:4] == ["merge-base", "--is-ancestor"]:
            return Result(returncode=0)
        if args[1:4] == ["rev-list", "--reverse", "--topo-order"]:
            return Result(f"{shas[0]}\n{shas[0]}\n")
        raise AssertionError(f"unexpected Git command: {args}")

    try:
        local_commit_shas(base_sha, head_sha, run=duplicate_run)
        raise AssertionError("duplicate commit SHAs must fail closed")
    except RuntimeError as error:
        assert "duplicate" in str(error)

    def missing_base_run(args, check, capture_output, text):
        if args[1:3] == ["cat-file", "-e"]:
            raise subprocess.CalledProcessError(128, args, stderr="missing object")
        return Result()

    try:
        local_commit_shas(base_sha, head_sha, run=missing_base_run)
        raise AssertionError("missing base object must fail closed")
    except subprocess.SubprocessError:
        pass

    def shallow_run(args, check, capture_output, text):
        if args[1:3] == ["cat-file", "-e"]:
            return Result()
        if args[1:4] == ["rev-parse", "--is-shallow-repository"]:
            return Result("true\n")
        return Result()

    try:
        local_commit_shas(base_sha, head_sha, run=shallow_run)
        raise AssertionError("shallow history must fail closed")
    except RuntimeError as error:
        assert "shallow" in str(error)

    def wrong_ancestry_run(args, check, capture_output, text):
        if args[1:3] == ["cat-file", "-e"]:
            return Result()
        if args[1:4] == ["rev-parse", "--is-shallow-repository"]:
            return Result("false\n")
        if args[1:4] == ["merge-base", "--is-ancestor"]:
            return Result(returncode=1)
        return Result()

    try:
        local_commit_shas(base_sha, head_sha, run=wrong_ancestry_run)
        raise AssertionError("a non-ancestor base must fail closed")
    except RuntimeError as error:
        assert "ancestor" in str(error)

    try:
        local_commit_shas("not-a-sha", head_sha, run=fake_run)
        raise AssertionError("malformed SHA must fail closed")
    except RuntimeError as error:
        assert "invalid base" in str(error)

    print("PASS: complete local commit-message history self-tests (>250 commits)")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", default=os.getenv("GITHUB_REPOSITORY"))
    parser.add_argument("--pr-number", type=int, default=int(os.getenv("PR_NUMBER", "0")))
    parser.add_argument("--token", default=os.getenv("GITHUB_TOKEN"))
    parser.add_argument("--base-sha", default=os.getenv("BASE_SHA"))
    parser.add_argument("--head-sha", default=os.getenv("HEAD_SHA"))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not (args.repository and args.pr_number > 0 and args.token):
        parser.error("--repository, --pr-number and --token are required")
    if not (args.base_sha and args.head_sha):
        parser.error("--base-sha and --head-sha are required")

    base = "https://api.github.com/repos/" + args.repository
    pr = get_json(base + "/pulls/" + str(args.pr_number), args.token, args.repository)
    if not isinstance(pr, dict):
        raise RuntimeError("GitHub API returned a non-object PR response")
    if (pr.get("base") or {}).get("sha") != args.base_sha:
        raise RuntimeError("PR base SHA changed during validation; rerun required")
    if (pr.get("head") or {}).get("sha") != args.head_sha:
        raise RuntimeError("PR head SHA changed during validation; rerun required")

    expected = pr.get("commits")
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        raise RuntimeError("GitHub API returned an invalid PR commit count")
    shas = local_commit_shas(args.base_sha, args.head_sha)
    if len(shas) != expected:
        raise RuntimeError(
            f"incomplete local commit coverage: PR reports {expected}, Git graph contains {len(shas)}"
        )

    # Commit messages and parent lists come from the already-verified local
    # Git object graph; only PR metadata uses the GitHub API in this job.
    commits = [local_commit_metadata(sha) for sha in shas]
    errors = validate_pr(pr.get("title"), pr.get("body") or "", commits)
    print(f"Checked PR title and {len(commits)} commit subjects in {args.repository}#{args.pr_number}")
    if errors:
        print("\n".join("ERROR: " + error for error in errors), file=sys.stderr)
        return 1
    print("PASS: PR title and every commit subject satisfy the policy")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as error:
        print("ERROR: commit-message validation incomplete: " + str(error), file=sys.stderr)
        sys.exit(2)
