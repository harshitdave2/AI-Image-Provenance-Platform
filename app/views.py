"""
app/views.py
------------
HTML page routes (server-rendered Jinja2 templates).

These routes serve the browser-facing UI. The actual data operations
are handled by the /api/* blueprint — these views just render the shell.
"""

from flask import (
    Blueprint, render_template, redirect, url_for, session, request
)
from app.auth import login_required, get_current_user
from provenance_system import database as db_engine

views_bp = Blueprint("views", __name__)


def _user_context():
    """Return the current user dict for template injection."""
    return get_current_user() or {}


@views_bp.route("/")
def index():
    """Root — redirect to dashboard if logged in, else to login."""
    if "user_id" in session:
        return redirect(url_for("views.dashboard"))
    return redirect(url_for("auth.login"))


@views_bp.route("/dashboard")
@login_required
def dashboard():
    """Main dashboard — recent certifications and summary stats."""
    user = _user_context()
    recent = db_engine.list_manifests(user_id=user["user_id"], limit=6)

    # Basic stats
    all_entries = db_engine.list_manifests(user_id=user["user_id"], limit=1000)
    stats = {
        "total":    len(all_entries),
        "uploads":  sum(1 for e in all_entries if e.get("source") == "upload"),
        "generated": sum(1 for e in all_entries if e.get("source") == "generate"),
    }

    return render_template("dashboard.html",
                           user=user, recent=recent, stats=stats)


@views_bp.route("/upload")
@login_required
def upload_page():
    """Upload and certify an image."""
    return render_template("upload.html", user=_user_context())


@views_bp.route("/generate")
@login_required
def generate_page():
    """Generate an AI image from a prompt and certify it."""
    from flask import current_app
    openai_configured    = bool(current_app.config.get("OPENAI_API_KEY"))
    replicate_configured = bool(current_app.config.get("REPLICATE_API_TOKEN"))

    return render_template("generate.html",
                           user=_user_context(),
                           openai_configured=openai_configured,
                           replicate_configured=replicate_configured)


@views_bp.route("/verify")
def verify_page():
    """Verify the provenance of any image."""
    return render_template("verify.html", user=_user_context())


@views_bp.route("/history")
@login_required
def history_page():
    """Provenance history table."""
    return render_template("history.html", user=_user_context())


@views_bp.route("/manifest/<uuid_str>")
def manifest_detail(uuid_str: str):
    """Full provenance detail page for one UUID."""
    manifest = db_engine.load_manifest(uuid_str)
    if manifest is None:
        return render_template("error.html", code=404,
                               message=f"No manifest found for UUID: {uuid_str}"), 404

    meta = db_engine.get_manifest_meta(uuid_str) or {}
    return render_template("manifest_detail.html",
                           user=_user_context(),
                           manifest=manifest,
                           meta=meta,
                           uuid=uuid_str)
