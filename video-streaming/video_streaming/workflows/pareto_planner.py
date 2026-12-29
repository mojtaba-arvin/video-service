"""Deterministic, evidence-gated per-shot Pareto PlanOutputs v3 planning."""

import copy
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError


CONTRACT = "provider.plan_outputs.v3"
SCHEMA_VERSION = 3
MODEL_VERSION = "nilo-pareto-v1"
_GB = Decimal(1_000_000_000)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_IMAGE = re.compile(r"^sha256:[0-9a-f]{64}$")


class PlanOutputsError(ValueError):
    """Raised when a source, profile, cost model or plan is not admissible."""


def _decimal(value, name, minimum=Decimal("0")):
    if isinstance(value, bool) or value is None:
        raise PlanOutputsError("{} must be a finite number".format(name))
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise PlanOutputsError("{} must be a finite number".format(name)) from None
    if not result.is_finite() or result < minimum:
        raise PlanOutputsError("{} must be a finite number >= {}".format(name, minimum))
    return result


def _canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


_REPOSITORY_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "schemas"
    / "provider-plan-outputs-v3.schema.json"
)
_PACKAGED_SCHEMA = Path(__file__).resolve().with_name(
    "provider-plan-outputs-v3.schema.json"
)
_SCHEMA_PATH = (
    _REPOSITORY_SCHEMA if _REPOSITORY_SCHEMA.is_file() else _PACKAGED_SCHEMA
)
with _SCHEMA_PATH.open("r", encoding="utf-8") as _handle:
    _SCHEMA = json.load(_handle)
Draft202012Validator.check_schema(_SCHEMA)
_VALIDATOR = Draft202012Validator(_SCHEMA)


def validate_plan_outputs_v3(document):
    """Validate schema, immutable plan IDs, shot coverage and canonical digest."""
    if not isinstance(document, dict):
        raise PlanOutputsError("PlanOutputs v3 must be an object")
    normalized = copy.deepcopy(document)
    try:
        _VALIDATOR.validate(normalized)
    except ValidationError as exc:
        raise PlanOutputsError("PlanOutputs v3 schema validation failed") from exc

    source_duration_ms = normalized["source_duration_ms"]
    digest = normalized.pop("plan_digest")
    if digest != _digest(normalized):
        raise PlanOutputsError("PlanOutputs v3 canonical digest mismatch")

    for plan in normalized["plans"]:
        plan_id = plan.pop("plan_id")
        if plan_id != _digest(plan):
            raise PlanOutputsError("PlanOutputs v3 plan ID mismatch")
        cursor = 0
        for shot in plan["shots"]:
            if shot["start_ms"] != cursor or shot["end_ms"] <= shot["start_ms"]:
                raise PlanOutputsError("PlanOutputs v3 shot intervals are not contiguous")
            cursor = shot["end_ms"]
        if cursor != source_duration_ms:
            raise PlanOutputsError("PlanOutputs v3 shots do not cover the source duration")
    return copy.deepcopy(document)


def validate_shots(shots, source_duration_ms):
    """Require ordered, contiguous scene-detected intervals covering the source."""
    if isinstance(source_duration_ms, bool) or not isinstance(source_duration_ms, int):
        raise PlanOutputsError("source_duration_ms must be an integer")
    if source_duration_ms <= 0:
        raise PlanOutputsError("source_duration_ms must be positive")
    if not isinstance(shots, list) or not shots:
        raise PlanOutputsError("scene detection must produce at least one shot")

    normalized = []
    cursor = 0
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            raise PlanOutputsError("shot {} must be an object".format(index))
        start = shot.get("start_ms")
        end = shot.get("end_ms")
        if (
            isinstance(start, bool) or not isinstance(start, int)
            or isinstance(end, bool) or not isinstance(end, int)
            or start != cursor or end <= start or end > source_duration_ms
        ):
            raise PlanOutputsError(
                "shot intervals must be contiguous, ordered and within source duration"
            )
        complexity = _decimal(
            shot.get("complexity_score"), "shot complexity_score"
        )
        if complexity > 1:
            raise PlanOutputsError("shot complexity_score must be between 0 and 1")
        normalized.append({
            "start_ms": start,
            "end_ms": end,
            "complexity_score": float(complexity),
        })
        cursor = end
    if cursor != source_duration_ms:
        raise PlanOutputsError("shot intervals must cover the complete source duration")
    return normalized


