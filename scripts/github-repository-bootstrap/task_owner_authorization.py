#!/usr/bin/env python3
"""Build an ephemeral Task-v1 policy overlay for a verified personal repository owner."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from typing import Any


def positive_id(value: Any) -> int | None:
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isdigit() and int(value) > 0:
        return int(value)
    return None


def authenticated_actor_id(
    event_name: str,
    github_actor_id: Any,
    gateway_requester_id: Any,
) -> int:
    """Select the actor from the authenticated event, never from task text."""
    if event_name == "workflow_dispatch":
        actor_id = positive_id(gateway_requester_id)
    elif event_name in {"issues", "issue_comment"}:
        actor_id = positive_id(github_actor_id)
    else:
        actor_id = None
    if actor_id is None:
        raise ValueError("authenticated task actor ID is missing or invalid for this event")
    return actor_id


def runtime_policy(
    policy: dict[str, Any],
    *,
    actor_id: int,
    owner_id: Any,
    owner_type: Any,
) -> dict[str, Any]:
    """Return a copy with only a verified Personal repository owner added ephemerally."""
    if not isinstance(policy, dict):
        raise ValueError("Task-v1 policy must be a JSON object")
    trusted_ids = policy.get("trusted_actor_ids")
    if not isinstance(trusted_ids, list):
        raise ValueError("trusted_actor_ids must be an array")
    normalized: list[int] = []
    for value in trusted_ids:
        if type(value) is not int or value <= 0:
            raise ValueError("trusted_actor_ids must contain positive numeric user IDs")
        if value in normalized:
            raise ValueError("trusted_actor_ids must contain unique user IDs")
        normalized.append(value)

    result = copy.deepcopy(policy)
    if owner_type == "User":
        verified_owner_id = positive_id(owner_id)
        if verified_owner_id is not None and actor_id == verified_owner_id and actor_id not in normalized:
            result["trusted_actor_ids"].append(actor_id)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--event-name", required=True)
    parser.add_argument("--github-actor-id", default="")
    parser.add_argument("--gateway-requester-id", default="")
    parser.add_argument("--owner-id", default="")
    parser.add_argument("--owner-type", default="")
    args = parser.parse_args()

    try:
        actor_id = authenticated_actor_id(
            args.event_name,
            args.github_actor_id,
            args.gateway_requester_id,
        )
        policy = json.loads(args.policy.read_text(encoding="utf-8"))
        effective = runtime_policy(
            policy,
            actor_id=actor_id,
            owner_id=args.owner_id,
            owner_type=args.owner_type,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(effective, indent=2) + "\n", encoding="utf-8")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise SystemExit(f"Task-v1 runtime policy preparation failed: {exc}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
