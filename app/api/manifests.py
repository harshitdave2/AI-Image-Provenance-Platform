"""
app/api/manifests.py
─────────────────────
REST endpoints for browsing provenance records.

GET /api/manifests          — List manifests (filtered by user)
GET /api/manifest/<uuid>    — Full manifest detail for one UUID
GET /api/history            — Paginated history
"""

from flask import Blueprint, request, jsonify, session

from app.auth import login_required, get_current_user
from provenance_system import database as db_engine

manifests_bp = Blueprint("manifests_api", __name__)


@manifests_bp.route("/manifests", methods=["GET"])
@login_required
def list_manifests():
    """
    List manifests for the current user.

    Query params:
      limit  (int, default 50)  — Max number of results
      all    (bool, default 0)  — If 1, return all manifests (admin view)

    Response 200:
      { "manifests": [ {uuid, created_at, creator, image_name, source}, ... ] }
    """
    user     = get_current_user()
    limit    = min(int(request.args.get("limit", 50)), 200)
    show_all = request.args.get("all", "0") == "1"

    if show_all:
        entries = db_engine.list_manifests(limit=limit)
    else:
        entries = db_engine.list_manifests(user_id=user["user_id"], limit=limit)

    return jsonify({"manifests": entries, "count": len(entries)}), 200


@manifests_bp.route("/manifest/<uuid_str>", methods=["GET"])
def get_manifest(uuid_str: str):
    """
    Return the full signed manifest for a UUID.
    Public endpoint — no login required.

    Response 200:
      Full manifest dict + index metadata

    Response 404:
      { "error": "Manifest not found." }
    """
    manifest = db_engine.load_manifest(uuid_str)
    if manifest is None:
        return jsonify({"error": "Manifest not found."}), 404

    meta = db_engine.get_manifest_meta(uuid_str) or {}

    return jsonify({
        "manifest": manifest,
        "meta": {k: v for k, v in meta.items()
                 if k not in ("certified_path",)},  # don't expose internal paths
    }), 200


@manifests_bp.route("/history", methods=["GET"])
@login_required
def history():
    """
    Paginated provenance history for the current user.

    Query params:
      page   (int, default 1)
      limit  (int, default 20, max 100)

    Response 200:
      { "entries": [...], "page": 1, "limit": 20, "total": 47, "pages": 3 }
    """
    user  = get_current_user()
    page  = max(1, int(request.args.get("page", 1)))
    limit = min(int(request.args.get("limit", 20)), 100)

    all_entries  = db_engine.list_manifests(user_id=user["user_id"], limit=1000)
    total        = len(all_entries)
    start        = (page - 1) * limit
    page_entries = all_entries[start: start + limit]

    return jsonify({
        "entries": page_entries,
        "page":    page,
        "limit":   limit,
        "total":   total,
        "pages":   (total + limit - 1) // limit if total else 1,
    }), 200
