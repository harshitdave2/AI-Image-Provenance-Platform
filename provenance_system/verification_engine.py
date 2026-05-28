"""
verification_engine.py
──────────────────────
Full image provenance verification pipeline.

Given any image, this module:
  1. Extracts the DCT watermark → UUID
  2. Looks up the signed manifest in the database
  3. Verifies the RSA-PSS digital signature on the manifest
  4. Compares the current image's SHA-256 hash against the manifest's stored hash
  5. Combines all signals into a structured verdict with confidence score

STATUS DEFINITIONS
══════════════════
  AUTHENTIC
    All checks pass. The image is exactly the certified watermarked original.
    Watermark found ∧ signature valid ∧ hash matches.

  PARTIALLY_MODIFIED
    Identity is confirmed but the image has been altered since certification.
    Watermark found ∧ signature valid ∧ hash mismatch.
    Common cause: JPEG re-compression, brightness adjustment, caption overlay.
    The image's provenance is known but authenticity is not guaranteed.

  TAMPERED
    Cryptographic verification failed.
    Watermark found ∧ (signature invalid ∨ manifest not in DB).
    Someone may have forged or removed provenance data.

  NO_WATERMARK
    No valid watermark was detected. Either the image was never watermarked,
    or it has been so heavily processed that the watermark was destroyed.

  ERROR
    A technical problem prevented verification (missing keys, corrupt file, etc.)

CONFIDENCE SCORE
════════════════
  A float 0.0–1.0 combining:
    - Watermark extraction confidence (BER-based)
    - Signature validity
    - Hash match

  Interpretation:
    1.0         → perfect AUTHENTIC
    0.7–0.99    → AUTHENTIC with minor extraction noise
    0.4–0.69    → PARTIALLY_MODIFIED (identity known, content changed)
    0.1–0.39    → TAMPERED or poor watermark survival
    0.0         → NO_WATERMARK or ERROR
"""

from __future__ import annotations

from pathlib import Path
from datetime import datetime, timezone

from . import crypto_engine
from . import database
from . import watermark_engine as wm


# ══════════════════════════════════════════════════════════════════════════════
# Status constants
# ══════════════════════════════════════════════════════════════════════════════

class Status:
    AUTHENTIC           = "AUTHENTIC"
    PARTIALLY_MODIFIED  = "PARTIALLY_MODIFIED"
    TAMPERED            = "TAMPERED"
    NO_WATERMARK        = "NO_WATERMARK"
    ERROR               = "ERROR"


# ══════════════════════════════════════════════════════════════════════════════
# Internal helpers
# ══════════════════════════════════════════════════════════════════════════════

def _build_result(
    status:           str,
    watermark_valid:  bool,
    signature_valid:  bool,
    hash_match:       bool,
    confidence:       float,
    uuid:             str | None  = None,
    manifest:         dict | None = None,
    extraction_detail: dict | None = None,
    reason:           str          = "",
) -> dict:
    """
    Construct the canonical verification result dictionary.

    Every code path returns this exact shape — callers can rely on
    all keys being present without defensive get() calls.
    """
    return {
        # ── Verdict ─────────────────────────────────────────────────────────
        "status":            status,
        "watermark_valid":   watermark_valid,
        "signature_valid":   signature_valid,
        "hash_match":        hash_match,
        "confidence":        round(max(0.0, min(1.0, confidence)), 4),

        # ── Provenance info ──────────────────────────────────────────────────
        "uuid":              uuid,
        "creator":           manifest.get("creator")    if manifest else None,
        "timestamp":         manifest.get("timestamp")  if manifest else None,
        "wm_version":        manifest.get("metadata", {}).get("wm_version") if manifest else None,

        # ── Diagnostic details ────────────────────────────────────────────────
        "reason":            reason,
        "extraction":        extraction_detail or {},
        "manifest_found":    manifest is not None,
        "verified_at":       datetime.now(timezone.utc).isoformat(),
    }


