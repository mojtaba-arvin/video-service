"""Validation and canonical identity for provider-owned PlanOutputs v2 documents."""

import copy
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[3]
    / "schemas"
    / "provider-plan-outputs-v2.schema.json"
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
    _VALIDATOR.validate(normalized)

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
            or "?" in key
            or "#" in key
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
