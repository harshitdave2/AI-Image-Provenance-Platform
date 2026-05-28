"""
app/api/certify.py
------------------
API endpoints for image certification (upload + generate).

POST /api/upload    — Upload an image, certify it, return manifest
POST /api/generate  — Generate an image from a prompt, certify it
GET  /api/download/<uuid> — Download the certified watermarked image
"""

import uuid as uuid_module
from pathlib import Path

from flask import (
    Blueprint, request, jsonify, send_file, current_app, session
)

from app.auth import login_required, get_current_user
from app.services import (
    certify_upload, certify_generated_image, generate_image
)
from provenance_system import database as db_engine


certify_bp = Blueprint("certify", __name__)


@certify_bp.route("/upload", methods=["POST"])
@login_required
def upload():
    """
    Upload an image and certify it.

    Form data:
      image   (file, required)  — Image file to certify
      prompt  (str, optional)   — Generation prompt if applicable
      metadata (JSON str, optional) — Extra context

    Response 200:
      {
        "success":  true,
        "uuid":     "...",
        "creator":  "...",
        "timestamp": "...",
        "embed_info": { psnr_db, capacity_pct, ... },
        "download_url": "/api/download/<uuid>"
      }

    Response 400:
      { "success": false, "error": "..." }
    """
    user  = get_current_user()
    file  = request.files.get("image")
    prompt = request.form.get("prompt", "").strip() or None

    # Parse optional JSON metadata from form
    import json
    try:
        extra_meta = json.loads(request.form.get("metadata", "{}"))
    except (json.JSONDecodeError, TypeError):
        extra_meta = {}

    result = certify_upload(
        file_storage = file,
        user_id      = user["user_id"],
        creator      = user["display_name"] or user["email"],
        prompt       = prompt,
        metadata     = extra_meta,
    )

    if not result["success"]:
        return jsonify({"success": False, "error": result["error"]}), 400

    manifest = result["manifest"]
    return jsonify({
        "success":      True,
        "uuid":         result["uuid"],
        "creator":      manifest.get("creator"),
        "timestamp":    manifest.get("timestamp"),
        "image_hash":   manifest.get("image_hash", "")[:30] + "...",
        "embed_info":   result["embed_info"],
        "download_url": f"/api/download/{result['uuid']}",
    }), 200


@certify_bp.route("/generate", methods=["POST"])
@login_required
def generate():
    """
    Generate an AI image from a prompt, certify it, and return the manifest.

    JSON body:
      {
        "prompt":   "A futuristic city at night",  (required)
        "model":    "dall-e-3",                     (optional, default: synthetic)
        "metadata": {}                              (optional)
      }

    Response 200:
      Same shape as /api/upload response.

    Response 400:
      { "success": false, "error": "..." }
    """
    user = get_current_user()
    data = request.get_json(silent=True) or {}

    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"success": False, "error": "Prompt is required."}), 400

    extra_meta = data.get("metadata", {})

    # Temporary path for the generated image (before certification moves it)
    temp_id  = str(uuid_module.uuid4())
    upload_dir = Path(current_app.config["UPLOAD_FOLDER"])
    gen_path   = upload_dir / f"gen_{temp_id}.png"

    # Generate the image
    gen_result = generate_image(
        prompt          = prompt,
        output_path     = gen_path,
        openai_key      = current_app.config.get("OPENAI_API_KEY") or None,
        replicate_token = current_app.config.get("REPLICATE_API_TOKEN") or None,
    )

    if not gen_result["success"]:
        return jsonify({
            "success": False,
            "error": gen_result.get("error", "Image generation failed.")
        }), 500

    # Certify the generated image
    result = certify_generated_image(
        image_path = gen_path,
        user_id    = user["user_id"],
        creator    = user["display_name"] or user["email"],
        prompt     = prompt,
        metadata   = {
            **extra_meta,
            "generation_backend": gen_result["backend"],
        },
    )

    if not result["success"]:
        return jsonify({"success": False, "error": result["error"]}), 500

    manifest = result["manifest"]
    return jsonify({
        "success":            True,
        "uuid":               result["uuid"],
        "creator":            manifest.get("creator"),
        "timestamp":          manifest.get("timestamp"),
        "image_hash":         manifest.get("image_hash", "")[:30] + "...",
        "embed_info":         result["embed_info"],
        "generation_backend": gen_result["backend"],
        "download_url":       f"/api/download/{result['uuid']}",
    }), 200


@certify_bp.route("/download/<uuid_str>", methods=["GET"])
@login_required
def download(uuid_str: str):
    """
    Download the certified (watermarked) image for a given UUID.

    The file is served as an attachment with a descriptive filename.
    Only the user who certified the image (or any logged-in user) can download.
    """
    # Look up where the certified file is stored
    meta = db_engine.get_manifest_meta(uuid_str)
    if meta is None:
        return jsonify({"error": "UUID not found in database."}), 404

    certified_path = meta.get("certified_path", "")
    if not certified_path or not Path(certified_path).exists():
        # Fallback: look in the certified directory directly
        certified_dir = Path(current_app.config["CERTIFIED_FOLDER"])
        # Try to find any file that contains the UUID prefix
        matches = list(certified_dir.glob(f"*{uuid_str[:8]}*.png"))
        if not matches:
            return jsonify({"error": "Certified image file not found on disk."}), 404
        certified_path = str(matches[0])

    path = Path(certified_path)
    if not path.exists():
        return jsonify({"error": "Certified image file not found on disk."}), 404

    image_name = meta.get("image_name", f"certified_{uuid_str[:8]}.png")
    download_name = f"certified_{image_name}"

    return send_file(
        str(path),
        mimetype="image/png",
        as_attachment=True,
        download_name=download_name,
    )
