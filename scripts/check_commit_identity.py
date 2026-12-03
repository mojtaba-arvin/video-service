#!/usr/bin/env python3
"""Validate GitHub pull-request commit attribution without rewriting history."""
import argparse
import http.client
import json
import os
import re
import sys
import urllib.parse

NAME = "Mojtaba Arvin"
EMAIL = "m.arvin@live.com"
MARKER = "<!-- maintainer-directed-ai-work -->"
API_HOST = "api.github.com"
MAX_PR_COMMITS = 10_000

# These are deliberately exact identities, never substrings. A linked human
# GitHub account takes precedence over ambiguous product names such as Claude.
GENERIC_AGENT_NAMES = {
    "ai", "ai agent", "ai-agent", "ai assistant", "assistant",
    "assistant bot", "agent", "agent bot", "generic agent", "generic bot",
    "chatgpt", "codex", "gpt",
}
UNLINKED_AGENT_NAMES = GENERIC_AGENT_NAMES | {
    "claude", "copilot", "cursor", "gemini", "openai", "windsurf",
}
GENERIC_AGENT_EMAILS = {
    "ai@example.org", "assistant@example.org", "agent@example.org",
    "bot@example.org",
}
BOT_EMAIL_RE = re.compile(r"\[bot\]@users\.noreply\.github\.com$", re.I)

# Dependabot is the sole current automation-author exception. Both the PR
# origin and canonical author metadata must agree; a label cannot grant access.
DEPENDABOT_LOGIN = "dependabot[bot]"
DEPENDABOT_EMAIL = "49699333+dependabot[bot]@users.noreply.github.com"


def normalize(value):
    return " ".join((value or "").casefold().split()).strip(" ._-")


def is_prohibited_identity(name, email, login=None, account_type=None):
    normalized_name = normalize(name)
    normalized_email = (email or "").strip().casefold()
    if (account_type or "").casefold() == "bot":
        return True
    if (login and login.casefold().endswith("[bot]")) or normalized_name.endswith("[bot]"):
        return True
    if normalized_email in GENERIC_AGENT_EMAILS or BOT_EMAIL_RE.search(normalized_email):
        return True
    if normalized_name in GENERIC_AGENT_NAMES:
        return True
    # Product names alone are ambiguous when GitHub links the author to a
    # human account (e.g. a real person named Claude or Copilot).
    if not login and normalized_name in UNLINKED_AGENT_NAMES:
        return True
    return False


def is_approved_automation(pr, name, email, login, account_type):
    user = pr.get("user") or {}
    head = pr.get("head") or {}
    return (
        user.get("login") == DEPENDABOT_LOGIN
        and (head.get("ref") or "").startswith("dependabot/")
        and login == DEPENDABOT_LOGIN
        and account_type == "Bot"
        and (name or "").casefold() == DEPENDABOT_LOGIN
        and (email or "").casefold() == DEPENDABOT_EMAIL
    )


