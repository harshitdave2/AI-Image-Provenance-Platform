"""
app/auth/routes.py
------------------
Authentication routes: Google OAuth 2.0 + local email/password fallback.

Route map:
  GET  /auth/login          → Render login page (HTML)
  POST /auth/login          → Handle email/password login
  POST /auth/register       → Create a new local account
  GET  /auth/google         → Redirect to Google OAuth consent screen
  GET  /auth/google/callback → Exchange code for token, create session
  GET  /auth/logout         → Clear session, redirect to login

Design decisions:
  - Google OAuth is the preferred path (more trustworthy identity).
  - Local email/password is a fallback for demos without OAuth setup.
  - User identity is NEVER typed manually into a form field that
    becomes the creator label — it always comes from the session.
  - Session stores only safe, non-sensitive fields (no password hash).
"""

import os
import secrets
from functools import wraps

from flask import (
    Blueprint, render_template, request, redirect, url_for,
    session, flash, current_app, jsonify
)

auth_bp = Blueprint("auth", __name__)


# ── Auth decorator — use this on any route requiring login ────────────────────

def login_required(f):
    """
    Decorator that redirects to /auth/login if the user is not authenticated.
    API endpoints (path starts with /api/) get a 401 JSON response instead.
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            if request.path.startswith("/api/"):
                return jsonify({"error": "unauthenticated",
                                "message": "Login required."}), 401
            return redirect(url_for("auth.login", next=request.url))
        return f(*args, **kwargs)
    return decorated


def get_current_user() -> dict | None:
    """
    Return the current user's session dict, or None if not logged in.
    The dict has: user_id, email, display_name, avatar_url, provider.
    """
    if "user_id" not in session:
        return None
    return {
        "user_id":      session["user_id"],
        "email":        session.get("email", ""),
        "display_name": session.get("display_name", ""),
        "avatar_url":   session.get("avatar_url", ""),
        "provider":     session.get("provider", "local"),
    }


# ── Helper: set session from user object ──────────────────────────────────────

def _set_session(user):
    """Populate Flask session from a User model instance."""
    session.permanent = True
    session.update(user.to_session_dict())


# ══════════════════════════════════════════════════════════════════════════════
# Local Auth Routes
# ══════════════════════════════════════════════════════════════════════════════

@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """
    GET  → Render login page.
    POST → Validate credentials, set session, redirect to dashboard.
    """
    from app.models import User

    # Already logged in?
    if "user_id" in session:
        return redirect(url_for("views.dashboard"))

    google_enabled = current_app.config.get("GOOGLE_OAUTH_ENABLED", False)

    if request.method == "POST":
        email    = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email or not password:
            flash("Email and password are required.", "error")
            return render_template("login.html", google_enabled=google_enabled)

        user = User.get_by_email(email)
        if user is None or not user.verify_password(password):
            flash("Invalid email or password.", "error")
            return render_template("login.html", google_enabled=google_enabled)

        _set_session(user)
        next_url = request.args.get("next") or url_for("views.dashboard")
        return redirect(next_url)

    return render_template("login.html", google_enabled=google_enabled)


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Create a new local account."""
    from app.models import User

    if "user_id" in session:
        return redirect(url_for("views.dashboard"))

    google_enabled = current_app.config.get("GOOGLE_OAUTH_ENABLED", False)

    if request.method == "POST":
        email        = request.form.get("email", "").strip().lower()
        password     = request.form.get("password", "")
        display_name = request.form.get("display_name", "").strip()
        confirm      = request.form.get("confirm_password", "")

        errors = []
        if not email or "@" not in email:
            errors.append("A valid email address is required.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")

        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("login.html", register=True,
                                   google_enabled=google_enabled)

        try:
            user = User.create_local(email, password, display_name)
            _set_session(user)
            flash("Account created! Welcome to the Provenance Platform.", "success")
            return redirect(url_for("views.dashboard"))
        except ValueError as e:
            flash(str(e), "error")
            return render_template("login.html", register=True,
                                   google_enabled=google_enabled)

    return render_template("login.html", register=True,
                           google_enabled=google_enabled)


@auth_bp.route("/logout")
def logout():
    """Clear the session and redirect to login."""
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))


# ══════════════════════════════════════════════════════════════════════════════
# Google OAuth 2.0 Routes
# ══════════════════════════════════════════════════════════════════════════════

def _get_google_oauth():
    """
    Build the Authlib OAuth registry with Google configured.
    Returns None if Google OAuth credentials are not set.
    """
    client_id     = current_app.config.get("GOOGLE_OAUTH_CLIENT_ID")
    client_secret = current_app.config.get("GOOGLE_OAUTH_CLIENT_SECRET")

    if not client_id or not client_secret:
        return None

    # Import authlib here so the app doesn't crash if it's not installed
    # and Google OAuth isn't being used.
    try:
        from authlib.integrations.flask_client import OAuth
        oauth = OAuth(current_app)
        oauth.register(
            name="google",
            client_id=client_id,
            client_secret=client_secret,
            server_metadata_url=(
                "https://accounts.google.com/.well-known/openid-configuration"
            ),
            client_kwargs={
                "scope": "openid email profile",
                "prompt": "select_account",
            },
        )
        return oauth.google
    except ImportError:
        current_app.logger.warning(
            "authlib not installed — Google OAuth unavailable. "
            "Install with: pip install authlib"
        )
        return None


@auth_bp.route("/google")
def google_login():
    """Redirect the user to Google's OAuth consent screen."""
    google = _get_google_oauth()
    if google is None:
        flash("Google OAuth is not configured.", "error")
        return redirect(url_for("auth.login"))

    # Generate a CSRF state token
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state

    redirect_uri = url_for("auth.google_callback", _external=True)
    return google.authorize_redirect(redirect_uri, state=state)


@auth_bp.route("/google/callback")
def google_callback():
    """
    Google redirects here after the user approves or denies access.
    Exchange the authorization code for an access token, fetch user
    info, and create/update the user session.
    """
    from app.models import User

    google = _get_google_oauth()
    if google is None:
        flash("Google OAuth is not configured.", "error")
        return redirect(url_for("auth.login"))

    # Verify CSRF state
    returned_state = request.args.get("state")
    expected_state = session.pop("oauth_state", None)
    if returned_state != expected_state:
        flash("OAuth state mismatch — possible CSRF attack.", "error")
        return redirect(url_for("auth.login"))

    # Check for user denial
    if "error" in request.args:
        flash("Google login was denied or cancelled.", "warning")
        return redirect(url_for("auth.login"))

    try:
        token     = google.authorize_access_token()
        user_info = token.get("userinfo") or google.userinfo()
    except Exception as exc:
        current_app.logger.exception("Google OAuth callback failed")
        flash("Google login failed. Please try again.", "error")
        return redirect(url_for("auth.login"))

    user = User.from_google(user_info)
    _set_session(user)

    next_url = request.args.get("next") or url_for("views.dashboard")
    return redirect(next_url)
