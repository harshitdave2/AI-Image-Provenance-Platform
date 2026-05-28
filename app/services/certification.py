"""
app/services/certification.py
──────────────────────────────
Business logic for the image certification pipeline.

This is the orchestration layer between the Flask API routes and the
low-level provenance engine (provenance_system package).

Responsibilities:
  1. Validate uploaded file (type, size, readability)
  2. Save the raw upload to uploads/
  3. Call embed_and_register() — the authoritative correct-order pipeline:
       embed watermark → hash watermarked image → create manifest → sign → store
  4. Return a rich result dict for the API response

IMPORT NOTE:
  All provenance engine imports use absolute package imports:
      from provenance_system import watermark_engine
  Never bare (import watermark_engine) — those break with relative imports
  inside the package. See app/__init__.py for the architecture explanation.
"""

import logging
import uuid as uuid_module
from pathlib import Path
from typing import Optional

from flask import current_app

# ── Provenance engine — absolute package imports ──────────────────────────────
from provenance_system import watermark_engine as wm
from provenance_system import database as db_engine

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# File Validation
# ─────────────────────────────────────────────────────────────────────────────

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "bmp", "tiff"}


def _allowed_file(filename: str) -> bool:
    """Check whether the filename has an allowed image extension."""
    return (
        "." in filename and
        filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS
    )


def _validate_upload(file_storage) -> tuple[bool, str]:
    """
    Validate a Werkzeug FileStorage object.

    Returns:
        (is_valid: bool, error_message: str)
    """
    if file_storage is None or file_storage.filename == "":
        return False, "No file provided."

    filename = file_storage.filename
    if not _allowed_file(filename):
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "none"
        return False, (
            f"File type '.{ext}' is not supported. "
            f"Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}."
        )

    # Read a tiny header to detect empty files (does not consume the stream)
    header = file_storage.read(16)
    file_storage.seek(0)

    if len(header) < 4:
        return False, "File appears to be empty."

    return True, ""


# ─────────────────────────────────────────────────────────────────────────────
# Core Certification Pipeline
# ─────────────────────────────────────────────────────────────────────────────

def certify_upload(
    file_storage,
    user_id:  str,
    creator:  str,
    prompt:   Optional[str] = None,
    metadata: Optional[dict] = None,
) -> dict:
    """
    Full certification pipeline for an uploaded image.

    Correct pipeline order (enforced by embed_and_register):
      1. Save raw upload to disk
      2. Embed DCT watermark → write certified PNG
      3. Hash the WATERMARKED image (not the original)
      4. Create manifest with that hash
      5. Sign manifest with RSA-2048 PSS
      6. Store manifest in database
      7. Return result

    Args:
        file_storage: Werkzeug FileStorage from request.files["image"]
        user_id:      Authenticated user ID (from session — not user-supplied)
        creator:      Display name (from authenticated session — not user-supplied)
        prompt:       Optional generation prompt (hashed before storage)
        metadata:     Extra key-value pairs for the manifest

    Returns:
        {
          "success":     bool,
          "error":       str | None,
          "uuid":        str,
          "manifest":    dict,
          "embed_info":  dict,
          "output_path": str,
        }
    """
    # ── Step 1: Validate ──────────────────────────────────────────────────────
    valid, error_msg = _validate_upload(file_storage)
    if not valid:
        return {"success": False, "error": error_msg}

    upload_dir    = Path(current_app.config["UPLOAD_FOLDER"])
    certified_dir = Path(current_app.config["CERTIFIED_FOLDER"])

    # Ensure directories exist
    upload_dir.mkdir(parents=True, exist_ok=True)
    certified_dir.mkdir(parents=True, exist_ok=True)

    # ── Step 2: Save raw upload ───────────────────────────────────────────────
    temp_id      = str(uuid_module.uuid4())
    original_ext = file_storage.filename.rsplit(".", 1)[-1].lower()
    raw_path     = upload_dir / f"raw_{temp_id}.{original_ext}"

    try:
        file_storage.save(str(raw_path))
        logger.info(
            "[certify] Saved upload: %s | size=%d bytes",
            raw_path.name, raw_path.stat().st_size,
        )
    except Exception as exc:
        logger.exception("[certify] Failed to save upload")
        return {"success": False, "error": f"Failed to save uploaded file: {exc}"}

    # ── Steps 3–6: embed_and_register() ──────────────────────────────────────
    # The certified artifact is always PNG to avoid JPEG double-compression
    # (users can verify JPEG derivatives — they just show PARTIALLY_MODIFIED).
    certified_path = certified_dir / f"certified_{temp_id}.png"

    try:
        delta = current_app.config.get("WATERMARK_DELTA", 25.0)
        full_meta = {
            **(metadata or {}),
            "source":            "upload",
            "original_filename": file_storage.filename,
        }

        logger.info(
            "[certify] Starting embed_and_register | input=%s | output=%s | delta=%.1f",
            raw_path.name, certified_path.name, delta,
        )

        result = wm.embed_and_register(
            input_image  = raw_path,
            output_image = certified_path,
            creator      = creator,
            prompt       = prompt,
            metadata     = full_meta,
            delta        = delta,
        )

        logger.info(
            "[certify] embed_and_register success | uuid=%s | psnr=%.1f dB | certified=%s",
            result["uuid"],
            result["embed_info"].get("psnr_db", 0.0),
            certified_path.name,
        )

        # ── Patch the index with user_id + source (embed_and_register doesn't know these) ──
        db_engine.save_manifest(
            uuid           = result["uuid"],
            manifest       = result["manifest"],
            user_id        = user_id,
            source         = "upload",
            certified_path = str(certified_path),
        )

        return {
            "success":     True,
            "error":       None,
            "uuid":        result["uuid"],
            "manifest":    result["manifest"],
            "embed_info":  result["embed_info"],
            "output_path": str(certified_path),
        }

    except Exception as exc:
        logger.exception("[certify] Certification pipeline failed")
        return {"success": False, "error": f"Certification failed: {exc}"}

    finally:
        # Clean up raw upload — we only serve the certified watermarked version
        if raw_path.exists():
            try:
                raw_path.unlink()
            except Exception:
                pass