def _compute_confidence(
    extraction: dict,
    sig_valid:  bool,
    hash_match: bool,
) -> float:
    """
    Combine sub-signals into a single 0.0–1.0 confidence score.

    Weights:
      Watermark extraction quality  40%
      Signature validity            40%
      Hash match                    20%

    Rationale:
      - Signature is the strongest cryptographic guarantee.
      - Watermark extraction quality (BER) tells us how damaged the image is.
      - Hash match is binary but weighted lower because PARTIALLY_MODIFIED
        is still a useful result (provenance known, content changed).
    """
    # Extraction sub-score (0–1) from BER
    ber         = extraction.get("bit_error_pct", 100.0) / 100.0
    wm_score    = max(0.0, 1.0 - ber * 3.0)   # penalise BER steeply; 33% BER → score=0

    sig_score   = 1.0 if sig_valid  else 0.0
    hash_score  = 1.0 if hash_match else 0.5   # partial credit (not zero — provenance is still known)

    confidence = (
        0.40 * wm_score +
        0.40 * sig_score +
        0.20 * hash_score
    )
    return confidence


# ══════════════════════════════════════════════════════════════════════════════
# Public API
# ══════════════════════════════════════════════════════════════════════════════

def verify_image(image_path: str | Path) -> dict:
    """
    Full provenance verification pipeline for a single image.

    Args:
      image_path: Path to the image to verify.
                  Can be the original watermarked PNG, a JPEG copy,
                  a screenshot, or any derivative.

    Returns:
      Structured result dict (see module docstring for field descriptions):
      {
        "status":           "AUTHENTIC" | "PARTIALLY_MODIFIED" | "TAMPERED"
                            | "NO_WATERMARK" | "ERROR",
        "watermark_valid":  bool,
        "signature_valid":  bool,
        "hash_match":       bool,
        "confidence":       float,   # 0.0–1.0
        "uuid":             str | None,
        "creator":          str | None,
        "timestamp":        str | None,
        "wm_version":       str | None,
        "reason":           str,
        "extraction":       dict,    # raw watermark extraction details
        "manifest_found":   bool,
        "verified_at":      str,     # ISO-8601 UTC timestamp of this check
      }
    """
    image_path = Path(image_path)

    # ── Guard: file must exist ────────────────────────────────────────────────
    if not image_path.exists():
        return _build_result(
            status=Status.ERROR,
            watermark_valid=False, signature_valid=False, hash_match=False,
            confidence=0.0,
            reason=f"File not found: {image_path}",
        )

    # ──────────────────────────────────────────────────────────────────────────
    # STEP 1: Extract watermark
    # ──────────────────────────────────────────────────────────────────────────
    extraction = wm.extract_watermark(image_path)

    if not extraction["found"]:
        return _build_result(
            status=Status.NO_WATERMARK,
            watermark_valid=False, signature_valid=False, hash_match=False,
            confidence=0.0,
            extraction_detail=extraction,
            reason=f"No valid watermark found. {extraction['reason']}",
        )

    extracted_uuid = extraction["uuid"]

    # ──────────────────────────────────────────────────────────────────────────
    # STEP 2: Look up manifest in database
    # ──────────────────────────────────────────────────────────────────────────
    manifest = database.load_manifest(extracted_uuid)

    if manifest is None:
        # Watermark decoded successfully but UUID not in our database.
        # This could mean: different issuer, database not synced, or forged UUID.
        confidence = _compute_confidence(extraction, sig_valid=False, hash_match=False)
        return _build_result(
            status=Status.TAMPERED,
            watermark_valid=True, signature_valid=False, hash_match=False,
            confidence=confidence * 0.2,   # heavy penalty — we can't verify anything
            uuid=extracted_uuid,
            extraction_detail=extraction,
            reason=(
                f"UUID {extracted_uuid} not found in manifest database. "
                "Image may be from a different issuer, or the database is incomplete."
            ),
        )

    # ──────────────────────────────────────────────────────────────────────────
    # STEP 3: Verify RSA-PSS signature on manifest
    # ──────────────────────────────────────────────────────────────────────────
    sig_result  = crypto_engine.verify_signature(manifest)
    sig_valid   = sig_result["valid"]

    # ──────────────────────────────────────────────────────────────────────────
    # STEP 4: Compare current image hash vs manifest's stored hash
    #
    # The manifest stores the hash of the WATERMARKED image (by design — see
    # embed_and_register() in watermark_engine.py).
    # We hash the image_path we were just given and compare.
    #
    # Hash match means the image is bit-for-bit identical to the certified artifact.
    # Hash mismatch means some pixel-level modification has occurred since certification.
    # ──────────────────────────────────────────────────────────────────────────
    current_hash   = crypto_engine.hash_file(image_path)
    stored_hash    = manifest.get("image_hash", "")
    hash_match     = (current_hash == stored_hash) and bool(stored_hash)

    # ──────────────────────────────────────────────────────────────────────────
    # STEP 5: Classify and compute confidence
    # ──────────────────────────────────────────────────────────────────────────
    confidence = _compute_confidence(extraction, sig_valid, hash_match)

    # ── Classification logic ──────────────────────────────────────────────────
    if sig_valid and hash_match:
        status = Status.AUTHENTIC
        reason = (
            f"Image is authentic. Watermark, signature, and hash all verified. "
            f"Creator: {manifest.get('creator', 'unknown')}. "
            f"Certified: {manifest.get('timestamp', 'unknown')}."
        )

    elif sig_valid and not hash_match:
        status = Status.PARTIALLY_MODIFIED
        confidence = confidence * 0.75   # downgrade — identity known but content changed
        reason = (
            f"Provenance confirmed but image has been modified since certification. "
            f"Original creator: {manifest.get('creator', 'unknown')}. "
            f"Stored hash: {stored_hash[:20]}... | "
            f"Current hash: {current_hash[:20]}..."
        )

    else:
        # Signature invalid (manifest tampered with, or wrong key)
        status = Status.TAMPERED
        confidence = confidence * 0.1
        reason = (
            f"Cryptographic verification FAILED. "
            f"Signature check: {sig_result['reason']}. "
            "The manifest may have been altered or signed with a different key."
        )

    return _build_result(
        status=status,
        watermark_valid=True,
        signature_valid=sig_valid,
        hash_match=hash_match,
        confidence=confidence,
        uuid=extracted_uuid,
        manifest=manifest,
        extraction_detail=extraction,
        reason=reason,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Display Helpers
# ══════════════════════════════════════════════════════════════════════════════

_STATUS_ICONS = {
    Status.AUTHENTIC:          "✅  AUTHENTIC",
    Status.PARTIALLY_MODIFIED: "⚠️   PARTIALLY MODIFIED",
    Status.TAMPERED:           "❌  TAMPERED",
    Status.NO_WATERMARK:       "🔍  NO WATERMARK",
    Status.ERROR:              "💥  ERROR",
}

_CONFIDENCE_BARS = [
    (0.90, "██████████"),
    (0.75, "████████░░"),
    (0.55, "██████░░░░"),
    (0.35, "████░░░░░░"),
    (0.15, "██░░░░░░░░"),
    (0.00, "░░░░░░░░░░"),
]

def _confidence_bar(score: float) -> str:
    for threshold, bar in _CONFIDENCE_BARS:
        if score >= threshold:
            return bar
    return "░░░░░░░░░░"


def format_result(result: dict) -> str:
    """
    Return a human-readable multi-line summary of a verification result.
    Suitable for CLI output or log files.
    """
    status = result["status"]
    icon   = _STATUS_ICONS.get(status, status)
    conf   = result["confidence"]
    bar    = _confidence_bar(conf)

    lines = [
        "┌─ Verification Result " + "─" * 30,
        f"│  Status:      {icon}",
        f"│  Confidence:  {bar}  {conf:.1%}",
        "├─ Checks " + "─" * 43,
        f"│  Watermark:   {'✅ Found' if result['watermark_valid'] else '❌ Not found'}",
        f"│  Signature:   {'✅ Valid' if result['signature_valid'] else '❌ Invalid / N/A'}",
        f"│  Hash match:  {'✅ Exact match' if result['hash_match'] else '❌ Mismatch (modified)'}",
        "├─ Provenance " + "─" * 39,
        f"│  UUID:        {result['uuid'] or 'N/A'}",
        f"│  Creator:     {result['creator'] or 'N/A'}",
        f"│  Certified:   {result['timestamp'] or 'N/A'}",
        "├─ Detail " + "─" * 43,
        f"│  {result['reason']}",
    ]

    ext = result.get("extraction", {})
    if ext:
        lines.append(
            f"│  BER: {ext.get('bit_error_pct', '?')}%  |  "
            f"Bits read: {ext.get('raw_bits_read', '?')}  |  "
            f"CRC: {'✅' if ext.get('crc_ok') else '❌'}  |  "
            f"Magic: {'✅' if ext.get('magic_ok') else '❌'}"
        )

    lines.append(f"│  Verified at: {result['verified_at']}")
    lines.append("└" + "─" * 52)
    return "\n".join(lines)


def print_result(result: dict):
    """Print a formatted verification result to stdout."""
    print(format_result(result))
