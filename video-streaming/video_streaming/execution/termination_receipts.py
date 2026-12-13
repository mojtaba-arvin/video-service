"""Authenticated, Attempt-bound worker-supervisor termination receipts.

Receipts are signed with Ed25519 and contain no raw lease token or process
command. The public-key ring is supplied by the trusted service boundary.
"""
import base64
import hashlib
import json
import re
from datetime import datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_WORKER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,254}$")
_SAFE_KEY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_FIELDS = frozenset({
    "schema_version",
    "attempt_id",
    "job_id",
    "workflow_id",
    "stage_id",
    "lease_identity_sha256",
    "worker_id",
    "scope_id",
    "scope_device",
    "scope_inode",
    "boot_id",
    "monotonic_ns",
    "observed_at",
    "outcome",
    "process_exit_codes",
})
_OUTCOMES = frozenset({
    "NATURAL_EXIT",
    "CGROUP_KILL",
    "SUPERVISOR_RESTART",
})


class TerminationReceiptError(ValueError):
    """Receipt is malformed, unauthenticated, replayed or mismatched."""


def canonical_receipt_bytes(payload):
    if not isinstance(payload, dict) or set(payload) != _FIELDS:
        raise TerminationReceiptError("termination receipt payload fields are invalid")
    try:
        return json.dumps(
            payload, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise TerminationReceiptError("termination receipt is not canonical JSON") from exc


def validate_receipt_payload(payload):
    canonical_receipt_bytes(payload)
    if payload["schema_version"] != 1 or isinstance(payload["schema_version"], bool):
        raise TerminationReceiptError("unsupported termination receipt schema")
    for field in ("attempt_id", "job_id", "workflow_id", "stage_id", "worker_id",
                  "scope_id", "boot_id", "observed_at"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise TerminationReceiptError("{} is required".format(field))
    if payload["scope_id"] != "attempt-" + payload["attempt_id"]:
        raise TerminationReceiptError("receipt cgroup scope does not match Attempt")
    if not _SAFE_WORKER_ID.fullmatch(payload["worker_id"]):
        raise TerminationReceiptError("worker_id is invalid")
    if (
            not isinstance(payload["lease_identity_sha256"], str)
            or not _SHA256.fullmatch(payload["lease_identity_sha256"])
    ):
        raise TerminationReceiptError("lease identity hash is invalid")
    for field in ("scope_device", "scope_inode", "monotonic_ns"):
        value = payload[field]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise TerminationReceiptError("{} must be a positive integer".format(field))
    if (
            not isinstance(payload["outcome"], str)
            or payload["outcome"] not in _OUTCOMES
    ):
        raise TerminationReceiptError("termination outcome is unsupported")
    try:
        observed = datetime.fromisoformat(payload["observed_at"])
    except (TypeError, ValueError) as exc:
        raise TerminationReceiptError("observed_at must be an ISO timestamp") from exc
    if observed.tzinfo is None or observed.utcoffset() is None:
        raise TerminationReceiptError("observed_at must be timezone-aware")
    exits = payload["process_exit_codes"]
    if not isinstance(exits, list) or len(exits) > 256:
        raise TerminationReceiptError("process_exit_codes must contain at most 256 entries")
    if any(
        value is not None and (
            isinstance(value, bool) or not isinstance(value, int)
            or not -255 <= value <= 255
        )
        for value in exits
    ):
        raise TerminationReceiptError("process exit codes are invalid")
    return payload


def sign_termination_receipt(payload, key_id, private_key):
    """Sign a validated receipt payload with a raw 32-byte Ed25519 private seed."""
    validate_receipt_payload(payload)
    if not isinstance(key_id, str) or not _SAFE_KEY_ID.fullmatch(key_id):
        raise TerminationReceiptError("key_id is invalid")
    if isinstance(private_key, bytes):
        if len(private_key) != 32:
            raise TerminationReceiptError("Ed25519 private key must be 32 bytes")
        private_key = Ed25519PrivateKey.from_private_bytes(private_key)
    if not isinstance(private_key, Ed25519PrivateKey):
        raise TypeError("private_key must be an Ed25519PrivateKey or 32-byte seed")
    signature = private_key.sign(canonical_receipt_bytes(payload))
    return {
        "payload": payload,
        "key_id": key_id,
        "signature": base64.b64encode(signature).decode("ascii"),
    }


def verify_termination_receipt(envelope, public_keys):
    """Verify an Ed25519 envelope using key_id -> raw 32-byte public key mapping."""
    if not isinstance(envelope, dict) or set(envelope) != {
        "payload", "key_id", "signature"
    }:
        raise TerminationReceiptError("termination receipt envelope is invalid")
    payload = validate_receipt_payload(envelope["payload"])
    key_id = envelope["key_id"]
    if (
            not isinstance(key_id, str)
            or not _SAFE_KEY_ID.fullmatch(key_id)
            or key_id not in public_keys):
        raise TerminationReceiptError("termination receipt key is not trusted")
    try:
        signature = base64.b64decode(envelope["signature"], validate=True)
        raw_key = public_keys[key_id]
        public_key = (
            Ed25519PublicKey.from_public_bytes(raw_key)
            if isinstance(raw_key, bytes) else None
        )
        if public_key is None:
            raise TerminationReceiptError("trusted public key must be raw bytes")
        public_key.verify(signature, canonical_receipt_bytes(payload))
    except TerminationReceiptError:
        raise
    except Exception as exc:
        raise TerminationReceiptError("termination receipt signature is invalid") from exc
    payload_bytes = canonical_receipt_bytes(payload)
    receipt_bytes = (
        key_id.encode("utf-8") + b"\0" + payload_bytes + b"\0" + signature
    )
    return {
        "payload": payload,
        "key_id": key_id,
        "signature_sha256": hashlib.sha256(signature).hexdigest(),
        "receipt_sha256": hashlib.sha256(receipt_bytes).hexdigest(),
    }
