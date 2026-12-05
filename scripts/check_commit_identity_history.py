#!/usr/bin/env python3
"""Validate every PR commit using complete local Git history, not the capped PR commits endpoint."""
import argparse
import os
import subprocess
import sys

from check_commit_identity import get_json, validate, validate_api_url

API_HOST = "api.github.com"


def local_commit_shas(base_sha, head_sha, run=subprocess.run):
    for label, sha in (("base", base_sha), ("head", head_sha)):
        if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise RuntimeError(f"invalid {label} commit SHA")
        run(["git", "cat-file", "-e", sha + "^{commit}"],
            check=True, capture_output=True, text=True)
    shallow = run(["git", "rev-parse", "--is-shallow-repository"],
                  check=True, capture_output=True, text=True).stdout.strip()
    if shallow != "false":
        raise RuntimeError("refusing incomplete validation from a shallow Git repository")
    ancestry = run(["git", "merge-base", "--is-ancestor", base_sha, head_sha],
                   check=False, capture_output=True, text=True)
    if ancestry.returncode != 0:
        raise RuntimeError("PR base is not an ancestor of the PR head; refusing ambiguous commit coverage")
    result = run(["git", "rev-list", "--reverse", "--topo-order", base_sha + ".." + head_sha],
                 check=True, capture_output=True, text=True)
    shas = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(shas) != len(set(shas)):
        raise RuntimeError("local Git history returned duplicate commits")
    if any(len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha) for sha in shas):
        raise RuntimeError("local Git history returned an invalid commit SHA")
    return shas


def collect_commit_metadata(base_sha, shas, fetch_page):
    if not isinstance(base_sha, str) or len(base_sha) != 40:
        raise RuntimeError("invalid base SHA for commit metadata lookup")
    if not shas or len(shas) != len(set(shas)):
        raise RuntimeError("invalid or duplicate local commit SHA list")

    expected = set(shas)
    commits_by_sha = {}
    found_base = False
    max_pages = (len(shas) + 1 + 99) // 100

    for page in range(1, max_pages + 1):
        batch = fetch_page(page)
        if not isinstance(batch, list) or len(batch) > 100:
            raise RuntimeError("GitHub API returned a malformed commit page")
        if not batch:
            break

        for item in batch:
            if not isinstance(item, dict) or not isinstance(item.get("sha"), str):
                raise RuntimeError("GitHub API returned an invalid commit entry")
            sha = item["sha"]
            if sha == base_sha:
                found_base = True
                break
            if sha not in expected:
                raise RuntimeError("GitHub API returned a commit outside the exact PR range: " + sha)
            if sha in commits_by_sha:
                raise RuntimeError("GitHub API returned duplicate commit metadata for " + sha)
            if not isinstance(item.get("commit"), dict):
                raise RuntimeError("GitHub API returned incomplete commit metadata for " + sha)
            commits_by_sha[sha] = item

        if found_base or len(batch) < 100:
            break

    if not found_base:
        raise RuntimeError("GitHub API commit pages did not reach the exact PR base SHA")
    missing = expected.difference(commits_by_sha)
    if missing:
        raise RuntimeError(
            "incomplete GitHub commit metadata coverage: missing "
            + str(len(missing)) + " commits from the exact PR range"
        )
    return [commits_by_sha[sha] for sha in shas]


