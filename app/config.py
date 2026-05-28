"""
config.py
---------
Application configuration for the AI Provenance Platform.

Uses a class hierarchy: BaseConfig → DevelopmentConfig / ProductionConfig.
The active config is selected by the FLASK_ENV environment variable.

Environment variables (put in .env file):
  SECRET_KEY                  — Flask session secret (REQUIRED in prod)
  GOOGLE_OAUTH_CLIENT_ID      — Google OAuth client ID
  GOOGLE_OAUTH_CLIENT_SECRET  — Google OAuth client secret
  OPENAI_API_KEY              — For DALL-E image generation (optional)
  REPLICATE_API_TOKEN         — For Replicate image generation (optional)
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env file if it exists (development convenience)
load_dotenv()

# Absolute path to the project root (where this config.py lives)
_ROOT = Path(__file__).resolve().parent.parent

# Path to the provenance engine package
PROVENANCE_SYSTEM_PATH = _ROOT / "provenance_system"

# Upload directories
_UPLOADS_DIR   = _ROOT / "uploads"
_CERTIFIED_DIR = _ROOT / "certified"


class BaseConfig:
    """
    Settings shared across all environments.
    Never instantiated directly — use Development or Production subclass.
    """

    # Flask
    SECRET_KEY       = os.environ.get("SECRET_KEY", "dev-secret-change-me-in-production")
    MAX_CONTENT_LENGTH = 32 * 1024 * 1024   # 32 MB max upload size

    # File storage
    UPLOAD_FOLDER    = str(_UPLOADS_DIR)
    CERTIFIED_FOLDER = str(_CERTIFIED_DIR)

    # Allowed image extensions
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "bmp", "tiff"}

    # Provenance engine
    PROVENANCE_SYSTEM_PATH = str(PROVENANCE_SYSTEM_PATH)

    # Google OAuth 2.0
    # Register at: https://console.cloud.google.com/apis/credentials
    GOOGLE_OAUTH_CLIENT_ID     = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
    GOOGLE_OAUTH_CLIENT_SECRET = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "")
    GOOGLE_OAUTH_ENABLED       = bool(
        os.environ.get("GOOGLE_OAUTH_CLIENT_ID") and
        os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET")
    )

    # Image generation backends
    # At least one of these must be set for /generate to produce real images.
    # If none are set, the system generates a beautiful synthetic test image.
    OPENAI_API_KEY      = os.environ.get("OPENAI_API_KEY", "")
    REPLICATE_API_TOKEN = os.environ.get("REPLICATE_API_TOKEN", "")

    # Default watermark strength (higher = more robust but slightly more visible)
    WATERMARK_DELTA = 25.0

    # Session cookie settings
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_HTTPONLY = True

    @staticmethod
    def ensure_dirs():
        """Create upload and certified directories if they don't exist."""
        _UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        _CERTIFIED_DIR.mkdir(parents=True, exist_ok=True)


class DevelopmentConfig(BaseConfig):
    """
    Development environment settings.
    Hot-reload enabled, verbose errors, no HTTPS requirement.
    """
    DEBUG = True
    TESTING = False
    SESSION_COOKIE_SECURE = False   # Allow HTTP in dev


class ProductionConfig(BaseConfig):
    """
    Production environment settings.
    Secure cookies, no debug mode, proper secret key required.
    """
    DEBUG   = False
    TESTING = False
    SESSION_COOKIE_SECURE = True   # HTTPS only

    def __init__(self):
        if self.SECRET_KEY == "dev-secret-change-me-in-production":
            raise ValueError(
                "SECRET_KEY must be set in production. "
                "Set the SECRET_KEY environment variable."
            )


class TestingConfig(BaseConfig):
    """Used by the test suite."""
    TESTING = True
    DEBUG   = True
    SESSION_COOKIE_SECURE = False
    WTF_CSRF_ENABLED = False


# Map environment name → config class
_config_map = {
    "development": DevelopmentConfig,
    "production":  ProductionConfig,
    "testing":     TestingConfig,
}


def get_config():
    """
    Return the appropriate config class based on FLASK_ENV.
    Defaults to DevelopmentConfig if FLASK_ENV is not set.
    """
    env = os.environ.get("FLASK_ENV", "development").lower()
    return _config_map.get(env, DevelopmentConfig)
