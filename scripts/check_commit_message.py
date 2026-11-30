#!/usr/bin/env python3
"""Validate commit subjects and squash PR titles without rewriting history."""
import argparse
import http.client
import json
import os
import re
import sys
import urllib.parse

API_HOST = "api.github.com"
MAX_SUBJECT_LENGTH = 100
MAX_PR_COMMITS = 250
TYPES = {"feat", "fix", "docs", "test", "refactor", "style", "perf", "ci",
         "build", "chore", "security", "ops", "merge", "revert"}
SCOPE = r"[a-z0-9]+(?:-[a-z0-9]+)*(?:,[a-z0-9]+(?:-[a-z0-9]+)*)*"
HEADER_RE = re.compile(
    r"^(?P<type>[a-z]+)(?:\((?P<scope>" + SCOPE + r")\))?(?P<breaking>!)?: "
    r"(?P<summary>[^\r\n]+)$"
)
MERGE_SUBJECTS = (
    re.compile(r"^Merge branch '[^'\r\n]+' into [^\r\n]+$"),
    re.compile(r"^Merge pull request #[1-9][0-9]* from [A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+$"),
    re.compile(r"^Merge develop and [a-z0-9][^\r\n]*$"),
)
VAGUE = {"updates", "update", "work", "misc", "fix stuff", "wip"}


def has_breaking_footer(message):
    lines = (message or "").splitlines()
    return any(
        index > 0 and not lines[index - 1].strip()
        and re.match(r"^BREAKING CHANGE: \S.*$", line)
        for index, line in enumerate(lines)
    )


def validate_message(message, label="message", parents=None, footer_source=None):
    if not isinstance(message, str) or not message:
        return [f"{label}: message is empty or not text"]
    subject = message.splitlines()[0]
    if (isinstance(parents, list) and len(parents) >= 2
            and any(p.fullmatch(subject) for p in MERGE_SUBJECTS)):
        return []
    errors = []
    if subject != subject.strip():
        errors.append(f"{label}: subject has leading or trailing whitespace")
    if len(subject) > MAX_SUBJECT_LENGTH:
        errors.append(f"{label}: subject exceeds {MAX_SUBJECT_LENGTH} characters")
    match = HEADER_RE.fullmatch(subject)
    if not match:
        errors.append(f"{label}: expected '<type>(<scope>)!: <lowercase summary>'")
        return errors
    if match.group("type") not in TYPES:
        errors.append(f"{label}: unsupported type {match.group('type')!r}")
    summary = match.group("summary")
    if summary != summary.strip():
        errors.append(f"{label}: summary has leading or trailing whitespace")
    if not re.match(r"^[a-z0-9]", summary):
        errors.append(f"{label}: summary must start lowercase")
    if summary.endswith("."):
        errors.append(f"{label}: summary must not end with a period")
    if summary.casefold() in VAGUE:
        errors.append(f"{label}: summary is too vague")
    if match.group("breaking"):
        source = footer_source if footer_source is not None else message
        if not has_breaking_footer(source):
            errors.append(f"{label}: breaking marker requires a non-empty BREAKING CHANGE: footer")
    return errors


def validate_pr(title, body, commits):
    errors = validate_message(title, "PR title", footer_source=body)
    for index, item in enumerate(commits, 1):
        if not isinstance(item, dict) or not isinstance(item.get("commit"), dict):
            raise RuntimeError("GitHub API returned an invalid commit entry")
        message = item["commit"].get("message")
        sha = item.get("sha")
        if not isinstance(message, str) or not message or not isinstance(sha, str) or not sha:
            raise RuntimeError("GitHub API returned a commit without message or SHA")
        errors.extend(validate_message(message, f"commit {index} ({sha[:12]})",
                                       parents=item.get("parents")))
    return errors


def collect_commits(expected, fetch_page):
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        raise RuntimeError("GitHub API returned an invalid PR commit count")
    if expected > MAX_PR_COMMITS:
        raise RuntimeError(f"PR exceeds the {MAX_PR_COMMITS}-commit API validation limit")
    commits, page = [], 1
    while True:
        batch = fetch_page(page)
        if not isinstance(batch, list) or len(batch) > 100:
            raise RuntimeError("GitHub API returned a malformed commit page")
        if any(not isinstance(item, dict) or not item.get("sha") for item in batch):
            raise RuntimeError("GitHub API returned an invalid commit entry")
        commits.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    shas = [item["sha"] for item in commits]
    if len(shas) != len(set(shas)):
        raise RuntimeError("GitHub API returned duplicate commits")
    if len(commits) != expected:
        raise RuntimeError(f"incomplete commit coverage: expected {expected}, got {len(commits)}")
    return commits


def validate_api_url(url, repository):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository or ""):
        raise RuntimeError("repository must be an owner/name pair")
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname != API_HOST
            or parsed.port not in (None, 443) or parsed.username or parsed.password
            or parsed.fragment or not parsed.path.startswith("/repos/" + repository + "/")):
        raise RuntimeError("refusing GitHub API URL outside the intended repository")
    return parsed