def self_test():
    class Result:
        def __init__(self, stdout="", returncode=0):
            self.stdout, self.returncode = stdout, returncode

    def fake_run(args, check, capture_output, text):
        if args[:3] == ["git", "rev-parse", "--is-shallow-repository"]:
            return Result("false\n")
        if args[:3] == ["git", "merge-base", "--is-ancestor"]:
            return Result(returncode=0)
        if args[:2] == ["git", "rev-list"]:
            return Result("\n".join(f"{i:040x}" for i in range(1, 302)) + "\n")
        return Result()

    shas = local_commit_shas("a" * 40, "b" * 40, run=fake_run)
    assert len(shas) == 301
    assert len(set(shas)) == 301

    api_commits = [
        {"sha": sha, "commit": {"message": "feat: valid"}}
        for sha in reversed(shas)
    ] + [{"sha": "a" * 40, "commit": {"message": "base"}}]
    pages = [api_commits[index:index + 100] for index in range(0, len(api_commits), 100)]
    page_calls = []

    def fetch_page(page):
        page_calls.append(page)
        return pages[page - 1]

    metadata = collect_commit_metadata("a" * 40, shas, fetch_page)
    assert len(metadata) == 301
    assert [item["sha"] for item in metadata] == shas
    assert page_calls == [1, 2, 3, 4]

    try:
        collect_commit_metadata(
            "a" * 40, shas,
            lambda page: [{"sha": "0" * 40, "commit": {}}],
        )
        raise AssertionError("unexpected commit response must fail closed")
    except RuntimeError as exc:
        assert "outside the exact PR range" in str(exc)

    try:
        collect_commit_metadata(
            "a" * 40, shas,
            lambda page: pages[page - 1][:-1] if page == len(pages) else pages[page - 1],
        )
        raise AssertionError("missing base commit must fail closed")
    except RuntimeError as exc:
        assert "base SHA" in str(exc)

    def shallow_run(args, check, capture_output, text):
        if args[:3] == ["git", "rev-parse", "--is-shallow-repository"]:
            return Result("true\n")
        return Result()
    try:
        local_commit_shas("a" * 40, "b" * 40, run=shallow_run)
        raise AssertionError("shallow history must fail closed")
    except RuntimeError as exc:
        assert "shallow" in str(exc)

    def duplicate_run(args, check, capture_output, text):
        if args[:2] == ["git", "cat-file"]:
            return Result()
        if args[:3] == ["git", "rev-parse", "--is-shallow-repository"]:
            return Result("false\n")
        if args[:3] == ["git", "merge-base", "--is-ancestor"]:
            return Result(returncode=0)
        if args[:2] == ["git", "rev-list"]:
            return Result(("1" * 40) + "\n" + ("1" * 40) + "\n")
        return Result()

    try:
        local_commit_shas("a" * 40, "b" * 40, run=duplicate_run)
        raise AssertionError("duplicate SHAs must fail closed")
    except RuntimeError as exc:
        assert "duplicate" in str(exc)

    def missing_object_run(args, check, capture_output, text):
        if args[:2] == ["git", "cat-file"]:
            raise subprocess.CalledProcessError(128, args, stderr="missing object")
        return Result()

    try:
        local_commit_shas("a" * 40, "b" * 40, run=missing_object_run)
        raise AssertionError("missing base object must fail closed")
    except subprocess.SubprocessError:
        pass

    def wrong_ancestry_run(args, check, capture_output, text):
        if args[:2] == ["git", "cat-file"]:
            return Result()
        if args[:3] == ["git", "rev-parse", "--is-shallow-repository"]:
            return Result("false\n")
        if args[:3] == ["git", "merge-base", "--is-ancestor"]:
            return Result(returncode=1)
        return Result()

    try:
        local_commit_shas("a" * 40, "b" * 40, run=wrong_ancestry_run)
        raise AssertionError("non-ancestor base must fail closed")
    except RuntimeError as exc:
        assert "ancestor" in str(exc)

    try:
        local_commit_shas("not-a-sha", "b" * 40, run=fake_run)
        raise AssertionError("invalid SHA must fail closed")
    except RuntimeError as exc:
        assert "invalid base" in str(exc)

    print("PASS: complete commit identity history self-tests (>250 commits)")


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
    commits = collect_commit_metadata(
        args.base_sha,
        shas,
        lambda page: get_json(
            base + "/commits?sha=" + args.head_sha + "&per_page=100&page=" + str(page),
            args.token,
            args.repository,
        ),
    )
    errors = validate(pr, commits)
    print(f"Checked {len(commits)} commits in {args.repository}#{args.pr_number}")
    if errors:
        print("\n".join("ERROR: " + error for error in errors), file=sys.stderr)
        return 1
    print("PASS: no prohibited AI/agent/bot authors or co-author trailers")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as error:
        print("ERROR: identity validation incomplete: " + str(error), file=sys.stderr)
        sys.exit(2)
