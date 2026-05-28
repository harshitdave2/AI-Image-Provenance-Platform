"""
provenance_system/schema.py
────────────────────────────
Manifest schema validation.

A manifest is the authoritative provenance record for an image.
Before trusting any manifest — for signing or for verification —
we must confirm it contains all required fields in valid formats.

This module is intentionally decoupled from crypto_engine:
  - schema.py validates STRUCTURE (fields, types, formats)
  - crypto_engine.py validates CRYPTOGRAPHIC INTEGRITY (signature)

Both layers must pass before a manifest can be trusted.

Schema version: 1.0
Required fields and their invariants are documented in REQUIRED_FIELDS below.
"""

from __future__ import annotations

import re
import base64
import uuid as uuid_module
from datetime import datetime
from typing import Any

# ─────────────────────────────────────────────────────────────────────────────
# Schema specification
# ─────────────────────────────────────────────────────────────────────────────

SUPPORTED_VERSIONS = {"1.0"}

# SHA-256 hash prefix + 64 hex chars = 71 chars total
_SHA256_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")

# Base64 with standard or URL-safe alphabet, min 100 chars (RSA-2048 sig is ~344)
_BASE64_PATTERN = re.compile(r"^[A-Za-z0-9+/=_-]{100,}$")

# PEM public key
_PEM_PUBLIC_KEY_HEADER = "-----BEGIN PUBLIC KEY-----"

# UUID4 pattern
_UUID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


# ─────────────────────────────────────────────────────────────────────────────
# Individual field validators
# ─────────────────────────────────────────────────────────────────────────────

def _validate_uuid(value: Any) -> str | None:
    """Return error string or None if valid."""
    if not isinstance(value, str):
        return f"'uuid' must be a string, got {type(value).__name__}"
    if not _UUID_PATTERN.match(value):
        return f"'uuid' is not a valid UUID4 format: {value!r}"
    return None


def _validate_version(value: Any) -> str | None:
    if not isinstance(value, str):
        return f"'version' must be a string, got {type(value).__name__}"
    if value not in SUPPORTED_VERSIONS:
        return f"'version' {value!r} is not supported (supported: {SUPPORTED_VERSIONS})"
    return None


def _validate_creator(value: Any) -> str | None:
    if not isinstance(value, str):
        return f"'creator' must be a string, got {type(value).__name__}"
    if not value.strip():
        return "'creator' must not be empty"
    return None


def _validate_timestamp(value: Any) -> str | None:
    if not isinstance(value, str):
        return f"'timestamp' must be a string, got {type(value).__name__}"
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return f"'timestamp' is not a valid ISO-8601 datetime: {value!r}"
    return None


def _validate_image_hash(value: Any) -> str | None:
    if not isinstance(value, str):
        return f"'image_hash' must be a string, got {type(value).__name__}"
    if not _SHA256_PATTERN.match(value):
        return (
            f"'image_hash' must be 'sha256:<64-hex-chars>', got: {value[:40]!r}"
        )
    return None


def _validate_public_key(value: Any) -> str | None:
    if not isinstance(value, str):
        return f"'public_key' must be a PEM string, got {type(value).__name__}"
    if _PEM_PUBLIC_KEY_HEADER not in value:
        return (
            "'public_key' does not appear to be a valid PEM public key "
            "(missing '-----BEGIN PUBLIC KEY-----' header)"
        )
    # Attempt to load it to catch malformed keys
    try:
        from cryptography.hazmat.primitives import serialization
        serialization.load_pem_public_key(value.encode("utf-8"))
    except Exception as e:
        return f"'public_key' is not a loadable RSA public key: {e}"
    return None


def _validate_signature(value: Any) -> str | None:
    if not isinstance(value, str):
        return f"'signature' must be a string, got {type(value).__name__}"
    if len(value) < 100:
        return f"'signature' is suspiciously short ({len(value)} chars) — likely truncated"
    try:
        decoded = base64.b64decode(value)
        if len(decoded) < 128:
            return f"'signature' decoded length {len(decoded)} bytes — too short for RSA-2048"
    except Exception:
        return "'signature' is not valid base64"
    return None


