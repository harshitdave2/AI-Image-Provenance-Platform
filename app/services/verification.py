"""
app/services/verification.py
─────────────────────────────
Verification service — wraps verification_engine.verify_image() with:
  - File validation and temp-file management
  - Display metadata enrichment (labels, CSS classes, human-readable text)
  - QR code generation for manifests
  - Consistent error normalization

IMPORT NOTE:
  Uses absolute package import: from provenance_system import verification_engine
  See app/__init__.py for the full import architecture explanation.
"""

import logging
import tempfile
from pathlib import Path
from typing import Optional

# ── Provenance engine — absolute package import ───────────────────────────────
from provenance_system import verification_engine as ve

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Status display metadata
# ─────────────────────────────────────────────────────────────────────────────

STATUS_META = {
    "AUTHENTIC": {
        "label":       "Authentic",
        "icon":        "shield-check",
        "css_class":   "status-authentic",
        "description": (
            "This image is the original certified artifact. "
            "Watermark, cryptographic signature, and SHA-256 hash all verified."
        ),
        "color": "#10b981",  # emerald
    },
    "PARTIALLY_MODIFIED": {
        "label":       "Partially Modified",
        "icon":        "shield-exclamation",
        "css_class":   "status-partial",
        "description": (
            "Provenance is confirmed but the image has been modified since certification. "
            "Common causes: JPEG re-compression, brightness/contrast adjustment, "
            "social media re-encoding. The creator identity is still cryptographically proven."
        ),
        "color": "#f59e0b",  # amber
    },
    "TAMPERED": {
        "label":       "Tampered",
        "icon":        "shield-x",
        "css_class":   "status-tampered",
        "description": (
            "Cryptographic verification failed. The manifest signature is invalid or "
            "the watermark UUID is not in the provenance database. "
            "The image may have been forged or the manifest altered."
        ),
        "color": "#ef4444",  # red
    },
    "NO_WATERMARK": {
        "label":       "No Watermark",
        "icon":        "question-mark-circle",
        "css_class":   "status-none",
        "description": (
            "No valid DCT watermark was detected. This image was either never certified "
            "by this platform, or the watermark was destroyed by heavy processing "
            "(extreme JPEG compression, heavy cropping, rotation)."
        ),
        "color": "#64748b",  # slate
    },
    "ERROR": {
        "label":       "Error",
        "icon":        "exclamation-circle",
        "css_class":   "status-error",
        "description": "A technical error occurred during verification.",
        "color": "#ef4444",
    },
}


# ─────────────────────────────────────────────────────────────────────────────
# Result Enrichment
# ─────────────────────────────────────────────────────────────────────────────

def _enrich_result(raw_result: dict) -> dict:
    """
    Add display metadata to a raw verification_engine result dict.

    Adds:
      status_meta       — dict with label, icon, CSS class, description, color
      confidence_pct    — confidence as 0–100 integer for progress bars
      confidence_label  — "High" / "Medium" / "Low"
      diagnosis         — human-readable cause attribution
    """
    status = raw_result.get("status", "ERROR")
    meta   = STATUS_META.get(status, STATUS_META["ERROR"])

    conf     = float(raw_result.get("confidence", 0.0))
    conf_pct = int(round(conf * 100))

    if conf >= 0.75:
        conf_label = "High"
    elif conf >= 0.40:
        conf_label = "Medium"
    else:
        conf_label = "Low"

    # Build a human-readable diagnosis from extraction details
    diagnosis = _build_diagnosis(raw_result)

    return {
        **raw_result,
        "status_meta":      meta,
        "confidence_pct":   conf_pct,
        "confidence_label": conf_label,
        "diagnosis":        diagnosis,
    }


