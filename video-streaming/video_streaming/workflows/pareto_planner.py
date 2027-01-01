"""Deterministic, evidence-gated per-shot Pareto PlanOutputs v3 planning."""

import copy
import hashlib
import json
import re
import time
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


def validate_plan_outputs_v3(document, now_unix=None):
    """Validate schema, immutable plan IDs, evidence lifetime and canonical digest."""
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

    if now_unix is not None and (
        isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0
    ):
        raise PlanOutputsError("now_unix must be a positive Unix timestamp")
    for plan in normalized["plans"]:
        evidence = plan["profile_evidence"]
        if (
            evidence["smoke_test_id"] != plan["profile_evidence_id"]
            or evidence["image_identity"] != plan["image_identity"]
            or evidence["expires_at_unix"] <= evidence["created_at_unix"]
            or evidence["expires_at_unix"] - evidence["created_at_unix"] > 3600
        ):
            raise PlanOutputsError("PlanOutputs v3 profile evidence identity or lifetime is invalid")
        if now_unix is not None and (
            evidence["created_at_unix"] > now_unix
            or evidence["expires_at_unix"] <= now_unix
        ):
            raise PlanOutputsError("PlanOutputs v3 profile evidence is future-dated or expired")
        hardware_fields = (
            "hardware_class", "device_identity", "driver_version", "runtime_version",
        )
        if plan["execution_path"] == "hardware":
            if any(
                not isinstance(evidence[field], str) or not evidence[field].strip()
                for field in hardware_fields
            ):
                raise PlanOutputsError("hardware PlanOutputs v3 evidence lacks device identity")
        elif any(evidence[field] is not None for field in hardware_fields):
            raise PlanOutputsError("software PlanOutputs v3 evidence must not claim hardware identity")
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
        shot_id = shot.get("shot_id")
        if shot_id is None:
            shot_id = "shot-{:04d}".format(index + 1)
        if (
            not isinstance(shot_id, str)
            or not shot_id.strip()
            or len(shot_id) > 128
            or any(ord(char) < 33 for char in shot_id)
        ):
            raise PlanOutputsError("shot_id must be a non-empty bounded identifier")
        normalized.append({
            "shot_id": shot_id,
            "start_ms": start,
            "end_ms": end,
            "complexity_score": float(complexity),
        })
        cursor = end
    if cursor != source_duration_ms:
        raise PlanOutputsError("shot intervals must cover the complete source duration")
    return normalized


def _verified_profile(profiles, encoder, image_identity, now_unix):
    matches = []
    pixel_formats = {
        "yuv420p": (8, "4:2:0"),
        "yuv422p": (8, "4:2:2"),
        "yuv444p": (8, "4:4:4"),
        "yuv420p10le": (10, "4:2:0"),
        "yuv422p10le": (10, "4:2:2"),
        "yuv444p10le": (10, "4:4:4"),
        "yuv420p12le": (12, "4:2:0"),
        "yuv422p12le": (12, "4:2:2"),
        "yuv444p12le": (12, "4:4:4"),
    }
    for item in profiles:
        if not isinstance(item, dict):
            continue
        if (
            item.get("encoder") != encoder
            or item.get("status") != "verified"
            or item.get("enabled") is not True
            or item.get("image_identity") != image_identity
        ):
            continue
        smoke_id = item.get("smoke_test_id")
        smoke_digest = item.get("smoke_evidence_sha256")
        created = item.get("smoke_evidence_created_at_unix")
        expires = item.get("smoke_evidence_expires_at_unix")
        if (
            not isinstance(smoke_id, str) or not _SHA256.fullmatch(smoke_id)
            or not isinstance(smoke_digest, str) or not _SHA256.fullmatch(smoke_digest)
            or isinstance(created, bool) or not isinstance(created, int) or created <= 0
            or isinstance(expires, bool) or not isinstance(expires, int)
            or expires <= created or expires - created > 3600
            or created > now_unix or expires <= now_unix
        ):
            continue
        if (
            not isinstance(item.get("ffmpeg_version"), str)
            or not item["ffmpeg_version"].strip()
            or len(item["ffmpeg_version"]) > 128
            or not isinstance(item.get("encoder_version"), str)
            or not item["encoder_version"].strip()
            or len(item["encoder_version"]) > 128
            or item.get("packaging") not in ("hls", "dash", "cmaf")
        ):
            continue
        pixel = item.get("pixel_format")
        bit_depth = item.get("bit_depth")
        chroma = item.get("chroma")
        if (
            not isinstance(pixel, str) or pixel not in pixel_formats
            or isinstance(bit_depth, bool) or not isinstance(bit_depth, int)
            or pixel_formats[pixel] != (bit_depth, chroma)
        ):
            continue
        path = item.get("path")
        if path not in ("software", "hardware"):
            continue
        if path == "hardware":
            if any(
                not isinstance(item.get(field), str)
                or not item[field].strip() or len(item[field]) > 128
                for field in ("hardware_class", "device_identity", "driver_version", "runtime_version")
            ):
                continue
        elif any(item.get(field) not in (None, "") for field in (
            "hardware_class", "device_identity", "driver_version", "runtime_version"
        )):
            continue
        expected_codec = {
            "av1_nvenc": "av1",
            "libsvtav1": "av1",
            "hevc_nvenc": "hevc",
        }.get(encoder)
        if expected_codec is None or item.get("codec_family") != expected_codec:
            continue
        valid = True
        for field in ("width", "height", "base_kbps"):
            value = item.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                valid = False
                break
        if not valid or item["width"] % 2 or item["height"] % 2:
            continue
        try:
            _decimal(item.get("cpu_seconds_per_minute"), "cpu_seconds_per_minute", Decimal("0.000001"))
        except PlanOutputsError:
            continue
        profile_id = item.get("profile_id")
        preset = item.get("preset")
        if not isinstance(profile_id, str) or not profile_id or len(profile_id) > 128:
            continue
        if not isinstance(preset, str) or not preset or len(preset) > 32:
            continue
        if path == "hardware":
            hardware_class = item.get("hardware_class")
            measured_gpu_rate = item.get("gpu_seconds_per_minute")
            if measured_gpu_rate is not None:
                try:
                    _decimal(measured_gpu_rate, "gpu_seconds_per_minute", Decimal("0.000001"))
                except PlanOutputsError:
                    continue
            evidence_id = item.get("hardware_evidence_id")
            if evidence_id is not None and (
                not isinstance(evidence_id, str) or not _SHA256.fullmatch(evidence_id)
            ):
                continue
            price_card_version = item.get("price_card_version")
            if price_card_version is not None and (
                not isinstance(price_card_version, str) or not price_card_version.strip()
                or len(price_card_version) > 64
            ):
                continue
            if not hardware_class:
                continue
        matches.append(item)
    return matches[0] if len(matches) == 1 else None

