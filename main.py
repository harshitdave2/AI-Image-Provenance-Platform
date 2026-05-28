"""
main.py
────────
Entry point for the AI Provenance Platform.

Usage:
    python main.py                    # Dev server at http://localhost:5000
    python main.py --port 8080        # Custom port
    python main.py --host 0.0.0.0    # Expose to network
    python main.py --check            # Validate all imports and exit (CI use)

IMPORT ARCHITECTURE:
    main.py adds the PROJECT ROOT to sys.path.
    All downstream code uses: from provenance_system import <module>
    See app/__init__.py for the full architecture documentation.
"""

import argparse
import sys
import os
from pathlib import Path


# ── sys.path stabilization: PROJECT ROOT must be in path ─────────────────────
# This must happen before any `from provenance_system import ...` call.
# We add the directory containing this file (the project root).
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def init_crypto_keys():
    """
    Generate RSA-2048 key pair on first run.
    No-op if keys already exist (force=False).
    """
    try:
        from provenance_system import crypto_engine
        if not crypto_engine.keys_exist():
            print("[startup] Generating RSA-2048 key pair...")
            crypto_engine.generate_keys(force=False)
            print("[startup] Keys generated successfully.")
        else:
            print("[startup] RSA keys already exist — skipping key generation.")
    except Exception as exc:
        print(f"[startup] WARNING: Could not initialize crypto keys: {exc}")
        print("          Run: from provenance_system import crypto_engine; crypto_engine.generate_keys()")


def print_startup_banner(host: str, port: int):
    """Print a startup message with key URLs."""
    display_host = "localhost" if host == "0.0.0.0" else host
    print()
    print("  +----------------------------------------------+")
    print("  |       ProvenanceAI -- Platform Starting      |")
    print("  +----------------------------------------------+")
    print()
    print(f"  Local:    http://{display_host}:{port}/")
    print(f"  API:      http://{display_host}:{port}/api/manifests")
    print()
    print("  Routes:")
    print("    /           -> Login / Dashboard")
    print("    /upload     -> Upload & Certify")
    print("    /generate   -> AI Image Generation")
    print("    /verify     -> Verify Provenance")
    print("    /history    -> Manifest History")
    print()
    print("  API Endpoints:")
    print("    POST /api/upload    -> Certify uploaded image")
    print("    POST /api/generate  -> Generate + certify")
    print("    POST /api/verify    -> Verify any image (public)")
    print("    GET  /api/manifests -> List manifests")
    print()


def main():
    parser = argparse.ArgumentParser(
        description="ProvenanceAI -- AI Image Provenance Platform"
    )
    parser.add_argument("--host",  default="127.0.0.1",
                        help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port",  default=5000, type=int,
                        help="Port (default: 5000)")
    parser.add_argument("--check", action="store_true",
                        help="Validate all imports and exit (CI mode)")
    args = parser.parse_args()

    # ── Import check mode ─────────────────────────────────────────────────────
    if args.check:
        print("[check] Verifying imports and app factory...")
        try:
            from provenance_system import crypto_engine
            from provenance_system import database
            from provenance_system import watermark_engine
            from provenance_system import verification_engine
            from provenance_system import manifest
            from app import create_app

            app = create_app()
            blueprints = list(app.blueprints.keys())
            print(f"[check] OK — All imports passed.")
            print(f"[check] Blueprints registered: {blueprints}")
            sys.exit(0)
        except Exception as exc:
            print(f"[check] FAIL — Import error: {exc}")
            import traceback
            traceback.print_exc()
            sys.exit(1)

    # ── Normal startup ────────────────────────────────────────────────────────
    init_crypto_keys()

    from app import create_app
    app = create_app()

    print_startup_banner(args.host, args.port)

    app.run(
        host=args.host,
        port=args.port,
        debug=app.config.get("DEBUG", True),
        use_reloader=True,
    )


if __name__ == "__main__":
    main()
