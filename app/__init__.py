"""
app/__init__.py
─────────────────────────────────────────────────────────────────────────────
Flask application factory.

IMPORT ARCHITECTURE — read this before modifying imports anywhere.
══════════════════════════════════════════════════════════════════

The provenance engine lives in:   <project_root>/provenance_system/
The Flask app lives in:           <project_root>/app/

There is exactly ONE rule for all import consumers:

    sys.path contains the PROJECT ROOT
    ↓
    All code imports via:  from provenance_system import crypto_engine
                           from provenance_system import watermark_engine
                           from provenance_system import verification_engine
                           etc.

    NEVER via bare:        import watermark_engine   ← WRONG (old flat approach)
    NEVER via relative:    from . import manifest    ← only valid INSIDE the package

Inside provenance_system/, modules use relative imports:
    from . import crypto_engine    (within the package — correct)

Outside provenance_system/ (this file, services, API routes, tests):
    from provenance_system import watermark_engine    (absolute — correct)

This ensures:
  - consistent resolution whether called from Flask, CLI, or test runners
  - no sys.path manipulation needed in individual service modules
  - provenance_system/ is a proper, importable package
"""

import sys
import logging
from pathlib import Path
from flask import Flask

from .config import get_config


# ─────────────────────────────────────────────────────────────────────────────
# sys.path — stabilize ONCE here, at the application boundary
# ─────────────────────────────────────────────────────────────────────────────

def _ensure_project_root_in_path():
    """
    Add the PROJECT ROOT to sys.path so that
    `from provenance_system import ...` works from anywhere.

    CRITICAL: We add the PROJECT ROOT, not the provenance_system/ subdirectory.

    Adding provenance_system/ to sys.path would allow bare imports like
    `import watermark_engine`, but then relative imports inside watermark_engine
    (`from . import crypto_engine`) would fail because Python doesn't know
    the module belongs to the `provenance_system` package.

    Adding the PROJECT ROOT allows `from provenance_system import watermark_engine`
    which correctly establishes the package hierarchy for relative imports.
    """
    # __file__ is <project_root>/app/__init__.py
    # .parent      → <project_root>/app/
    # .parent.parent → <project_root>/
    project_root = str(Path(__file__).resolve().parent.parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)


def create_app(config_override=None) -> Flask:
    """
    Create and configure the Flask application.

    Args:
        config_override: Optional config class (e.g. TestingConfig).
                         Useful for testing: create_app(TestingConfig)

    Returns:
        Configured Flask application instance.
    """
    # Stabilize sys.path BEFORE any provenance_system imports occur
    _ensure_project_root_in_path()

    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )

    # ── Load configuration ────────────────────────────────────────────────────
    config_class = config_override or get_config()
    app.config.from_object(config_class)

    # ── Create upload and certified image directories ─────────────────────────
    config_class.ensure_dirs()

    # ── Initialize the user database (idempotent — safe on every startup) ─────
    _init_database()

    # ── Configure logging ─────────────────────────────────────────────────────
    _configure_logging(app)

    # ── Register blueprints ───────────────────────────────────────────────────
    _register_blueprints(app)

    # ── Register error handlers ───────────────────────────────────────────────
    _register_error_handlers(app)

    app.logger.info(
        "Provenance Platform started | env=%s | google_oauth=%s",
        app.config.get("FLASK_ENV", "development"),
        app.config.get("GOOGLE_OAUTH_ENABLED", False),
    )

    return app


def _init_database():
    """Initialize SQLite user database (idempotent)."""
    from provenance_system import database as db_engine
    db_engine.init_user_db()


def _configure_logging(app: Flask):
    """Configure structured logging for the application."""
    level = logging.DEBUG if app.config.get("DEBUG") else logging.INFO
    logging.basicConfig(
        level=level,
        format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )


def _register_blueprints(app: Flask):
    """Register all URL blueprints."""
    from .auth.routes   import auth_bp
    from .api.certify   import certify_bp
    from .api.verify    import verify_bp
    from .api.manifests import manifests_bp
    from .views         import views_bp

    app.register_blueprint(auth_bp,      url_prefix="/auth")
    app.register_blueprint(certify_bp,   url_prefix="/api")
    app.register_blueprint(verify_bp,    url_prefix="/api")
    app.register_blueprint(manifests_bp, url_prefix="/api")
    app.register_blueprint(views_bp,     url_prefix="")


def _register_error_handlers(app: Flask):
    """Register HTTP error handlers for both JSON (API) and HTML (browser) clients."""
    from flask import render_template, jsonify, request

    def wants_json() -> bool:
        """True when the caller expects JSON (API call, not browser page request)."""
        return (
            request.path.startswith("/api/") or
            "application/json" in request.headers.get("Accept", "")
        )

    @app.errorhandler(404)
    def not_found(e):
        if wants_json():
            return jsonify({"error": "not_found", "message": str(e)}), 404
        return render_template("error.html", code=404,
                               message="Page not found."), 404

    @app.errorhandler(413)
    def request_too_large(e):
        if wants_json():
            return jsonify({"error": "file_too_large",
                            "message": "File exceeds 32 MB limit."}), 413
        return render_template("error.html", code=413,
                               message="File is too large (max 32 MB)."), 413

    @app.errorhandler(500)
    def internal_error(e):
        app.logger.exception("Internal server error")
        if wants_json():
            return jsonify({"error": "internal_error",
                            "message": "An unexpected error occurred."}), 500
        return render_template("error.html", code=500,
                               message="Internal server error."), 500