def validate(pr, commits):
    if not isinstance(pr, dict):
        raise RuntimeError("GitHub API returned a non-object PR response")
    errors = []
    maintainer_commit_seen = False

    for item in commits:
        if not isinstance(item, dict):
            raise RuntimeError("GitHub API returned an invalid commit entry")
        commit = item.get("commit", {})
        if not isinstance(commit, dict):
            raise RuntimeError("GitHub API returned an invalid commit object")

        # Git commit author fields and GitHub's linked author account are the
        # attribution subject. Committer fields describe who applied/transmitted
        # the commit (often web-flow) and must never overwrite author identity.
        author = commit.get("author") or {}
        github_author = item.get("author") or {}
        committer = commit.get("committer")
        github_committer = item.get("committer")
        if not isinstance(author, dict) or not isinstance(github_author, dict):
            raise RuntimeError("GitHub API returned invalid commit author metadata")
        if committer is not None and not isinstance(committer, dict):
            raise RuntimeError("GitHub API returned invalid commit committer metadata")
        if github_committer is not None and not isinstance(github_committer, dict):
            raise RuntimeError("GitHub API returned invalid GitHub committer metadata")

        name = author.get("name") or ""
        email = author.get("email") or ""
        login = github_author.get("login")
        account_type = github_author.get("type")
        sha = (item.get("sha") or "unknown")[:12]

        if not name or not email:
            errors.append(sha + ": missing author name/email")

        if is_prohibited_identity(name, email, login, account_type):
            if not is_approved_automation(pr, name, email, login, account_type):
                errors.append(
                    f"{sha}: prohibited AI/agent/bot author: "
                    f"{name!r} <{email}> login={login!r}"
                )

        if login == "mojtaba-arvin":
            maintainer_commit_seen = True
            if name != NAME or email.casefold() != EMAIL.casefold():
                errors.append(
                    f"{sha}: maintainer account must use {NAME} <{EMAIL}>, "
                    f"got {name!r} <{email}>"
                )
        elif email.casefold() == EMAIL.casefold():
            errors.append(
                f"{sha}: maintainer email must resolve to mojtaba-arvin, "
                f"not {login!r}"
            )

        for line in (commit.get("message") or "").splitlines():
            if line.casefold().startswith("co-authored-by:"):
                trailer = line.split(":", 1)[1].strip()
                match = re.fullmatch(r"(.+?)\s*<([^<>]+)>", trailer)
                if match:
                    co_name = match.group(1).strip().strip('"')
                    co_email = match.group(2).strip()
                else:
                    co_name, co_email = trailer, ""
                if is_prohibited_identity(co_name, co_email):
                    errors.append(
                        f"{sha}: prohibited AI/bot Co-authored-by trailer: "
                        f"{co_name!r} <{co_email}>"
                    )

    if MARKER in (pr.get("body") or "") and not maintainer_commit_seen:
        errors.append(
            "maintainer-directed AI work marker requires at least one commit "
            "authored by mojtaba-arvin"
        )
    return errors


def validate_api_url(url, repository):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise RuntimeError("repository must be an owner/name pair")
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != API_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or not parsed.path.startswith("/repos/" + repository + "/")
    ):
        raise RuntimeError("refusing GitHub API URL outside the intended HTTPS repository origin")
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
            "User-Agent": "commit-identity-policy-check",
        })
        response = connection.getresponse()
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"GitHub API HTTP {response.status}: {response.reason}")
        payload = response.read(2_097_153)
        if len(payload) > 2_097_152:
            raise RuntimeError("GitHub API response exceeded the 2 MiB safety limit")
        return json.loads(payload.decode())
    finally:
        connection.close()


def get_graphql_json(query, variables, token):
    connection = http.client.HTTPSConnection(API_HOST, timeout=30)
    body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    try:
        connection.request("POST", "/graphql", body=body, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "commit-identity-policy-check",
        })
        response = connection.getresponse()
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(
                f"GitHub GraphQL HTTP {response.status}: {response.reason}"
            )
        payload = response.read(2_097_153)
        if len(payload) > 2_097_152:
            raise RuntimeError("GitHub GraphQL response exceeded the 2 MiB safety limit")
        result = json.loads(payload.decode("utf-8"))
        if not isinstance(result, dict):
            raise RuntimeError("GitHub GraphQL returned a non-object response")
        if result.get("errors"):
            raise RuntimeError(
                "GitHub GraphQL errors: " + json.dumps(result["errors"])[:500]
            )
        return result
    finally:
        connection.close()


