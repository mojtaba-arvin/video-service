#!/usr/bin/env python3
"""Validate every PR commit from complete local history with bounded GraphQL metadata batches."""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

from check_commit_identity import (
    get_json,
    get_user_json,
    hydrate_graphql_author_types,
    validate,
)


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


def build_graphql_commit_query(repository, shas):
    parts = repository.split("/", 1)
    if len(parts) != 2 or any(
        not re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in parts
    ):
        raise RuntimeError("invalid repository name for GraphQL metadata lookup")
    if not shas or len(shas) > 50:
        raise RuntimeError("GraphQL metadata batches must contain 1 to 50 commits")

    owner, name = parts
    fields = []
    for index, sha in enumerate(shas):
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise RuntimeError("invalid commit SHA for GraphQL metadata lookup")
        fields.append(
            f"c{index}: object(oid: {json.dumps(sha)}) {{ "
            "... on Commit { oid message "
            "parents(first: 3) { totalCount } "
            "author { name email user { login } } "
            "committer { name email user { login } } } }"
        )
    return (
        "query { repository(owner: " + json.dumps(owner)
        + ", name: " + json.dumps(name) + ") { "
        + " ".join(fields) + " } }"
    )


def post_graphql(query, token):
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query}).encode("utf-8"),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        raise RuntimeError(
            "GitHub GraphQL API returned HTTP " + str(error.code) + ": " + detail[:500]
        ) from error
    if not isinstance(payload, dict) or payload.get("errors"):
        errors = payload.get("errors") if isinstance(payload, dict) else None
        raise RuntimeError(
            "GitHub GraphQL API returned errors: " + json.dumps(errors)[:500]
        )
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("GitHub GraphQL API returned no data")
    return data


def fetch_commit_batch(repository, token, shas):
    data = post_graphql(build_graphql_commit_query(repository, shas), token)
    repository_data = data.get("repository")
    if not isinstance(repository_data, dict):
        raise RuntimeError("GitHub GraphQL API returned no repository object")

    commits = []
    for index, expected_sha in enumerate(shas):
        item = repository_data.get("c" + str(index))
        if not isinstance(item, dict) or item.get("oid") != expected_sha:
            raise RuntimeError(
                "GitHub GraphQL API returned missing or mismatched commit metadata for "
                + expected_sha
            )
        author = item.get("author") if isinstance(item.get("author"), dict) else {}
        committer = item.get("committer") if isinstance(item.get("committer"), dict) else {}
        author_user = author.get("user") if isinstance(author.get("user"), dict) else None
        committer_user = committer.get("user") if isinstance(committer.get("user"), dict) else None
        commits.append({
            "sha": expected_sha,
            "commit": {
                "message": item.get("message"),
                "author": {"name": author.get("name"), "email": author.get("email")},
                "committer": {"name": committer.get("name"), "email": committer.get("email")},
            },
            "author": {"login": author_user.get("login")} if author_user else None,
            "committer": {"login": committer_user.get("login")} if committer_user else None,
            "parents": [
                {} for _ in range((item.get("parents") or {}).get("totalCount", 0))
            ],
        })
    return commits


def collect_commit_metadata(shas, fetch_batch):
    if not shas or len(shas) != len(set(shas)):
        raise RuntimeError("invalid or duplicate local commit SHA list")

    commits = []
    for offset in range(0, len(shas), 50):
        expected_batch = shas[offset:offset + 50]
        batch = fetch_batch(expected_batch)
        if not isinstance(batch, list) or len(batch) != len(expected_batch):
            raise RuntimeError("GitHub metadata batch did not cover the exact requested commit SHAs")
        for expected_sha, item in zip(expected_batch, batch):
            if not isinstance(item, dict) or item.get("sha") != expected_sha:
                raise RuntimeError(
                    "GitHub API returned mismatched commit metadata for " + expected_sha
                )
            if not isinstance(item.get("commit"), dict):
                raise RuntimeError(
                    "GitHub API returned incomplete commit metadata for " + expected_sha
                )
            commits.append(item)
    return commits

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

    batch_calls = []

    def fetch_batch(batch_shas):
        batch_calls.append(list(batch_shas))
        return [
            {
                "sha": sha,
                "commit": {"message": "feat: valid"},
                "author": {"login": "mojtaba-arvin"},
                "committer": {"login": "mojtaba-arvin"},
            }
            for sha in batch_shas
        ]

    metadata = collect_commit_metadata(shas, fetch_batch)
    assert len(metadata) == 301
    assert [item["sha"] for item in metadata] == shas
    assert [len(batch) for batch in batch_calls] == [50, 50, 50, 50, 50, 50, 1]

    try:
        collect_commit_metadata(
            shas,
            lambda batch: [{"sha": "0" * 40, "commit": {}} for _ in batch],
        )
        raise AssertionError("mismatched commit response must fail closed")
    except RuntimeError as exc:
        assert "mismatched" in str(exc)

    try:
        collect_commit_metadata(shas, lambda batch: [])
        raise AssertionError("incomplete metadata batch must fail closed")
    except RuntimeError as exc:
        assert "exact requested commit SHAs" in str(exc)

    query = build_graphql_commit_query("mojtaba-arvin/video-service", shas[:2])
    assert 'repository(owner: "mojtaba-arvin", name: "video-service")' in query
    assert 'object(oid: "' + shas[0] + '")' in query
    assert "parents(first: 3) { totalCount }" in query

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
        shas,
        lambda batch: fetch_commit_batch(args.repository, args.token, batch),
    )
    # REST commit metadata links author logins but omits authoritative account
    # IDs and account types. Hydrate those fields before applying the narrow
    # Gateway automation exception; fail closed if any lookup is incomplete.
    hydrate_graphql_author_types(
        commits, lambda login: get_user_json(login, args.token)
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
