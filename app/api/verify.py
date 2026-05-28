"""
app/api/verify.py
-----------------
POST /api/verify — Upload any image and verify its provenance.

This endpoint is intentionally public (no login_required) because:
  - Anyone should be able to verify any image's authenticity.
  - Requiring login would undermine the openness of the provenance system.
  - No user data is written — it's a pure read operation.
"""

from flask import Blueprint, request, jsonify, url_for
from app.services import verify_file_storage, generate_qr_code

verify_bp = Blueprint("verify_api", __name__)


@verify_bp.route("/verify", methods=["POST"])
def verify():
    """
    Verify the provenance of an uploaded image.

    Form data:
      image  (file, required) — Any image to check for watermark

    Response 200:
      {
        "status":           "AUTHENTIC" | "PARTIALLY_MODIFIED" | "TAMPERED"
                            | "NO_WATERMARK" | "ERROR",
        "watermark_valid":  bool,
        "signature_valid":  bool,
        "hash_match":       bool,
        "confidence":       0.0–1.0,
        "confidence_pct":   0–100,
        "confidence_label": "High" | "Medium" | "Low",
        "uuid":             str | null,
        "creator":          str | null,
        "timestamp":        str | null,
        "reason":           str,
        "manifest_found":   bool,
        "verified_at":      str,
        "qr_code":          "data:image/png;base64,..." | null,
        "manifest_url":     "/api/manifest/<uuid>" | null,
        "status_meta": {
            "label": str, "css_class": str, "color": str, "description": str
        }
      }

    Response 400:
      { "error": "No file uploaded." }
    """
    file = request.files.get("image")
    if file is None:
        return jsonify({"error": "No image file uploaded."}), 400

    result = verify_file_storage(file)

    # Add convenience fields for the frontend
    extracted_uuid = result.get("uuid")
    manifest_url   = None
    qr_data        = None

    if extracted_uuid:
        manifest_url = url_for("manifests_api.get_manifest",
                               uuid_str=extracted_uuid, _external=False)
        verify_url   = url_for("views.verify_page", _external=True)
        qr_data      = generate_qr_code(f"{verify_url}?uuid={extracted_uuid}")

    result["manifest_url"] = manifest_url
    result["qr_code"]      = qr_data

    return jsonify(result), 200