def _verified_profile(profiles, encoder, image_identity):
    matches = [
        item for item in profiles
        if isinstance(item, dict)
        and item.get("encoder") == encoder
        and item.get("status") == "verified"
        and item.get("enabled") is True
        and item.get("image_identity") == image_identity
        and isinstance(item.get("smoke_test_id"), str)
        and _SHA256.fullmatch(item["smoke_test_id"])
    ]
    if len(matches) != 1:
        return None
    profile = matches[0]
    if profile.get("path") not in ("software", "hardware"):
        return None
    expected_codec = {
        "av1_nvenc": "av1",
        "libsvtav1": "av1",
        "hevc_nvenc": "hevc",
    }.get(encoder)
    if expected_codec is None or profile.get("codec_family") != expected_codec:
        return None
    for field in ("width", "height", "base_kbps"):
        value = profile.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            return None
    if profile["width"] % 2 or profile["height"] % 2:
        return None
    try:
        _decimal(profile.get("cpu_seconds_per_minute"), "cpu_seconds_per_minute", Decimal("0.000001"))
    except PlanOutputsError:
        return None
    profile_id = profile.get("profile_id")
    if not isinstance(profile_id, str) or not profile_id or len(profile_id) > 128:
        return None
    preset = profile.get("preset")
    if not isinstance(preset, str) or not preset or len(preset) > 32:
        return None
    return profile


def _choose_profiles(profiles, image_identity):
    speed = (
        _verified_profile(profiles, "av1_nvenc", image_identity)
        or _verified_profile(profiles, "hevc_nvenc", image_identity)
    )
    storage = _verified_profile(profiles, "libsvtav1", image_identity)
    if speed is None:
        raise PlanOutputsError(
            "speed_optimized requires a verified enabled av1_nvenc or hevc_nvenc profile"
        )
    if storage is None:
        raise PlanOutputsError(
            "storage_optimized requires a verified enabled libsvtav1 profile"
        )
    if speed["path"] != "hardware" or storage["path"] != "software":
        raise PlanOutputsError("speed and storage profiles have incompatible execution paths")
    return speed, storage


def _cost_estimate(output_bytes, cpu_seconds, execution_path, cost_model):
    if not isinstance(cost_model, dict):
        cost_model = {}
    currency = cost_model.get("currency", "USD")
    version = cost_model.get("version")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise PlanOutputsError("cost_model.currency must be a three-letter uppercase code")
    if not isinstance(version, str) or not version.strip() or len(version) > 64:
        raise PlanOutputsError("cost_model.version is required")

    values = {}
    unknown = []
    if execution_path == "hardware":
        values["encode_compute_cost"] = None
        unknown.append("accelerator_cost_not_modeled")
    else:
        raw_cpu_rate = cost_model.get("cpu_cost_per_second")
        if raw_cpu_rate is None:
            values["encode_compute_cost"] = None
            unknown.append("cpu_cost_per_second")
        else:
            cpu_rate = _decimal(raw_cpu_rate, "cpu_cost_per_second")
            values["encode_compute_cost"] = float(cpu_rate * cpu_seconds)

    storage_rate = cost_model.get("storage_cost_per_gb_month")
    if storage_rate is None:
        values["storage_cost_per_month"] = None
        unknown.append("storage_cost_per_gb_month")
    else:
        values["storage_cost_per_month"] = float(
            _decimal(storage_rate, "storage_cost_per_gb_month")
            * Decimal(output_bytes) / _GB
        )

    cdn_rate = cost_model.get("cdn_egress_cost_per_gb")
    if cdn_rate is None:
        values["cdn_cost_per_1k_views"] = None
        unknown.append("cdn_egress_cost_per_gb")
    else:
        values["cdn_cost_per_1k_views"] = float(
            _decimal(cdn_rate, "cdn_egress_cost_per_gb")
            * Decimal(output_bytes) * Decimal(1000) / _GB
        )
    total = None if unknown else sum(values.values())
    return {
        **values,
        "total_cost_first_month_per_1k_views": total,
        "currency": currency,
        "model_version": version,
        "unknown_components": unknown,
        "assumptions": [
            "One encode charge per accepted source asset.",
            "Hardware accelerator pricing is unknown until an explicit GPU price-card rate is supplied.",
            "One month of storage at the supplied immutable price-card rate.",
            "CDN egress assumes 1000 complete views of each planned output.",
            "All prices are estimates; provider invoices are not queried.",
        ],
    }


