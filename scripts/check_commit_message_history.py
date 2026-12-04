#!/usr/bin/env python3
"""Validate every PR commit message using complete local Git history."""
import argparse
import os
import subprocess
import sys

from check_commit_message import get_json, validate_pr


def local_commit_shas(base_sha, head_sha):
    for label, sha in (("base", base_sha), ("head", head_sha)):
        if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise RuntimeError(f"invalid {label} commit SHA")
        subprocess.run(["git", "cat-file", "-e", sha + "^{commit}"],
                       check=True, capture_output=True, text=True)
    shallow = subprocess.run(["git", "rev-parse", "--is-shallow-repository"],
                             check=True, capture_output=True, text=True).stdout.strip()
    if shallow != "false":
        raise RuntimeError("refusing incomplete validation from a shallow Git repository")
    ancestry = subprocess.run(["git", "merge-base", "--is-ancestor", base_sha, head_sha],
                              check=False, capture_output=True, text=True)
    if ancestry.returncode != 0:
        raise RuntimeError("PR base is not an ancestor of the PR head; refusing ambiguous commit coverage")
    result = subprocess.run(
        ["git", "rev-list", "--reverse", "--topo-order", base_sha + ".." + head_sha],
        check=True, capture_output=True, text=True,
    )
    shas = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(shas) != len(set(shas)):
        raise RuntimeError("local Git history returned duplicate commits")
    if any(len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha) for sha in shas):
        raise RuntimeError("local Git history returned an invalid commit SHA")
    return shas


def self_test():
    shas = [f"{i:040x}" for i in range(1, 302)]
    assert len(shas) == 301
    assert len(set(shas)) == 301
    commits = [
        {"sha": sha, "commit": {"message": "feat: add item", "parents": []}, "parents": []}
        for sha in shas
    ]
    assert not validate_pr("feat: validate every commit", "", commits)
    bad = list(commits)
    bad[-1] = {"sha": shas[-1], "commit": {"message": "bad subject", "parents": []}, "parents": []}
    assert any("commit 301" in error for error in validate_pr("feat: validate every commit", "", bad))
    print("PASS: complete commit-message history self-tests (>250 commits)")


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
    commits = []
    for sha in shas:
        item = get_json(base + "/commits/" + sha, args.token, args.repository)
        if not isinstance(item, dict) or item.get("sha") != sha or not isinstance(item.get("commit"), dict):
            raise RuntimeError("GitHub API returned incomplete or mismatched commit metadata for " + sha)
        commits.append(item)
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