def certify_generated_image(
    image_path: Path,
    user_id:    str,
    creator:    str,
    prompt:     str,
    metadata:   Optional[dict] = None,
) -> dict:
    """
    Run the certification pipeline on an already-generated image on disk.

    Used by the /generate route after image_gen.py produces the raw image.
    The flow is identical to certify_upload() but skips the upload-save step.

    Args:
        image_path: Path to the generated image (original, pre-watermark)
        user_id:    Authenticated user ID
        creator:    Display label for the creator
        prompt:     The generation prompt (hashed before storage)
        metadata:   Extra context for the manifest

    Returns:
        Same structure as certify_upload().
    """
    certified_dir = Path(current_app.config["CERTIFIED_FOLDER"])
    certified_dir.mkdir(parents=True, exist_ok=True)

    temp_id        = str(uuid_module.uuid4())
    certified_path = certified_dir / f"certified_{temp_id}.png"

    try:
        delta = current_app.config.get("WATERMARK_DELTA", 25.0)
        full_meta = {
            **(metadata or {}),
            "source": "generate",
        }

        logger.info(
            "[certify/gen] Starting embed_and_register | input=%s | output=%s",
            image_path.name, certified_path.name,
        )

        result = wm.embed_and_register(
            input_image  = image_path,
            output_image = certified_path,
            creator      = creator,
            prompt       = prompt,
            metadata     = full_meta,
            delta        = delta,
        )

        logger.info(
            "[certify/gen] Success | uuid=%s | psnr=%.1f dB",
            result["uuid"], result["embed_info"].get("psnr_db", 0.0),
        )

        db_engine.save_manifest(
            uuid           = result["uuid"],
            manifest       = result["manifest"],
            user_id        = user_id,
            source         = "generate",
            certified_path = str(certified_path),
        )

        return {
            "success":     True,
            "error":       None,
            "uuid":        result["uuid"],
            "manifest":    result["manifest"],
            "embed_info":  result["embed_info"],
            "output_path": str(certified_path),
        }

    except Exception as exc:
        logger.exception("[certify/gen] Generation certification failed")
        return {"success": False, "error": f"Certification failed: {exc}"}

    finally:
        # Clean up the raw generated image — we keep only the certified version
        if image_path.exists():
            try:
                image_path.unlink()
            except Exception:
                pass
