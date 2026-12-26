"""Contract tests for the provider-owned PlanOutputs v2 schema."""

import copy
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPOSITORY_ROOT / "schemas" / "provider-plan-outputs-v2.schema.json"
FIXTURE_DIR = (
    REPOSITORY_ROOT
    / "video-streaming"
    / "tests"
    / "fixtures"
    / "provider-plan-outputs-v2"
)


def _load_json(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def validate_provider_plan_outputs(document, validator):
    """Apply JSON Schema plus cross-item invariants not expressible in JSON Schema."""
    validator.validate(document)

    output_ids = [item["output_id"] for item in document["outputs"]]
    if len(output_ids) != len(set(output_ids)):
        raise ValueError("output_id values must be unique within one PlanOutputs document")

    destinations = [
        (item["destination"]["bucket"], item["destination"]["key"])
        for item in document["outputs"]
    ]
    if len(destinations) != len(set(destinations)):
        raise ValueError("output destinations must be unique within one PlanOutputs document")

    for item in document["outputs"]:
        if item["kind"] == "playlist":
            media = item["media"]
            rendition_count = (
                len(media["quality_names"]) + len(media["custom_qualities"])
            )
            if rendition_count > 127:
                raise ValueError("a playlist may declare at most 127 total renditions")

    return document


class ProviderPlanOutputsV2SchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = _load_json(SCHEMA_PATH)
        Draft202012Validator.check_schema(cls.schema)
        cls.validator = Draft202012Validator(cls.schema)

    def test_versioned_fixtures_validate(self):
        fixtures = sorted(FIXTURE_DIR.glob("valid-*.json"))
        self.assertGreaterEqual(len(fixtures), 2)
        for fixture_path in fixtures:
            with self.subTest(fixture=fixture_path.name):
                validate_provider_plan_outputs(
                    _load_json(fixture_path), self.validator
                )

    def test_duplicate_output_ids_are_rejected(self):
        document = _load_json(FIXTURE_DIR / "valid-vod-outputs.json")
        document["outputs"][1]["output_id"] = document["outputs"][0]["output_id"]
        with self.assertRaisesRegex(ValueError, "output_id values must be unique"):
            validate_provider_plan_outputs(document, self.validator)

    def test_duplicate_destinations_are_rejected(self):
        document = _load_json(FIXTURE_DIR / "valid-vod-outputs.json")
        document["outputs"][1]["destination"] = copy.deepcopy(
            document["outputs"][0]["destination"]
        )
        with self.assertRaisesRegex(ValueError, "destinations must be unique"):
            validate_provider_plan_outputs(document, self.validator)

    def test_unsafe_destination_key_is_rejected(self):
        document = _load_json(FIXTURE_DIR / "valid-vod-outputs.json")
        document["outputs"][0]["destination"]["key"] = "../private/output.m3u8"
        with self.assertRaises(ValidationError):
            validate_provider_plan_outputs(document, self.validator)

    def test_signed_url_or_unknown_fields_are_rejected(self):
        document = _load_json(FIXTURE_DIR / "valid-vod-outputs.json")
        document["outputs"][0]["destination"]["signed_url"] = (
            "https://example.invalid/signed?token=redacted"
        )
        with self.assertRaises(ValidationError):
            validate_provider_plan_outputs(document, self.validator)

    def test_unknown_requested_lifecycle_hint_is_rejected(self):
        document = _load_json(FIXTURE_DIR / "valid-vod-outputs.json")
        document["outputs"][0]["publication"]["requested_lifecycle_hint"] = "forever"
        with self.assertRaises(ValidationError):
            validate_provider_plan_outputs(document, self.validator)

    def test_unknown_schema_version_is_rejected(self):
        document = _load_json(FIXTURE_DIR / "valid-vod-outputs.json")
        document["schema_version"] = 3
        with self.assertRaises(ValidationError):
            validate_provider_plan_outputs(document, self.validator)

    def test_rendition_limit_is_enforced_across_both_lists(self):
        document = _load_json(FIXTURE_DIR / "valid-vod-outputs.json")
        playlist = document["outputs"][0]
        playlist["media"]["quality_names"] = [
            "quality-{}".format(index) for index in range(127)
        ]
        playlist["media"]["custom_qualities"] = [
            {"size": [256, 144], "bitrate": [97280, 65536, 163840]}
        ]
        with self.assertRaisesRegex(ValueError, "at most 127 total renditions"):
            validate_provider_plan_outputs(document, self.validator)


if __name__ == "__main__":
    unittest.main()
