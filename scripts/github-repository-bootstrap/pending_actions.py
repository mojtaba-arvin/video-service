#!/usr/bin/env python3
"""Build and publish a compact pending-work index in one labeled GitHub Issue."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any

API = "https://api.github.com"
STATE_LABEL = "bootstrap:state"
STATE_ISSUE_TITLE = "chore: bootstrap pending-work state"
STATE_MARKER = "<!-- bootstrap-pending-work-state:v2 -->"
STALE_AFTER_DAYS = 14
MAX_PAGES = 5
MAX_BODY_BYTES = 60_000
ISSUE_BRANCH = re.compile(r"(?:^|/)issue-([1-9][0-9]*)-")
SCHEMA_VERSION = 2
TRACKING_ONLY_MARKER = "<!-- bootstrap-tracking-only-coordinator:v1 -->"


def canonical_issue_branch(issue_number: int) -> str:
    """Return the one stable execution ref for an Issue, independent of title or agent."""
    if type(issue_number) is not int or issue_number < 1:
        raise ValueError("Issue number must be a positive integer")
    return f"work/issue-{issue_number}-execution"


REPO_QUERY = """
query($owner:String!, $name:String!) {
  repository(owner:$owner, name:$name) { nameWithOwner }
}
"""
PR_QUERY = """
query($owner:String!, $name:String!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    pullRequests(states:OPEN, first:100, after:$cursor, orderBy:{field:UPDATED_AT,direction:DESC}) {
      nodes {
        number headRefName headRefOid updatedAt
        closingIssuesReferences(first:20) { nodes { number } }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
ISSUE_QUERY = """
query($owner:String!, $name:String!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    issues(states:[OPEN,CLOSED], first:100, after:$cursor,
      orderBy:{field:UPDATED_AT,direction:DESC}) {
      nodes {
        number title body state updatedAt
        assignees(first:20) { nodes { login } }
        labels(first:20) { nodes { name } }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
REF_QUERY = """
query($owner:String!, $name:String!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    refs(refPrefix:"refs/heads/", first:100, after:$cursor) {
      nodes { name target { ... on Commit { oid committedDate } } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""


class SnapshotError(RuntimeError):
    """Raised when a source read or publication cannot be verified."""


class GitHubHTTPError(SnapshotError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def request_json(method: str, url: str, token: str, payload: dict[str, Any] | None = None) -> Any:
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    request = urllib.request.Request(
        url, data=body, method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-repository-bootstrap-pending-actions",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        message = f"GitHub API returned HTTP {exc.code}: {detail[:1000]}"
        raise GitHubHTTPError(exc.code, message) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise SnapshotError(f"GitHub API request failed: {method} {url}: {exc}") from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotError(f"GitHub API returned invalid JSON: {method} {url}") from exc


def graphql(token: str, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    result = request_json("POST", f"{API}/graphql", token, {"query": query, "variables": variables})
    if not isinstance(result, dict):
        raise SnapshotError("GraphQL returned a non-object response")
    if result.get("errors"):
        detail = json.dumps(result["errors"], sort_keys=True)
        raise SnapshotError("GraphQL returned errors: " + detail)
    data = result.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("repository"), dict):
        raise SnapshotError("GraphQL response omitted repository data")
    return data["repository"]


def collect_connection(
    token: str, query: str, owner: str, name: str, key: str
) -> tuple[list[dict[str, Any]], bool]:
    nodes: list[dict[str, Any]] = []
    cursor: str | None = None
    complete = True
    for _page in range(MAX_PAGES):
        repo = graphql(token, query, {"owner": owner, "name": name, "cursor": cursor})
        connection = repo.get(key)
        if not isinstance(connection, dict) or not isinstance(connection.get("nodes"), list):
            raise SnapshotError(f"GraphQL response omitted {key} connection")
        nodes.extend(node for node in connection["nodes"] if isinstance(node, dict))
        info = connection.get("pageInfo")
        if not isinstance(info, dict) or type(info.get("hasNextPage")) is not bool:
            raise SnapshotError(f"{key} pagination metadata is malformed")
        if not info["hasNextPage"]:
            break
        cursor = info.get("endCursor")
        if not isinstance(cursor, str) or not cursor:
            raise SnapshotError(f"{key} pagination omitted endCursor")
    else:
        complete = False
    return nodes, complete


def build_snapshot(
    repository: str,
    repo_data: dict[str, Any],
    pull_requests: list[dict[str, Any]],
    issues: list[dict[str, Any]],
    refs: list[dict[str, Any]],
    coverage: dict[str, bool],
    *,
    generated_at: str,
) -> dict[str, Any]:
    if repo_data.get("nameWithOwner", repository).casefold() != repository.casefold():
        raise SnapshotError("Repository identity does not match the requested target")

    try:
        reference_time = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise SnapshotError("Snapshot generation time must be an ISO-8601 timestamp") from exc
    if reference_time.tzinfo is None or reference_time.utcoffset() is None:
        raise SnapshotError("Snapshot generation time must include a timezone")

    tracking_only_issue_numbers = {
        issue.get("number") for issue in issues
        if isinstance(issue.get("number"), int)
        and TRACKING_ONLY_MARKER in (issue.get("body") or "")
    }
    branch_by_issue: dict[int, list[dict[str, Any]]] = {}
    unlinked_branches: list[dict[str, Any]] = []
    for ref in refs:
        branch = ref.get("name")
        match = ISSUE_BRANCH.search(branch) if isinstance(branch, str) else None
        oid = ((ref.get("target") or {}).get("oid"))
        issue_number = int(match.group(1)) if match else None
        branch_record = {
            "name": branch,
            "sha": oid,
            "last_activity_at": (ref.get("target") or {}).get("committedDate"),
        }
        if match and isinstance(oid, str) and issue_number in tracking_only_issue_numbers:
            unlinked_branches.append(branch_record)
        elif match and isinstance(oid, str):
            branch_by_issue.setdefault(issue_number, []).append(branch_record)

    linked_by_issue: dict[int, list[int]] = {}
    normalized_prs = []
    for pr in pull_requests:
        number = pr.get("number")
        branch = pr.get("headRefName")
        head_sha = pr.get("headRefOid")
        if (
            not isinstance(number, int)
            or not isinstance(branch, str)
            or not isinstance(head_sha, str)
        ):
            raise SnapshotError("An open PR is missing its number, head branch, or head SHA")
        closing_links = {
            item["number"]
            for item in ((pr.get("closingIssuesReferences") or {}).get("nodes") or [])
            if isinstance(item, dict) and isinstance(item.get("number"), int)
        }
        branch_match = ISSUE_BRANCH.search(branch)
        branch_issue = int(branch_match.group(1)) if branch_match else None
        if branch_issue in tracking_only_issue_numbers:
            branch_issue = None
        linked = sorted(closing_links | ({branch_issue} if branch_issue is not None else set()))
        updated_at = pr.get("updatedAt")
        if not isinstance(updated_at, str):
            raise SnapshotError("An open PR is missing its updatedAt timestamp")
        for issue_number in linked:
            linked_by_issue.setdefault(issue_number, []).append(number)
        normalized_prs.append({
            "number": number,
            "branch": branch,
            "head_sha": head_sha,
            "updated_at": updated_at,
            "linked_issues": linked,
            "link_conflict": (
                branch_issue is not None
                and bool(closing_links)
                and branch_issue not in closing_links
            ),
        })

    active_issues = []
    for issue in issues:
        number = issue.get("number")
        if not isinstance(number, int):
            continue
        labels = {
            item.get("name") for item in ((issue.get("labels") or {}).get("nodes") or [])
            if isinstance(item, dict)
        }
        if STATE_LABEL in labels or STATE_MARKER in (issue.get("body") or ""):
            continue
        assignees = [
            item.get("login") for item in ((issue.get("assignees") or {}).get("nodes") or [])
            if isinstance(item, dict) and isinstance(item.get("login"), str)
        ]
        branches = sorted(branch_by_issue.get(number, []), key=lambda item: item["name"])
        pull_numbers = sorted(linked_by_issue.get(number, []))
        issue_prs = [pr for pr in normalized_prs if number in pr["linked_issues"]]
        has_execution_artifact = bool(branches or pull_numbers)
        issue_state = str(issue.get("state", "OPEN")).upper()
        if issue_state == "CLOSED" and not has_execution_artifact:
            continue
        if assignees or has_execution_artifact:
            activity = [
                value for value in (
                    [item.get("last_activity_at") for item in branches]
                    + [
                        pr.get("updated_at")
                        for pr in normalized_prs
                        if pr.get("number") in pull_numbers
                    ]
                )
                if isinstance(value, str)
            ]
            parsed_activity = []
            for value in activity:
                try:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                    parsed_activity.append(parsed)
            latest_activity = max(parsed_activity) if parsed_activity else None
            age_seconds = (
                (reference_time - latest_activity).total_seconds()
                if latest_activity is not None else None
            )
            coverage_complete = all(coverage.values())
            if issue_state == "CLOSED" and has_execution_artifact:
                status = "orphaned"
            elif not coverage_complete or (age_seconds is not None and age_seconds < 0):
                status = "unknown"
            elif age_seconds is not None and age_seconds <= STALE_AFTER_DAYS * 86400:
                status = "active"
            elif has_execution_artifact and age_seconds is not None:
                status = "stale"
            else:
                status = "unknown"

            execution_branches = {item["name"] for item in branches}
            execution_branches.update(pr["branch"] for pr in issue_prs)
            has_conflicting_link = any(pr["link_conflict"] for pr in issue_prs)
            if not coverage_complete:
                relationship_status = "unknown"
            elif has_conflicting_link or len(execution_branches) > 1 or len(issue_prs) > 1:
                relationship_status = "ambiguous"
            elif execution_branches or issue_prs:
                relationship_status = "matched"
            else:
                relationship_status = "unmatched"

            if not coverage_complete:
                claim_status = "unknown"
            elif relationship_status == "ambiguous":
                claim_status = "ambiguous"
            elif has_execution_artifact:
                claim_status = "claimed"
            else:
                claim_status = "unclaimed"

            active_issues.append({
                "number": number,
                "task_identity": f"{repository.casefold()}#issue-{number}",
                "claim_branch": canonical_issue_branch(number),
                "claim_status": claim_status,
                "status": status,
                "relationship_status": relationship_status,
                "last_activity_at": (
                    latest_activity.isoformat().replace("+00:00", "Z")
                    if latest_activity else None
                ),
                "branches": branches,
                "pull_requests": pull_numbers,
            })

    normalized_prs.sort(key=lambda item: item["number"])
    active_issues.sort(key=lambda item: item["number"])
    required_coverage = {"pull_requests", "issues", "branches"}
    if (
        set(coverage) != required_coverage
        or any(type(coverage[key]) is not bool for key in required_coverage)
    ):
        raise SnapshotError("Collection coverage is incomplete or malformed")
    return {
        "schema_version": SCHEMA_VERSION,
        "repository": repository,
        "generated_at": generated_at,
        "coverage": {key: coverage[key] for key in sorted(coverage)},
        "open_pull_requests": normalized_prs,
        "active_issues": active_issues,
        "unlinked_branches": sorted(unlinked_branches, key=lambda item: item["name"]),
    }


def collect_current_state(
    repository: str, token: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    owner, name = repository.split("/", 1)
    repo_data = graphql(token, REPO_QUERY, {"owner": owner, "name": name})
    prs, prs_complete = collect_connection(token, PR_QUERY, owner, name, "pullRequests")
    issues, issues_complete = collect_connection(token, ISSUE_QUERY, owner, name, "issues")
    refs, refs_complete = collect_connection(token, REF_QUERY, owner, name, "refs")
    snapshot = build_snapshot(
        repository, repo_data, prs, issues, refs,
        {"pull_requests": prs_complete, "issues": issues_complete, "branches": refs_complete},
        generated_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    )
    return snapshot, issues


def ensure_state_label(repository: str, token: str) -> None:
    url = f"{API}/repos/{repository}/labels/{urllib.parse.quote(STATE_LABEL, safe='')}"
    try:
        request_json("GET", url, token)
        return
    except GitHubHTTPError as exc:
        if exc.status != 404:
            raise
    try:
        request_json("POST", f"{API}/repos/{repository}/labels", token, {
            "name": STATE_LABEL,
            "color": "6f42c1",
            "description": "Machine-maintained Bootstrap pending-work index; not a project task.",
        })
    except GitHubHTTPError as exc:
        if exc.status != 422:
            raise
        request_json("GET", url, token)


def publish_snapshot(
    repository: str, token: str, snapshot: dict[str, Any], issues: list[dict[str, Any]]
) -> int:
    serialized = json.dumps(
        snapshot, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    body = STATE_MARKER + "\n" + serialized + "\n"
    if len(body.encode("utf-8")) > MAX_BODY_BYTES:
        raise SnapshotError(
            f"Snapshot exceeds the safe GitHub Issue body limit of {MAX_BODY_BYTES} bytes"
        )

    matches = [
        issue for issue in issues
        if issue.get("title") == STATE_ISSUE_TITLE or STATE_MARKER in (issue.get("body") or "")
    ]
    if len(matches) > 1:
        raise SnapshotError(
            "Multiple pending-work state Issues found; refusing to choose or overwrite one"
        )
    ensure_state_label(repository, token)

    if not matches:
        result = request_json("POST", f"{API}/repos/{repository}/issues", token, {
            "title": STATE_ISSUE_TITLE,
            "body": body,
            "labels": [STATE_LABEL],
        })
        issue_number = result.get("number")
    else:
        current = matches[0]
        issue_number = current.get("number")
        if not isinstance(issue_number, int):
            raise SnapshotError("Existing state Issue omitted its number")
        current_body = current.get("body") or ""
        labels = {
            item.get("name") for item in ((current.get("labels") or {}).get("nodes") or [])
            if isinstance(item, dict)
        }
        if STATE_MARKER not in current_body and (
            current.get("title") != STATE_ISSUE_TITLE or STATE_LABEL not in labels
        ):
            raise SnapshotError(
                "Reserved state identity is ambiguous; refusing to overwrite an unrelated Issue"
            )
        if STATE_LABEL not in labels:
            request_json("POST", f"{API}/repos/{repository}/issues/{issue_number}/labels", token, {
                "labels": [STATE_LABEL],
            })
        if (
            current_body != body
            or current.get("title") != STATE_ISSUE_TITLE
            or str(current.get("state", "")).lower() != "open"
        ):
            patch = {"title": STATE_ISSUE_TITLE, "body": body}
            if str(current.get("state", "")).lower() != "open":
                patch["state"] = "open"
            request_json("PATCH", f"{API}/repos/{repository}/issues/{issue_number}", token, patch)

    if not isinstance(issue_number, int):
        raise SnapshotError("GitHub did not return the pending-work state Issue number")
    read_back = request_json("GET", f"{API}/repos/{repository}/issues/{issue_number}", token)
    labels = {
        item.get("name")
        for item in (read_back.get("labels") or [])
        if isinstance(item, dict)
    }
    if read_back.get("state") != "open" or read_back.get("title") != STATE_ISSUE_TITLE:
        raise SnapshotError("Pending-work state Issue identity or open state failed read-back")
    if STATE_LABEL not in labels or read_back.get("body") != body:
        raise SnapshotError(
            "Pending-work state Issue label/body failed exact read-back verification"
        )
    return issue_number


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    args = parser.parse_args()
    repository = args.repository
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not isinstance(repository, str) or repository.count("/") != 1:
        parser.error("--repository or GITHUB_REPOSITORY must be OWNER/REPOSITORY")
    if not token:
        parser.error("GITHUB_TOKEN is required")
    try:
        snapshot, issues = collect_current_state(repository, token)
        issue_number = publish_snapshot(repository, token, snapshot, issues)
        print(json.dumps({
            "status": "PUBLISHED_VERIFIED",
            "repository": repository,
            "state_issue_number": issue_number,
            "state_label": STATE_LABEL,
            "open_pull_requests": len(snapshot["open_pull_requests"]),
            "active_issues": len(snapshot["active_issues"]),
            "coverage": snapshot["coverage"],
        }, sort_keys=True))
        return 0
    except (SnapshotError, KeyError, ValueError, TypeError) as exc:
        print(f"pending-actions refresh failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
