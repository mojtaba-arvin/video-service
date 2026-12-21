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
MAX_PR_COMMITS = 250
MAX_GRAPHQL_COMMITS = 10000
MAX_AUTHOR_LOOKUPS = 250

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

# Dependabot and the exact Gateway update-branch merge are the only automation
# exceptions. A per-PR label is necessary for the Gateway path, never sufficient.
DEPENDABOT_LOGIN = "dependabot[bot]"
DEPENDABOT_EMAIL = "49699333+dependabot[bot]@users.noreply.github.com"
GATEWAY_AUTOMATION_LOGIN = "mojtaba-repository-automation[bot]"
GATEWAY_AUTOMATION_EMAIL = "365439602+mojtaba-repository-automation[bot]@users.noreply.github.com"
GATEWAY_AUTOMATION_ACCOUNT_ID = 365439602
AUTO_LOGINS = {"mojtaba-repository-automation[bot]"}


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


def is_gateway_update_merge(pr, item, name, email, login, account_type):
    """Allow only the explicitly labelled Gateway base-into-head merge commit."""
    user = pr.get("user") or {}
    head = pr.get("head") or {}
    base = pr.get("base") or {}
    commit = item.get("commit") or {}
    author = item.get("author") or {}
    parents = item.get("parents")
    labels = pr.get("labels")
    if not isinstance(labels, list):
        return False
    label_names = set()
    for label in labels:
        if not isinstance(label, dict) or not isinstance(label.get("name"), str):
            return False
        label_names.add(label["name"].casefold())
    expected_message = "Merge branch '{}' into {}".format(
        base.get("ref", ""), head.get("ref", "")
    )
    return (
        user.get("login") == "mojtaba-arvin"
        and bool(head.get("ref"))
        and bool(base.get("ref"))
        and "allow-automation-commits" in label_names
        and login in AUTO_LOGINS
        and login == GATEWAY_AUTOMATION_LOGIN
        and author.get("id") == GATEWAY_AUTOMATION_ACCOUNT_ID
        and account_type == "Bot"
        and name == GATEWAY_AUTOMATION_LOGIN
        and email.casefold() == GATEWAY_AUTOMATION_EMAIL.casefold()
        and isinstance(parents, list)
        and len(parents) == 2
        and commit.get("message", "").splitlines()[:1] == [expected_message]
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
            if not (
                is_approved_automation(pr, name, email, login, account_type)
                or is_gateway_update_merge(pr, item, name, email, login, account_type)
            ): 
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


def collect_commits(pr, fetch_page):
    if not isinstance(pr, dict):
        raise RuntimeError("GitHub API returned a non-object PR response")
    expected = pr.get("commits")
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        raise RuntimeError("GitHub API returned an invalid PR commit count")
    if expected > MAX_PR_COMMITS:
        raise RuntimeError(
            f"PR reports {expected} commits; GitHub's pull-request commits endpoint "
            f"is capped at {MAX_PR_COMMITS}; refusing incomplete validation"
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


GRAPHQL_COMMIT_QUERY = """
query PullRequestCommitIdentity($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      body
      headRefName
      baseRefName
      author { login __typename }
      labels(first: 100) {
        totalCount
        pageInfo { hasNextPage endCursor }
        nodes { name }
      }
      commits(first: 100, after: $cursor) {
        totalCount
        pageInfo { hasNextPage endCursor }
        nodes {
          commit {
            oid
            message
            parents(first: 3) { totalCount }
            author { name email user { login __typename } }
            committer { name email user { login __typename } }
          }
        }
      }
    }
  }
}
"""


def get_graphql_json(token, query, variables):
    connection = http.client.HTTPSConnection(API_HOST, timeout=30)
    try:
        body = json.dumps({
            "query": query,
            "variables": variables,
        }).encode("utf-8")
        connection.request("POST", "/graphql", body=body, headers={
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "commit-identity-policy-check",
        })
        response = connection.getresponse()
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(
                "GitHub GraphQL API HTTP {}: {}".format(
                    response.status, response.reason
                )
            )
        payload = response.read(2_097_153)
        if len(payload) > 2_097_152:
            raise RuntimeError("GitHub GraphQL response exceeded the 2 MiB safety limit")
        decoded = json.loads(payload.decode("utf-8"))
        if decoded.get("errors"):
            raise RuntimeError("GitHub GraphQL returned errors: {}".format(
                decoded["errors"]
            ))
        data = decoded.get("data")
        if not isinstance(data, dict):
            raise RuntimeError("GitHub GraphQL returned no data object")
        return data
    finally:
        connection.close()


def _graphql_user(user):
    if not isinstance(user, dict) or not user.get("login"):
        return None
    return {
        "login": user.get("login"),
        "type": "Bot" if user.get("__typename") == "Bot" else "User",
    }


def _graphql_commit_item(node):
    if not isinstance(node, dict) or not isinstance(node.get("commit"), dict):
        raise RuntimeError("GitHub GraphQL returned an invalid commit node")
    commit = node["commit"]
    author = commit.get("author") or {}
    committer = commit.get("committer") or {}
    if not isinstance(author, dict) or not isinstance(committer, dict):
        raise RuntimeError("GitHub GraphQL returned invalid commit identity metadata")
    return {
        "sha": commit.get("oid"),
        "commit": {
            "author": {
                "name": author.get("name") or "",
                "email": author.get("email") or "",
            },
            "committer": {
                "name": committer.get("name") or "",
                "email": committer.get("email") or "",
            },
            "message": commit.get("message") or "",
            "parents_count": (commit.get("parents") or {}).get("totalCount"),
        },
        "parents": [{} for _ in range((commit.get("parents") or {}).get("totalCount", 0))],
        "author": _graphql_user(author.get("user")),
        "committer": _graphql_user(committer.get("user")),
    }


def get_user_json(login, token):
    """Resolve the REST account type; GraphQL GitActor.user is only a User."""
    if not isinstance(login, str) or not re.fullmatch(
            r"[A-Za-z0-9-]+(?:\[bot\])?", login):
        raise RuntimeError("GitHub GraphQL returned an invalid author login")
    connection = http.client.HTTPSConnection(API_HOST, timeout=30)
    try:
        path = "/users/" + urllib.parse.quote(login, safe="")
        connection.request("GET", path, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "commit-identity-policy-check",
        })
        response = connection.getresponse()
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(
                "GitHub REST user lookup HTTP {}: {}".format(
                    response.status, response.reason
                )
            )
        payload = response.read(2_097_153)
        if len(payload) > 2_097_152:
            raise RuntimeError("GitHub REST user response exceeded the 2 MiB safety limit")
        user = json.loads(payload.decode("utf-8"))
        if (
                not isinstance(user, dict)
                or user.get("login") != login
                or user.get("type") not in ("User", "Bot")
                or not isinstance(user.get("id"), int)
                or isinstance(user.get("id"), bool)
                or user.get("id") < 1):
            raise RuntimeError("GitHub REST user lookup returned incomplete account metadata")
        return user
    finally:
        connection.close()


def hydrate_graphql_author_types(commits, fetch_user):
    """Restore authoritative REST account types for GraphQL commit authors."""
    logins = sorted({
        item.get("author", {}).get("login")
        for item in commits
        if isinstance(item, dict)
        and isinstance(item.get("author"), dict)
        and item["author"].get("login")
    })
    if len(logins) > MAX_AUTHOR_LOOKUPS:
        raise RuntimeError(
            "PR has {} unique commit authors; refusing more than {} REST account lookups".format(
                len(logins), MAX_AUTHOR_LOOKUPS
            )
        )
    account_metadata = {}
    for login in logins:
        user = fetch_user(login)
        if (
                not isinstance(user, dict)
                or user.get("login") != login
                or user.get("type") not in ("User", "Bot")
                or not isinstance(user.get("id"), int)
                or isinstance(user.get("id"), bool)
                or user.get("id") < 1):
            raise RuntimeError(
                "GitHub REST user lookup returned invalid account metadata for {}".format(login)
            )
        account_metadata[login] = {"type": user["type"], "id": user["id"]}
    for item in commits:
        author = item.get("author") if isinstance(item, dict) else None
        if isinstance(author, dict) and author.get("login") in account_metadata:
            metadata = account_metadata[author["login"]]
            author["type"] = metadata["type"]
            author["id"] = metadata["id"]
    return commits


def collect_graphql_pages(fetch_page):
    """Collect all PR commits through GraphQL's cursor-paginated connection."""
    commits = []
    cursor = None
    expected = None
    pull_request = None
    page_count = 0
    while True:
        response = fetch_page(cursor)
        if not isinstance(response, dict):
            raise RuntimeError("GitHub GraphQL returned an invalid page")
        pr = response.get("pull_request")
        connection = response.get("connection")
        if not isinstance(pr, dict) or not isinstance(connection, dict):
            raise RuntimeError("GitHub GraphQL returned incomplete pull-request data")
        if pull_request is None:
            pull_request = pr
        total = connection.get("totalCount")
        if (
                not isinstance(total, int) or isinstance(total, bool)
                or total < 1 or total > MAX_GRAPHQL_COMMITS):
            raise RuntimeError("GitHub GraphQL returned an invalid or excessive commit count")
        if expected is None:
            expected = total
        elif total != expected:
            raise RuntimeError("GitHub GraphQL commit count changed during pagination")
        nodes = connection.get("nodes")
        page_info = connection.get("pageInfo")
        if not isinstance(nodes, list) or not isinstance(page_info, dict):
            raise RuntimeError("GitHub GraphQL returned invalid commit pagination")
        if not nodes:
            raise RuntimeError("GitHub GraphQL returned an empty commit page")
        commits.extend(_graphql_commit_item(node) for node in nodes)
        if len(commits) > expected:
            raise RuntimeError("GitHub GraphQL returned more commits than reported")
        page_count += 1
        if page_count > (MAX_GRAPHQL_COMMITS // 100) + 1:
            raise RuntimeError("GitHub GraphQL commit pagination exceeded its safety bound")
        if not page_info.get("hasNextPage"):
            break
        next_cursor = page_info.get("endCursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
            raise RuntimeError("GitHub GraphQL returned an invalid pagination cursor")
        cursor = next_cursor
    shas = [item.get("sha") for item in commits]
    if len(commits) != expected or any(not sha for sha in shas):
        raise RuntimeError(
            "incomplete GraphQL commit coverage: expected {}, received {}".format(
                expected, len(commits)
            )
        )
    if len(shas) != len(set(shas)):
        raise RuntimeError("GitHub GraphQL returned duplicate commits")
    author = pull_request.get("author") or {}
    author_login = author.get("login")
    head_ref = pull_request.get("headRefName")
    base_ref = pull_request.get("baseRefName")
    if not author_login or not head_ref or not base_ref:
        raise RuntimeError("GitHub GraphQL returned incomplete PR attribution")
    if (
            author.get("__typename") == "Bot"
            and not author_login.casefold().endswith("[bot]")):
        author_login += "[bot]"
    label_connection = pull_request.get("labels")
    if not isinstance(label_connection, dict):
        raise RuntimeError("GitHub GraphQL returned incomplete PR labels")
    label_total = label_connection.get("totalCount")
    label_nodes = label_connection.get("nodes")
    label_page_info = label_connection.get("pageInfo")
    if (
            not isinstance(label_total, int) or isinstance(label_total, bool)
            or label_total < 0 or label_total > 100
            or not isinstance(label_nodes, list)
            or len(label_nodes) != label_total
            or not isinstance(label_page_info, dict)
            or label_page_info.get("hasNextPage") is not False):
        raise RuntimeError("incomplete PR label coverage")
    labels = []
    for node in label_nodes:
        if not isinstance(node, dict) or not isinstance(node.get("name"), str) or not node["name"].strip():
            raise RuntimeError("GitHub GraphQL returned invalid PR label metadata")
        labels.append({"name": node["name"]})
    normalized_pr = {
        "body": pull_request.get("body") or "",
        "user": {"login": author_login},
        "head": {"ref": head_ref},
        "base": {"ref": base_ref},
        "labels": labels,
    }
    return normalized_pr, commits


def self_test():
    def item(name, email, login, account_type, message="feat: test",
             committer_name="web-flow", committer_email="noreply@github.com",
             committer_login="web-flow", author_id=None):
        author = {"login": login, "type": account_type} if login else None
        if isinstance(author, dict) and author_id is not None:
            author["id"] = author_id
        return {
            "sha": "a" * 40,
            "commit": {
                "author": {"name": name, "email": email},
                "committer": {"name": committer_name, "email": committer_email},
                "message": message,
            },
            "author": author,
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

    # Gateway may author only its exact two-parent base-into-head update merge.
    gateway_pr = dict(
        ordinary_pr,
        user={"login": "mojtaba-arvin"},
        head={"ref": "feature/gateway-update"},
        base={"ref": "develop"},
        labels=[{"name": "allow-automation-commits"}],
    )
    gateway_merge = item(
        GATEWAY_AUTOMATION_LOGIN,
        GATEWAY_AUTOMATION_EMAIL,
        GATEWAY_AUTOMATION_LOGIN,
        "Bot",
        "Merge branch 'develop' into feature/gateway-update",
        author_id=GATEWAY_AUTOMATION_ACCOUNT_ID,
    )
    gateway_merge["parents"] = [{"sha": "1"}, {"sha": "2"}]
    assert AUTO_LOGINS == {GATEWAY_AUTOMATION_LOGIN}
    assert not validate(gateway_pr, [gateway_merge])
    assert validate(dict(gateway_pr, labels=[]), [gateway_merge])
    assert validate(dict(gateway_pr, labels=[{"name": "unrelated-label"}]), [gateway_merge])
    wrong_gateway_identity = dict(gateway_merge)
    wrong_gateway_identity["author"] = dict(gateway_merge["author"], id=1)
    assert validate(gateway_pr, [wrong_gateway_identity])
    wrong_gateway_identity = dict(gateway_merge)
    wrong_gateway_identity["author"] = dict(gateway_merge["author"], login="other[bot]")
    assert validate(gateway_pr, [wrong_gateway_identity])
    wrong_gateway_identity = dict(gateway_merge)
    wrong_gateway_identity["author"] = dict(gateway_merge["author"], type="User")
    assert validate(gateway_pr, [wrong_gateway_identity])
    wrong_gateway_identity = dict(gateway_merge)
    wrong_gateway_identity["commit"] = dict(gateway_merge["commit"])
    wrong_gateway_identity["commit"]["author"] = {
        "name": GATEWAY_AUTOMATION_LOGIN,
        "email": "wrong@example.org",
    }
    assert validate(gateway_pr, [wrong_gateway_identity])
    wrong_gateway_merge = dict(gateway_merge)
    wrong_gateway_merge["parents"] = [{"sha": "1"}]
    assert validate(gateway_pr, [wrong_gateway_merge])
    wrong_gateway_merge = dict(gateway_merge)
    wrong_gateway_merge["commit"] = dict(gateway_merge["commit"])
    wrong_gateway_merge["commit"]["message"] = (
        "Merge branch 'other' into feature/gateway-update"
    )
    assert validate(gateway_pr, [wrong_gateway_merge])
    assert validate(ordinary_pr, [gateway_merge])

    # The committer identity does not replace the human author identity.
    assert not validate(ordinary_pr, [
        item("External Human", "human@example.org", "human-account", "User",
             committer_name="github-actions[bot]",
             committer_email="41898282+github-actions[bot]@users.noreply.github.com",
             committer_login="github-actions[bot]")
    ])

    def page_fixture(count):
        return [{"sha": f"{i:040x}", "commit": {}} for i in range(count)]
    complete = page_fixture(250)
    assert len(collect_commits(
        {"commits": 250},
        lambda page: complete[(page - 1) * 100:page * 100],
    )) == 250
    for pr, fetch, expected_error in (
        ({"commits": 251}, lambda page: [], "capped"),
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

    # GraphQL pagination covers pull requests beyond REST's 250-commit cap.
    graph_commits = []
    for index in range(251):
        graph_commits.append({
            "commit": {
                "oid": "{:040x}".format(index + 1),
                "message": "feat: graph page",
                "author": {
                    "name": "External Human",
                    "email": "human@example.org",
                    "user": {"login": "human-account", "__typename": "User"},
                },
                "committer": {
                    "name": "web-flow",
                    "email": "noreply@github.com",
                    "user": {"login": "web-flow", "__typename": "Bot"},
                },
            }
        })

    def graphql_fixture(cursor):
        start = int(cursor) if cursor else 0
        batch = graph_commits[start:start + 100]
        end = start + len(batch)
        return {
            "pull_request": {
                "body": "",
                "author": {"login": "human"},
                "headRefName": "feature/large-pr",
                "baseRefName": "develop",
                "labels": {
                    "totalCount": 1,
                    "nodes": [{"name": "allow-automation-commits"}],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                },
            },
            "connection": {
                "totalCount": len(graph_commits),
                "nodes": batch,
                "pageInfo": {
                    "hasNextPage": end < len(graph_commits),
                    "endCursor": str(end),
                },
            },
        }

    graph_pr, graph_result = collect_graphql_pages(graphql_fixture)
    assert graph_pr["labels"] == [{"name": "allow-automation-commits"}]
    assert len(graph_result) == 251
    hydrate_graphql_author_types(
        graph_result,
        lambda login: {"login": login, "type": "User", "id": 123},
    )
    assert not validate(graph_pr, graph_result)

    # GitActor.user exposes User even for automation accounts. REST user
    # metadata must restore Bot identity before the Dependabot exception runs.
    bot_pr, bot_commits = collect_graphql_pages(lambda cursor: {
        "pull_request": {
            "body": "",
            "author": {"login": "dependabot", "__typename": "Bot"},
            "headRefName": "dependabot/pip/example-1.2.3",
            "baseRefName": "develop",
            "labels": {
                "totalCount": 0,
                "nodes": [],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            },
        },
        "connection": {
            "totalCount": 1,
            "nodes": [{
                "commit": {
                    "oid": "b" * 40,
                    "message": "chore: update dependency",
                    "author": {
                        "name": DEPENDABOT_LOGIN,
                        "email": DEPENDABOT_EMAIL,
                        "user": {"login": DEPENDABOT_LOGIN, "__typename": "User"},
                    },
                    "committer": {
                        "name": "web-flow",
                        "email": "noreply@github.com",
                        "user": {"login": "web-flow", "__typename": "User"},
                    },
                }
            }],
            "pageInfo": {"hasNextPage": False, "endCursor": None},
        },
    })
    assert bot_pr["user"]["login"] == DEPENDABOT_LOGIN
    assert bot_commits[0]["author"]["type"] == "User"
    hydrate_graphql_author_types(
        bot_commits,
        lambda login: {"login": login, "type": "Bot", "id": 999},
    )
    assert bot_commits[0]["author"]["type"] == "Bot"
    assert not validate(bot_pr, bot_commits)
    try:
        collect_graphql_pages(lambda cursor: {
            "pull_request": {
                "body": "", "author": {"login": "human"},
                "headRefName": "feature/large-pr",
                "baseRefName": "develop",
                "labels": {
                    "totalCount": 0,
                    "nodes": [],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                },
            },
            "connection": {
                "totalCount": 251,
                "nodes": graph_commits[:100],
                "pageInfo": {"hasNextPage": True, "endCursor": cursor},
            },
        })
        raise AssertionError("repeated GraphQL cursor must fail closed")
    except RuntimeError as exc:
        assert "pagination cursor" in str(exc)

    try:
        collect_graphql_pages(lambda cursor: {
            "pull_request": {
                "body": "",
                "author": {"login": "human"},
                "headRefName": "feature/large-pr",
                "baseRefName": "develop",
                "labels": {
                    "totalCount": 1,
                    "nodes": [],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                },
            },
            "connection": {
                "totalCount": 1,
                "nodes": [graph_commits[0]],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            },
        })
        raise AssertionError("incomplete PR label coverage must fail closed")
    except RuntimeError as exc:
        assert "PR label coverage" in str(exc)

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

    owner, repository_name = args.repository.split("/", 1)

    def fetch_graphql_page(cursor):
        data = get_graphql_json(
            args.token,
            GRAPHQL_COMMIT_QUERY,
            {
                "owner": owner,
                "name": repository_name,
                "number": args.pr_number,
                "cursor": cursor,
            },
        )
        repository_data = data.get("repository")
        if not isinstance(repository_data, dict):
            raise RuntimeError("GitHub GraphQL repository was not found")
        pull_request = repository_data.get("pullRequest")
        if not isinstance(pull_request, dict):
            raise RuntimeError("GitHub GraphQL pull request was not found")
        return {
            "pull_request": pull_request,
            "connection": pull_request.get("commits"),
        }

    pr, commits = collect_graphql_pages(fetch_graphql_page)
    hydrate_graphql_author_types(
        commits, lambda login: get_user_json(login, args.token)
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