def _choose_profiles(profiles, image_identity, now_unix):
    speed = (
        _verified_profile(profiles, "av1_nvenc", image_identity, now_unix)
        or _verified_profile(profiles, "hevc_nvenc", image_identity, now_unix)
    )
    storage = _verified_profile(profiles, "libsvtav1", image_identity, now_unix)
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


def _cost_estimate(output_bytes, cpu_seconds, execution_path, cost_model, profile, duration_ms):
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
    raw_cpu_rate = cost_model.get("cpu_cost_per_second")
    if raw_cpu_rate is None:
        cpu_compute_cost = None
        unknown.append("cpu_cost_per_second")
    else:
        cpu_rate = _decimal(raw_cpu_rate, "cpu_cost_per_second")
        cpu_compute_cost = float(cpu_rate * cpu_seconds)
    values["cpu_compute_cost"] = cpu_compute_cost
    values["gpu_compute_cost"] = None

    hardware_class = None
    accelerator_price_card_version = None
    accelerator_evidence_id = None
    measured_gpu_seconds_per_minute = None
    estimated_accelerator_seconds = None

    if execution_path == "hardware":
        hardware_class = profile.get("hardware_class")
        accelerator_evidence_id = profile.get("hardware_evidence_id")
        measured_gpu_seconds_per_minute = profile.get("gpu_seconds_per_minute")
        profile_price_card_version = profile.get("price_card_version")
        if not hardware_class:
            unknown.append("hardware_class")
        if not accelerator_evidence_id:
            unknown.append("accelerator_evidence_id")
        if measured_gpu_seconds_per_minute is None:
            unknown.append("gpu_seconds_per_minute")
        else:
            measured_gpu_seconds_per_minute = _decimal(
                measured_gpu_seconds_per_minute,
                "gpu_seconds_per_minute",
                Decimal("0.000001"),
            )
            estimated_accelerator_seconds = (
                measured_gpu_seconds_per_minute
                * Decimal(duration_ms) / Decimal(60000)
            )

        price_card = cost_model.get("accelerator_price_card")
        gpu_rate = None
        price_card_valid = False
        if not isinstance(price_card, dict):
            unknown.append("accelerator_price_card")
        else:
            accelerator_price_card_version = price_card.get("version")
            card_currency = price_card.get("currency")
            card_hardware_class = price_card.get("hardware_class")
            raw_gpu_rate = price_card.get("gpu_cost_per_second")
            if (
                not isinstance(accelerator_price_card_version, str)
                or not accelerator_price_card_version.strip()
                or len(accelerator_price_card_version) > 64
            ):
                raise PlanOutputsError("accelerator price-card version is required")
            if card_currency != currency:
                raise PlanOutputsError("accelerator price-card currency must match the TCO currency")
            if hardware_class and card_hardware_class != hardware_class:
                raise PlanOutputsError("accelerator price-card hardware class does not match the profile")
            if profile_price_card_version is None:
                unknown.append("accelerator_price_card_version")
            elif profile_price_card_version != accelerator_price_card_version:
                raise PlanOutputsError("stale accelerator price-card version for hardware profile")
            if raw_gpu_rate is None:
                unknown.append("accelerator_price_card")
            else:
                gpu_rate = _decimal(raw_gpu_rate, "gpu_cost_per_second")
            price_card_valid = (
                bool(hardware_class)
                and bool(accelerator_evidence_id)
                and measured_gpu_seconds_per_minute is not None
                and profile_price_card_version == accelerator_price_card_version
                and gpu_rate is not None
            )
        if price_card_valid:
            values["gpu_compute_cost"] = float(
                gpu_rate * estimated_accelerator_seconds
            )
        else:
            if "accelerator_price_card" not in unknown and gpu_rate is None:
                unknown.append("accelerator_price_card")
            if "accelerator_evidence_id" not in unknown and not accelerator_evidence_id:
                unknown.append("accelerator_evidence_id")
            if (
                "gpu_seconds_per_minute" not in unknown
                and measured_gpu_seconds_per_minute is None
            ):
                unknown.append("gpu_seconds_per_minute")
        encode_compute_cost = (
            None
            if cpu_compute_cost is None or values["gpu_compute_cost"] is None
            else cpu_compute_cost + values["gpu_compute_cost"]
        )
    else:
        encode_compute_cost = cpu_compute_cost

    values["encode_compute_cost"] = encode_compute_cost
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
    unknown = list(dict.fromkeys(unknown))
    total = None if unknown else (
        encode_compute_cost
        + values["storage_cost_per_month"]
        + values["cdn_cost_per_1k_views"]
    )
    return {
        **values,
        "total_cost_first_month_per_1k_views": total,
        "currency": currency,
        "model_version": version,
        "hardware_class": hardware_class,
        "accelerator_price_card_version": accelerator_price_card_version,
        "accelerator_evidence_id": accelerator_evidence_id,
        "measured_gpu_seconds_per_minute": (
            float(measured_gpu_seconds_per_minute)
            if measured_gpu_seconds_per_minute is not None else None
        ),
        "estimated_accelerator_seconds": (
            float(estimated_accelerator_seconds)
            if estimated_accelerator_seconds is not None else None
        ),
        "unknown_components": unknown,
        "assumptions": [
            "Software encode cost uses estimated CPU seconds and the versioned CPU price.",
            "Hardware encode cost adds CPU overhead and measured-profile accelerator seconds at the matching provider-owned GPU price card.",
            "Accelerator measurements are valid only for the exact hardware class, image and evidence identity in the immutable profile.",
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
            "shot_id": shot["shot_id"],
            "start_ms": shot["start_ms"],
            "end_ms": shot["end_ms"],
            "complexity_score": float(complexity),
            "estimated_bytes": estimated_bytes,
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
        "preset": profile["preset"],
        "width": profile["width"],
        "height": profile["height"],
        "base_kbps": profile["base_kbps"],
        "profile_id": profile.get("profile_id"),
        "profile_evidence_id": profile["smoke_test_id"],
        "image_identity": profile["image_identity"],
        "profile_evidence": {
            "smoke_test_id": profile["smoke_test_id"],
            "smoke_evidence_sha256": profile["smoke_evidence_sha256"],
            "created_at_unix": profile["smoke_evidence_created_at_unix"],
            "expires_at_unix": profile["smoke_evidence_expires_at_unix"],
            "ffmpeg_version": profile["ffmpeg_version"],
            "encoder_version": profile["encoder_version"],
            "pixel_format": profile["pixel_format"],
            "bit_depth": profile["bit_depth"],
            "chroma": profile["chroma"],
            "packaging": profile["packaging"],
            "image_identity": profile["image_identity"],
            "hardware_class": profile.get("hardware_class"),
            "device_identity": profile.get("device_identity"),
            "driver_version": profile.get("driver_version"),
            "runtime_version": profile.get("runtime_version"),
        },
        "estimated_output_size_bytes": output_bytes,
        "estimated_encode_cpu_seconds": float(cpu_seconds),
        "shots": segments,
        "tco": _cost_estimate(
            output_bytes, cpu_seconds, profile["path"], cost_model, profile,
            sum(shot["end_ms"] - shot["start_ms"] for shot in shots),
        ),
    }
    plan["plan_id"] = _digest(plan)
    return plan


def build_plan_outputs_v3(
    shots, source_duration_ms, profiles, image_identity, cost_model, now_unix=None,
):
    """Build the two immutable Pareto alternatives from exact verified profiles."""
    if not isinstance(image_identity, str) or not _IMAGE.fullmatch(image_identity):
        raise PlanOutputsError("image_identity must be an immutable OCI sha256 digest")
    normalized_shots = validate_shots(shots, source_duration_ms)
    if not isinstance(profiles, list) or len(profiles) > 64:
        raise PlanOutputsError("profiles must be a list of at most 64 entries")
    if now_unix is None:
        now_unix = int(time.time())
    if isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0:
        raise PlanOutputsError("now_unix must be a positive Unix timestamp")
    speed_profile, storage_profile = _choose_profiles(profiles, image_identity, now_unix)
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