def _validate_metadata(value: Any) -> str | None:
    if not isinstance(value, dict):
        return f"'metadata' must be a dict, got {type(value).__name__}"
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Required field registry
# ─────────────────────────────────────────────────────────────────────────────

_REQUIRED_VALIDATORS = {
    "uuid":       _validate_uuid,
    "version":    _validate_version,
    "creator":    _validate_creator,
    "timestamp":  _validate_timestamp,
    "image_hash": _validate_image_hash,
    "public_key": _validate_public_key,
    "signature":  _validate_signature,
}

_OPTIONAL_VALIDATORS = {
    "metadata":    _validate_metadata,
    "prompt_hash": lambda v: None,    # any string or None
    "image_name":  lambda v: None,    # informational only
}


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────

def validate_manifest_schema(manifest: dict) -> dict:
    """
    Validate a manifest dict against the ProvenanceAI 1.0 schema.

    Validates:
      - All required fields are present
      - UUID is valid UUID4 format
      - Version is a supported schema version
      - Creator is a non-empty string
      - Timestamp is a valid ISO-8601 datetime
      - image_hash matches 'sha256:<64-hex-chars>' format
      - public_key is a loadable PEM RSA public key
      - signature is non-empty valid base64 of sufficient length
      - metadata is a dict (if present)

    This function validates STRUCTURE only.
    It does NOT verify the cryptographic signature — call
    crypto_engine.verify_signature() separately for that.

    Returns:
        {
            "valid":    bool,
            "errors":   list[str],   # fatal problems — manifest cannot be trusted
            "warnings": list[str],   # non-fatal issues — manifest may still work
        }

    Example usage:
        result = validate_manifest_schema(manifest)
        if not result["valid"]:
            for err in result["errors"]:
                print(f"  ERROR: {err}")
            raise ValueError("Manifest schema validation failed")
    """
    errors:   list[str] = []
    warnings: list[str] = []

    if not isinstance(manifest, dict):
        return {
            "valid":    False,
            "errors":   [f"Manifest must be a dict, got {type(manifest).__name__}"],
            "warnings": [],
        }

    # ── Validate required fields ──────────────────────────────────────────────
    for field, validator in _REQUIRED_VALIDATORS.items():
        if field not in manifest:
            errors.append(f"Required field '{field}' is missing")
            continue

        error = validator(manifest[field])
        if error:
            errors.append(error)

    # ── Validate optional fields if present ───────────────────────────────────
    for field, validator in _OPTIONAL_VALIDATORS.items():
        if field in manifest and manifest[field] is not None:
            error = validator(manifest[field])
            if error:
                warnings.append(error)

    # ── Warn about unexpected fields (not errors — forward compatibility) ──────
    known_fields = set(_REQUIRED_VALIDATORS) | set(_OPTIONAL_VALIDATORS)
    unknown = set(manifest.keys()) - known_fields
    if unknown:
        warnings.append(
            f"Unknown fields present (may be from a newer schema version): "
            f"{sorted(unknown)}"
        )

    # ── Cross-field consistency checks ────────────────────────────────────────
    if "uuid" in manifest and "image_hash" in manifest:
        # The manifest UUID should appear nowhere inside the image_hash
        # (this would be a sign of a coding error, not a security issue)
        pass  # reserved for future cross-field validation

    return {
        "valid":    len(errors) == 0,
        "errors":   errors,
        "warnings": warnings,
    }


def assert_manifest_valid(manifest: dict) -> None:
    """
    Validate a manifest and raise ValueError if it fails schema validation.

    Convenience wrapper for contexts where an exception is preferred
    over a result dict (e.g., during manifest creation).

    Raises:
        ValueError: with a formatted message listing all errors.
    """
    result = validate_manifest_schema(manifest)
    if not result["valid"]:
        error_lines = "\n  ".join(result["errors"])
        raise ValueError(
            f"Manifest schema validation failed:\n  {error_lines}"
        )