def collect_graphql_commits(pr, repository, pr_number, token, graphql_fetch=None):
    if not isinstance(pr, dict):
        raise RuntimeError("GitHub API returned a non-object PR response")
    expected = pr.get("commits")
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        raise RuntimeError("GitHub API returned an invalid PR commit count")
    if expected > MAX_PR_COMMITS:
        raise RuntimeError(
            f"PR reports {expected} commits; safety limit is {MAX_PR_COMMITS}; "
            "refusing unbounded validation"
        )
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise RuntimeError("repository must be an owner/name pair")
    owner, name = repository.split("/", 1)
    fetch = graphql_fetch or get_graphql_json
    query = """
    query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
      repository(owner: $owner, name: $name) {
        pullRequest(number: $number) {
          commits(first: 100, after: $cursor) {
            totalCount
            nodes {
              commit {
                oid
                message
                author { name email user { login } }
                committer { name email user { login } }
              }
            }
            pageInfo { hasNextPage endCursor }
          }
        }
      }
    }
    """
    cursor = None
    done = False

    def fetch_page(_page):
        nonlocal cursor, done
        if done:
            return []
        result = fetch(query, {
            "owner": owner,
            "name": name,
            "number": pr_number,
            "cursor": cursor,
        }, token)
        try:
            connection = result["data"]["repository"]["pullRequest"]["commits"]
            total_count = connection["totalCount"]
            nodes = connection["nodes"]
            page_info = connection["pageInfo"]
        except (KeyError, TypeError) as error:
            raise RuntimeError("GitHub GraphQL commit page is incomplete") from error
        if total_count != expected:
            raise RuntimeError(
                f"GraphQL commit total {total_count!r} does not match PR count {expected}"
            )
        if not isinstance(nodes, list) or not isinstance(page_info, dict):
            raise RuntimeError("GitHub GraphQL returned malformed commit pagination")
        has_next = page_info.get("hasNextPage")
        end_cursor = page_info.get("endCursor")
        if not isinstance(has_next, bool):
            raise RuntimeError("GitHub GraphQL returned invalid hasNextPage")
        if has_next and (not end_cursor or end_cursor == cursor):
            raise RuntimeError("GitHub GraphQL commit cursor did not advance")
        cursor = end_cursor
        if not has_next:
            done = True

        batch = []
        for node in nodes:
            commit = node.get("commit") if isinstance(node, dict) else None
            if not isinstance(commit, dict) or not commit.get("oid"):
                raise RuntimeError("GitHub GraphQL returned an invalid commit node")
            author = commit.get("author") or {}
            committer = commit.get("committer") or {}
            if not isinstance(author, dict) or not isinstance(committer, dict):
                raise RuntimeError("GitHub GraphQL returned invalid author metadata")
            author_user = author.get("user") or {}
            committer_user = committer.get("user") or {}
            if not isinstance(author_user, dict) or not isinstance(committer_user, dict):
                raise RuntimeError("GitHub GraphQL returned invalid linked-account metadata")
            author_login = author_user.get("login")
            committer_login = committer_user.get("login")
            batch.append({
                "sha": commit["oid"],
                "commit": {
                    "author": {"name": author.get("name"), "email": author.get("email")},
                    "committer": {
                        "name": committer.get("name"),
                        "email": committer.get("email"),
                    },
                    "message": commit.get("message") or "",
                },
                "author": ({
                    "login": author_login,
                    "type": "Bot" if author_login.endswith("[bot]") else "User",
                } if author_login else None),
                "committer": ({
                    "login": committer_login,
                    "type": "Bot" if committer_login.endswith("[bot]") else "User",
                } if committer_login else None),
            })
        return batch

    return collect_commits(pr, fetch_page)

def collect_commits(pr, fetch_page):
    if not isinstance(pr, dict):
        raise RuntimeError("GitHub API returned a non-object PR response")
    expected = pr.get("commits")
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        raise RuntimeError("GitHub API returned an invalid PR commit count")
    if expected > MAX_PR_COMMITS:
        raise RuntimeError(
            f"PR reports {expected} commits; safety limit is {MAX_PR_COMMITS}; "
            "refusing unbounded validation"
        )
    commits, page = [], 1
    while True:
        batch = fetch_page(page)
        if not isinstance(batch, list):
            raise RuntimeError("GitHub API returned a non-list commit response")
        if any(not isinstance(item, dict) or not item.get("sha") for item in batch):
            raise RuntimeError("GitHub API returned an invalid commit entry")
        commits.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    shas = [item["sha"] for item in commits]
    if len(shas) != len(set(shas)):
        raise RuntimeError("GitHub API returned duplicate commits; refusing incomplete validation")
    if len(commits) != expected:
        raise RuntimeError(
            f"incomplete commit coverage: PR reports {expected}, API returned {len(commits)}"
        )
    return commits