def get_json(url, token, repository):
    parsed = validate_api_url(url, repository)
    connection = http.client.HTTPSConnection(API_HOST, timeout=30)
    try:
        path = parsed.path + (("?" + parsed.query) if parsed.query else "")
        connection.request("GET", path, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "commit-message-policy-check",
        })
        response = connection.getresponse()
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"GitHub API HTTP {response.status}: {response.reason}")
        payload = response.read(2_097_153)
        if len(payload) > 2_097_152:
            raise RuntimeError("GitHub API response exceeded 2 MiB")
        return json.loads(payload.decode("utf-8"))
    finally:
        connection.close()


def self_test():
    valid = (
        "feat(api): add endpoint",
        "security(webhooks): reject unsafe redirects",
        "ops: consolidate durable dispatch readiness",
        "feat(ops,security)!: remove legacy secret transport\n\n"
        "BREAKING CHANGE: clients must use encrypted references",
        "merge: sync develop into feature branch",
    )
    for message in valid:
        assert not validate_message(message), (message, validate_message(message))
    invalid = (
        "Update README.md", "Feat(api): add endpoint", "feature(api): add endpoint",
        "fix: fix stuff", "feat(api): add endpoint.", "feat(api): ", "WIP",
        "feat(Bad_Scope): add endpoint", "feat(api): " + ("x" * 100),
    )
    for message in invalid:
        assert validate_message(message), message
    merge = "Merge branch 'develop' into feature/example"
    assert not validate_message(merge, parents=[{"sha": "a"}, {"sha": "b"}])
    assert not validate_message("Merge develop and complete acceptance harness", parents=[{"sha": "a"}, {"sha": "b"}])
    assert validate_message(merge, parents=[{"sha": "a"}])
    commits = [
        {"sha": "a" * 40, "commit": {"message": "feat(api): add endpoint"}},
        {"sha": "b" * 40, "commit": {"message": "bad second commit"}},
    ]
    assert any("commit 2" in e for e in validate_pr("feat(api): add endpoint", "", commits))
    assert validate_pr("Add endpoint", "", commits[:1])
    fixture = [{"sha": f"{i:040x}", "commit": {"message": "feat: add item"}}
               for i in range(250)]
    assert len(collect_commits(250, lambda page: fixture[(page-1)*100:page*100])) == 250
    for expected, fetch, text in (
        (251, lambda page: [], "limit"),
        (101, lambda page: fixture[:100] if page == 1 else [], "incomplete"),
        (1, lambda page: {"bad": "page"}, "malformed"),
        (2, lambda page: [fixture[0], fixture[0]], "duplicate"),
    ):
        try:
            collect_commits(expected, fetch)
            raise AssertionError("pagination fixture must fail closed")
        except RuntimeError as error:
            assert text in str(error), str(error)
    for bad in ("http://api.github.com/repos/a/b/pulls/1",
                "https://evil.example/repos/a/b/pulls/1",
                "https://api.github.com.evil.example/repos/a/b/pulls/1",
                "https://api.github.com/repos/other/b/pulls/1"):
        try:
            validate_api_url(bad, "a/b")
            raise AssertionError("unsafe API URL accepted")
        except RuntimeError:
            pass
    validate_api_url("https://api.github.com/repos/a/b/pulls/1", "a/b")
    print("PASS: commit message policy self-tests")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--message-file")
    parser.add_argument("--message")
    parser.add_argument("--repository", default=os.getenv("GITHUB_REPOSITORY"))
    parser.add_argument("--pr-number", type=int, default=int(os.getenv("PR_NUMBER", "0")))
    parser.add_argument("--token", default=os.getenv("GITHUB_TOKEN"))
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if args.message_file or args.message is not None:
        message = args.message
        if args.message_file:
            with open(args.message_file, encoding="utf-8") as handle:
                message = handle.read()
        errors = validate_message(message, "commit message")
        if errors:
            print("\n".join("ERROR: " + e for e in errors), file=sys.stderr)
            return 1
        print("PASS: commit message subject")
        return 0
    if not (args.repository and args.pr_number > 0 and args.token):
        parser.error("--repository, --pr-number and --token are required for PR validation")
    base = "https://api.github.com/repos/" + args.repository
    pr = get_json(base + "/pulls/" + str(args.pr_number), args.token, args.repository)
    if not isinstance(pr, dict):
        raise RuntimeError("GitHub API returned a non-object PR response")
    event_title = os.getenv("PR_TITLE")
    if not event_title or event_title != pr.get("title"):
        raise RuntimeError("PR title is missing or changed during validation; rerun required")
    commits = collect_commits(
        pr.get("commits"),
        lambda page: get_json(base + f"/pulls/{args.pr_number}/commits?per_page=100&page={page}",
                              args.token, args.repository),
    )
    errors = validate_pr(event_title, pr.get("body") or "", commits)
    print(f"Checked PR title and {len(commits)} commit subjects in {args.repository}#{args.pr_number}")
    if errors:
        print("\n".join("ERROR: " + e for e in errors), file=sys.stderr)
        return 1
    print("PASS: PR title and every commit subject satisfy the policy")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (http.client.HTTPException, OSError, TimeoutError, ValueError, RuntimeError) as error:
        print(f"ERROR: commit message validation incomplete: {error}", file=sys.stderr)
        sys.exit(2)
