"""Validation and canonical identity for provider-owned PlanOutputs v2 documents."""

import copy
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError

_REPOSITORY_SCHEMA_PATH = (
    Path(__file__).resolve().parents[3]
    / "schemas"
    / "provider-plan-outputs-v2.schema.json"
)
_PACKAGED_SCHEMA_PATH = (
    Path(__file__).resolve().with_name("provider-plan-outputs-v2.schema.json")
)
# Prefer the repository's canonical contract in source checkouts. The exact
# package copy is shipped with runtime images that do not include repository
# root files; CI verifies byte-for-byte parity between both copies.
_SCHEMA_PATH = (
    _REPOSITORY_SCHEMA_PATH
    if _REPOSITORY_SCHEMA_PATH.is_file()
    else _PACKAGED_SCHEMA_PATH
)


def _load_schema():
    with _SCHEMA_PATH.open("r", encoding="utf-8") as handle:
        schema = json.load(handle)
    Draft202012Validator.check_schema(schema)
    return schema


_VALIDATOR = Draft202012Validator(_load_schema())


def validate_provider_plan_outputs(document):
    """Validate schema and provider-wide invariants; return a detached JSON value."""
    if not isinstance(document, dict):
        raise TypeError("PlanOutputs must be a JSON object")
    normalized = copy.deepcopy(document)
    try:
        _VALIDATOR.validate(normalized)
    except ValidationError as exc:
        raise ValueError("PlanOutputs v2 schema validation failed") from exc

    output_ids = [item["output_id"] for item in normalized["outputs"]]
    if len(output_ids) != len(set(output_ids)):
        raise ValueError("output_id values must be unique within one PlanOutputs document")

    destinations = []
    for item in normalized["outputs"]:
        destination = item["destination"]
        key = destination["key"]
        if (
            key.startswith("/")
            or "\\" in key
            or "\x00" in key
            or "://" in key
            or any(part in (".", "..") for part in key.split("/"))
        ):
            raise ValueError("destination.key must be a safe relative object key")
        destinations.append((destination["bucket"], key))
        if item["kind"] == "playlist":
            media = item["media"]
            count = len(media["quality_names"]) + len(media["custom_qualities"])
            if count > 127:
                raise ValueError("a playlist may declare at most 127 total renditions")

    if len(destinations) != len(set(destinations)):
        raise ValueError("output destinations must be unique within one PlanOutputs document")

    # Enforce finite JSON numbers and reject non-JSON Python values before hashing.
    json.dumps(normalized, ensure_ascii=False, allow_nan=False)
    return normalized


def plan_outputs_sha256(document):
    """Return SHA-256 over canonical UTF-8 JSON (sorted keys, compact separators)."""
    normalized = validate_provider_plan_outputs(document)
    canonical = json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def validate_plan_outputs_match_execution_plan(document, execution_plan):
    """Prove every declared output maps one-to-one to its immutable upload node."""
    normalized = validate_provider_plan_outputs(document)
    if not isinstance(execution_plan, dict):
        raise TypeError("ExecutionPlan must be an object")
    nodes = execution_plan.get("nodes")
    if not isinstance(nodes, list):
        raise ValueError("ExecutionPlan nodes must be a list")
    upload_nodes = [
        node for node in nodes
        if isinstance(node, dict)
        and node.get("operation") in (
            "video.output.upload_file",
            "video.output.upload_directory",
        )
    ]
    by_stage_key = {}
    for node in upload_nodes:
        stage_key = node.get("stage_key")
        if not isinstance(stage_key, str) or not stage_key:
            raise ValueError("upload node requires a stable stage_key")
        if stage_key in by_stage_key:
            raise ValueError("ExecutionPlan contains duplicate upload stage keys")
        by_stage_key[stage_key] = node

    if len(upload_nodes) != len(normalized["outputs"]):
        raise ValueError(
            "PlanOutputs declarations must match the ExecutionPlan upload nodes"
        )

    matched_stage_keys = set()
    for output in normalized["outputs"]:
        stage_key = output.get("stage_key")
        if stage_key:
            node = by_stage_key.get(stage_key)
        else:
            candidates = [
                candidate for candidate in upload_nodes
                if isinstance(candidate.get("parameters"), dict)
                and candidate["parameters"].get("output_id") == output["output_id"]
            ]
            node = candidates[0] if len(candidates) == 1 else None
        if (
            node is None
            or node.get("stage_key") in matched_stage_keys
        ):
            raise ValueError("PlanOutputs identity does not identify one upload node")
        expected_operation = (
            "video.output.upload_directory"
            if output["kind"] == "playlist"
            else "video.output.upload_file"
        )
        if node.get("operation") != expected_operation:
            raise ValueError("PlanOutputs kind does not match its ExecutionPlan upload operation")
        parameters = node.get("parameters")
        if not isinstance(parameters, dict):
            raise ValueError("upload node parameters must be an object")
        destination = output["destination"]
        if (
            parameters.get("output_id") != output["output_id"]
            or parameters.get("bucket") != destination["bucket"]
            or parameters.get("key") != destination["key"]
            or parameters.get("dont_replace")
            != output["publication"]["dont_replace"]
        ):
            raise ValueError(
                "PlanOutputs output identity, destination or publication policy "
                "does not match its ExecutionPlan upload node"
            )
        matched_stage_keys.add(node["stage_key"])

    if matched_stage_keys != set(by_stage_key):
        raise ValueError("ExecutionPlan contains an undeclared output upload node")
    return normalized