def _build_plan(plan_type, profile, shots, cost_model):
    segments = []
    output_bytes = 0
    cpu_seconds = Decimal("0")
    for shot in shots:
        duration_ms = shot["end_ms"] - shot["start_ms"]
        complexity = Decimal(str(shot["complexity_score"]))
        bitrate_factor = Decimal("0.70") + (complexity * Decimal("0.60"))
        target_kbps = max(64, int(
            (Decimal(profile["base_kbps"]) * bitrate_factor).to_integral_value()
        ))
        estimated_bytes = int(
            (Decimal(target_kbps) * Decimal(1000) * Decimal(duration_ms)
             / Decimal(8000)).to_integral_value()
        )
        per_minute = _decimal(
            profile["cpu_seconds_per_minute"],
            "cpu_seconds_per_minute",
            Decimal("0.000001"),
        )
        estimated_cpu = (
            per_minute * Decimal(duration_ms) / Decimal(60000)
            * (Decimal("0.70") + complexity * Decimal("0.60"))
        )
        output_bytes += estimated_bytes
        cpu_seconds += estimated_cpu
        segments.append({
            "start_ms": shot["start_ms"],
            "end_ms": shot["end_ms"],
            "width": profile["width"],
            "height": profile["height"],
            "target_kbps": target_kbps,
            "encoder": profile["encoder"],
            "preset": profile["preset"],
        })
    plan = {
        "plan_type": plan_type,
        "codec_family": profile["codec_family"],
        "execution_path": profile["path"],
        "encoder": profile["encoder"],
        "profile_id": profile.get("profile_id"),
        "profile_evidence_id": profile["smoke_test_id"],
        "image_identity": profile["image_identity"],
        "estimated_output_size_bytes": output_bytes,
        "estimated_encode_cpu_seconds": float(cpu_seconds),
        "shots": segments,
        "tco": _cost_estimate(output_bytes, cpu_seconds, profile["path"], cost_model),
    }
    plan["plan_id"] = _digest(plan)
    return plan


def build_plan_outputs_v3(
    shots, source_duration_ms, profiles, image_identity, cost_model,
):
    """Build the two immutable Pareto alternatives from exact verified profiles."""
    if not isinstance(image_identity, str) or not _IMAGE.fullmatch(image_identity):
        raise PlanOutputsError("image_identity must be an immutable OCI sha256 digest")
    normalized_shots = validate_shots(shots, source_duration_ms)
    if not isinstance(profiles, list) or len(profiles) > 64:
        raise PlanOutputsError("profiles must be a list of at most 64 entries")
    speed_profile, storage_profile = _choose_profiles(profiles, image_identity)
    speed = _build_plan("speed_optimized", speed_profile, normalized_shots, cost_model)
    storage = _build_plan("storage_optimized", storage_profile, normalized_shots, cost_model)

    if not (
        speed["estimated_encode_cpu_seconds"] < storage["estimated_encode_cpu_seconds"]
        and speed["estimated_output_size_bytes"] > storage["estimated_output_size_bytes"]
    ):
        raise PlanOutputsError(
            "verified profile estimates do not form the required speed/storage Pareto trade-off"
        )

    document = {
        "schema_version": SCHEMA_VERSION,
        "contract": CONTRACT,
        "model_version": MODEL_VERSION,
        "source_duration_ms": source_duration_ms,
        "plans": [speed, storage],
    }
    document["plan_digest"] = _digest(document)
    return validate_plan_outputs_v3(document)