def _build_diagnosis(result: dict) -> dict:
    """
    Build a structured diagnosis block from a verification result.

    Provides cause attribution and recommendation based on BER, hash match,
    CRC status, and signature validity.
    """
    status    = result.get("status", "ERROR")
    ext       = result.get("extraction", {})
    ber       = ext.get("bit_error_pct")
    crc_ok    = ext.get("crc_ok", False)
    magic_ok  = ext.get("magic_ok", False)
    hash_match = result.get("hash_match", False)
    sig_valid  = result.get("signature_valid", False)

    # ── Determine likely degradation cause from BER ───────────────────────────
    if ber is None:
        degradation_hint = "No watermark signal detected."
    elif ber < 2.0:
        degradation_hint = "Watermark survived cleanly. Image is likely an exact PNG copy."
    elif ber < 10.0:
        degradation_hint = (
            f"Low bit error rate ({ber:.1f}%). "
            "Consistent with JPEG quality 80-90 or minor brightness adjustment."
        )
    elif ber < 25.0:
        degradation_hint = (
            f"Moderate bit error rate ({ber:.1f}%). "
            "Consistent with JPEG quality 60-80, resize, or screenshot."
        )
    else:
        degradation_hint = (
            f"High bit error rate ({ber:.1f}%). "
            "Heavy processing detected — aggressive JPEG, resize, or partial crop."
        )

    # ── Status-specific diagnosis ─────────────────────────────────────────────
    if status == "AUTHENTIC":
        summary = "All provenance checks passed."
        likely_cause = "Image is the bit-exact certified watermarked artifact."
        recommendation = "No action needed. Provenance is fully verified."

    elif status == "PARTIALLY_MODIFIED":
        summary = "Identity confirmed, pixel content modified."
        likely_cause = degradation_hint
        recommendation = (
            "If authenticity is critical, request the original certified PNG "
            "from the creator. JPEG derivatives of certified images always "
            "show this status due to re-compression."
        )

    elif status == "TAMPERED":
        if not sig_valid and result.get("manifest_found"):
            likely_cause = (
                "The manifest signature is cryptographically invalid. "
                "The manifest fields may have been altered after signing."
            )
        elif not result.get("manifest_found") and result.get("uuid"):
            likely_cause = (
                f"Watermark extracted UUID {result.get('uuid', '')[:18]}... "
                "but no matching manifest found in the database. "
                "The image may be from a different platform or the database is incomplete."
            )
        else:
            likely_cause = "Cryptographic verification failed — see raw result for details."
        summary = "Cryptographic verification failed."
        recommendation = (
            "Do not trust this image as certified. Contact the claimed creator "
            "for the original certified artifact."
        )

    elif status == "NO_WATERMARK":
        if not magic_ok:
            likely_cause = (
                "No watermark sync word (MAGIC bytes) detected. "
                "The image was likely never watermarked by this platform, "
                "or heavy processing destroyed the DCT payload entirely."
            )
        else:
            likely_cause = (
                "Watermark MAGIC found but payload is unreadable "
                f"(CRC {'valid' if crc_ok else 'INVALID'}). "
                "Likely cause: extreme JPEG compression or heavy cropping."
            )
        summary = "No valid provenance watermark detected."
        recommendation = (
            "Verify that you are uploading the certified PNG, not a "
            "preview image or screenshot. If this IS the certified artifact, "
            "the watermark may have been destroyed by heavy post-processing."
        )

    else:
        summary = "Verification could not be completed."
        likely_cause = result.get("reason", "Unknown error.")
        recommendation = "Try again with the original certified PNG."

    return {
        "summary":           summary,
        "likely_cause":      likely_cause,
        "degradation_hint":  degradation_hint if ber is not None else None,
        "recommendation":    recommendation,
        "ber":               ber,
        "crc_ok":            crc_ok,
        "magic_ok":          magic_ok,
    }


def _make_error_result(reason: str) -> dict:
    """Construct a normalized error result dict."""
    return _enrich_result({
        "status":          "ERROR",
        "watermark_valid": False,
        "signature_valid": False,
        "hash_match":      False,
        "confidence":      0.0,
        "uuid":            None,
        "creator":         None,
        "timestamp":       None,
        "wm_version":      None,
        "reason":          reason,
        "extraction":      {},
        "manifest_found":  False,
        "verified_at":     "",
    })


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────

def verify_file_storage(file_storage) -> dict:
    """
    Verify a Werkzeug FileStorage uploaded image.

    Saves to a temporary file, runs the full verification pipeline, then cleans up.
    """
    if file_storage is None or file_storage.filename == "":
        return _make_error_result("No file was uploaded.")

    filename = file_storage.filename
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "png"

    with tempfile.NamedTemporaryFile(
        suffix=f".{ext}",
        delete=False,
        prefix="verify_",
    ) as tmp:
        tmp_path = Path(tmp.name)

    try:
        file_storage.save(str(tmp_path))
        logger.info(
            "[verify] Saved upload for verification: %s (%d bytes)",
            tmp_path.name, tmp_path.stat().st_size,
        )
        return verify_path(tmp_path)
    except Exception as exc:
        logger.exception("[verify] Failed to save or verify uploaded file")
        return _make_error_result(f"Failed to process uploaded file: {exc}")
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


def verify_path(image_path: Path) -> dict:
    """
    Verify an image at a known filesystem path.

    Used for: CLI tools, re-verifying certified images, internal testing.
    """
    try:
        logger.info("[verify] Running verify_image on: %s", image_path)
        raw    = ve.verify_image(image_path)
        result = _enrich_result(raw)
        logger.info(
            "[verify] Result: status=%s uuid=%s confidence=%.1f%%",
            result["status"],
            result.get("uuid", "N/A"),
            result["confidence_pct"],
        )
        return result
    except Exception as exc:
        logger.exception("[verify] Unexpected error during verification")
        return _make_error_result(f"Verification engine error: {exc}")


def generate_qr_code(verification_url: str) -> Optional[str]:
    """
    Generate a QR code PNG for a verification URL.

    Returns base64-encoded PNG data URI (embeddable in HTML img src),
    or None if the qrcode library is not installed.
    """
    try:
        import qrcode
        import io
        import base64

        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=8,
            border=2,
        )
        qr.add_data(verification_url)
        qr.make(fit=True)

        img = qr.make_image(fill_color="#0a0e1a", back_color="#ffffff")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
        return f"data:image/png;base64,{b64}"

    except ImportError:
        logger.debug("qrcode library not installed — QR codes disabled.")
        return None
    except Exception as exc:
        logger.warning("[verify] QR generation failed: %s", exc)
        return None