def self_test():
    def item(name, email, login, account_type, message="feat: test",
             committer_name="web-flow", committer_email="noreply@github.com",
             committer_login="web-flow"):
        return {
            "sha": "a" * 40,
            "commit": {
                "author": {"name": name, "email": email},
                "committer": {"name": committer_name, "email": committer_email},
                "message": message,
            },
            "author": {"login": login, "type": account_type} if login else None,
            "committer": {"login": committer_login, "type": "Bot"},
        }

    ordinary_pr = {"body": "", "user": {"login": "human"}, "head": {"ref": "feature/test"}}
    maintainer = item(NAME, EMAIL, "mojtaba-arvin", "User")
    assert not validate(ordinary_pr, [maintainer])
    assert validate(ordinary_pr, [item(NAME, "wrong@example.org", "mojtaba-arvin", "User")])

    # External human attribution survives product-like names and web-flow as
    # committer. The GitHub committer is not the Git author.
    for human_name in ("External Human", "Claude Dupont", "Copilot Lee", "Gemini Patel"):
        assert not validate(ordinary_pr, [
            item(human_name, "human@example.org", "human-account", "User")
        ])

    # Generic agent names and actual bot accounts are rejected.
    for name in ("AI Assistant", "Assistant", "AI Agent", "Generic Agent"):
        assert validate(ordinary_pr, [item(name, "agent@example.org", None, None)])
    assert validate(ordinary_pr, [
        item("Copilot", "bot@example.org", "copilot[bot]", "Bot")
    ])
    assert validate(ordinary_pr, [
        item("AI Assistant", "ai@example.org", "human-account", "User")
    ])

    # Human co-authors remain valid; bot and generic-agent trailers do not.
    human_trailer = "feat: test\nCo-authored-by: Claude Dupont <claude@example.org>"
    assert not validate(ordinary_pr, [
        item("Human", "h@example.org", "human-account", "User", human_trailer)
    ])
    for trailer in (
        "GitHub Actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>",
        "dependabot[bot] <49699333+dependabot[bot]@users.noreply.github.com>",
        "AI Assistant <ai@example.org>",
        "Assistant <assistant@example.org>",
        "dependabot[bot]",
        "GitHub Actions[bot]",
    ):
        assert validate(ordinary_pr, [
            item("Human", "h@example.org", "human-account", "User",
                 "feat: test\nCo-authored-by: " + trailer)
        ])

    maintainer_pr = dict(ordinary_pr, body=MARKER)
    assert not validate(maintainer_pr, [maintainer])
    assert validate(maintainer_pr, [
        item("Other Human", "human@example.org", "human-account", "User")
    ])

    # Only a Dependabot-authored Dependabot PR with canonical identity is
    # exempt. A label or a github-actions[bot] identity never grants exemption.
    dependabot_pr = {
        "body": "",
        "user": {"login": DEPENDABOT_LOGIN},
        "head": {"ref": "dependabot/pip/example-1.2.3"},
    }
    assert not validate(dependabot_pr, [
        item(DEPENDABOT_LOGIN, DEPENDABOT_EMAIL, DEPENDABOT_LOGIN, "Bot")
    ])
    labeled_pr = dict(ordinary_pr, labels=[{"name": "allow-automation-commits"}])
    assert validate(labeled_pr, [
        item("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com",
             "github-actions[bot]", "Bot")
    ])
    assert validate(ordinary_pr, [
        item(DEPENDABOT_LOGIN, DEPENDABOT_EMAIL, DEPENDABOT_LOGIN, "Bot")
    ])

    # The committer identity does not replace the human author identity.
    assert not validate(ordinary_pr, [
        item("External Human", "human@example.org", "human-account", "User",
             committer_name="github-actions[bot]",
             committer_email="41898282+github-actions[bot]@users.noreply.github.com",
             committer_login="github-actions[bot]")
    ])

    def page_fixture(count):
        return [{"sha": f"{i:040x}", "commit": {}} for i in range(count)]
    graphql_nodes = []
    for index in range(321):
        graphql_nodes.append({
            "commit": {
                "oid": f"{index:040x}",
                "message": "feat: identity pagination fixture",
                "author": {
                    "name": NAME,
                    "email": EMAIL,
                    "user": {"login": "mojtaba-arvin"},
                },
                "committer": {
                    "name": "web-flow",
                    "email": "noreply@github.com",
                    "user": {"login": "web-flow"},
                },
            },
        })
    graphql_cursors = []
    def graphql_page(_query, variables, _token):
        cursor = variables.get("cursor")
        graphql_cursors.append(cursor)
        start = int(cursor or 0)
        batch = graphql_nodes[start:start + 100]
        end = start + len(batch)
        has_next = end < len(graphql_nodes)
        return {
            "data": {
                "repository": {
                    "pullRequest": {
                        "commits": {
                            "totalCount": 321,
                            "nodes": batch,
                            "pageInfo": {
                                "hasNextPage": has_next,
                                "endCursor": str(end) if has_next else None,
                            },
                        },
                    },
                },
            },
        }
    graphql_commits = collect_graphql_commits(
        {"commits": 321}, "owner/repo", 7, "test-token", graphql_page
    )
    assert len(graphql_commits) == 321
    assert len(graphql_cursors) == 4
    assert graphql_cursors == [None, "100", "200", "300"]
    assert not validate(ordinary_pr, graphql_commits)

    def stalled_graphql_page(_query, variables, _token):
        return {
            "data": {
                "repository": {
                    "pullRequest": {
                        "commits": {
                            "totalCount": 321,
                            "nodes": graphql_nodes[:100],
                            "pageInfo": {"hasNextPage": True, "endCursor": variables.get("cursor")},
                        },
                    },
                },
            },
        }
    try:
        collect_graphql_commits(
            {"commits": 321}, "owner/repo", 7, "test-token", stalled_graphql_page
        )
        raise AssertionError("a non-advancing GraphQL cursor must fail closed")
    except RuntimeError as exc:
        assert "cursor did not advance" in str(exc)

    def incomplete_graphql_page(_query, _variables, _token):
        return {
            "data": {
                "repository": {
                    "pullRequest": {
                        "commits": {
                            "totalCount": 321,
                            "nodes": graphql_nodes[:100],
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                        },
                    },
                },
            },
        }
    try:
        collect_graphql_commits(
            {"commits": 321}, "owner/repo", 7, "test-token", incomplete_graphql_page
        )
        raise AssertionError("an incomplete GraphQL history must fail closed")
    except RuntimeError as exc:
        assert "incomplete commit coverage" in str(exc)
    complete = page_fixture(321)
    assert len(collect_commits(
        {"commits": 321},
        lambda page: complete[(page - 1) * 100:page * 100],
    )) == 321
    for pr, fetch, expected_error in (
        ({"commits": 10001}, lambda page: [], "safety limit"),
        ({"commits": 101}, lambda page: page_fixture(100) if page == 1 else [],
         "incomplete commit coverage"),
        ({"commits": 1}, lambda page: {"not": "a list"}, "non-list commit response"),
        ({"commits": 2}, lambda page: page_fixture(1) * 2, "duplicate commits"),
        ([], lambda page: [], "non-object PR"),
    ):
        try:
            collect_commits(pr, fetch)
            raise AssertionError("invalid commit pagination fixture must fail closed")
        except RuntimeError as exc:
            assert expected_error in str(exc)

    for bad_url in (
        "http://api.github.com/repos/owner/repo/pulls/1",
        "https://evil.example/repos/owner/repo/pulls/1",
        "https://api.github.com.evil.example/repos/owner/repo/pulls/1",
        "https://api.github.com/repos/other/repo/pulls/1",
    ):
        try:
            validate_api_url(bad_url, "owner/repo")
            raise AssertionError("unsafe API URL must be rejected")
        except RuntimeError:
            pass
    validate_api_url("https://api.github.com/repos/owner/repo/pulls/1", "owner/repo")
    print("PASS: commit identity policy self-tests")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", default=os.getenv("GITHUB_REPOSITORY"))
    parser.add_argument("--pr-number", type=int, default=int(os.getenv("PR_NUMBER", "0")))
    parser.add_argument("--token", default=os.getenv("GITHUB_TOKEN"))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not (args.repository and args.pr_number and args.token):
        parser.error("--repository, --pr-number and --token are required")
    if args.pr_number < 1:
        parser.error("--pr-number must be positive")

    base = "https://api.github.com/repos/" + args.repository
    pr = get_json(
        base + "/pulls/" + str(args.pr_number), args.token, args.repository
    )
    if not isinstance(pr, dict):
        raise RuntimeError("GitHub API returned a non-object PR response")
    commits = collect_graphql_commits(
        pr, args.repository, args.pr_number, args.token
    )
    errors = validate(pr, commits)
    print(f"Checked {len(commits)} commits in {args.repository}#{args.pr_number}")
    if errors:
        print("\n".join("ERROR: " + error for error in errors))
        return 1
    print("PASS: no prohibited AI/agent/bot authors or co-author trailers")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (http.client.HTTPException, OSError, TimeoutError, ValueError, RuntimeError) as error:
        print(f"ERROR: identity validation incomplete: {error}", file=sys.stderr)
        sys.exit(2)
