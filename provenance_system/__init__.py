"""
provenance_system/__init__.py
─────────────────────────────
Makes provenance_system a proper Python package.

Public API surface — import from here for clean, stable references:

    from provenance_system import crypto_engine
    from provenance_system import verification_engine as ve
    from provenance_system.schema import validate_manifest_schema

Internal modules use relative imports:
    from . import crypto_engine    (within the package)

Architecture invariant:
    All trust-critical operations (signing, verification, hashing) live
    exclusively in this package. The Flask app layer in app/ is a consumer
    of this package — it must never reimplement cryptographic logic.
"""

from . import crypto_engine
from . import database
from . import manifest
from . import schema
from . import watermark_engine
from . import verification_engine

__all__ = [
    "crypto_engine",
    "database",
    "manifest",
    "schema",
    "watermark_engine",
    "verification_engine",
]

__version__ = "1.0.0"
