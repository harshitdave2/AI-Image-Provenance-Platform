"""
manifest.py
-----------
Creates, signs, stores, and loads image manifests.

A manifest is the "birth certificate" of an AI-generated image.
It records everything about an image's origin in a tamper-evident way.

Manifest structure:
{
    "uuid":         "a1b2c3d4-e5f6-...",   # Unique ID for this image
    "version":      "1.0",                  # Schema version (future-proofing)
    "creator":      "StableDiffusion_v2",   # Who/what generated the image
    "timestamp":    "2026-05-27T10:30:00Z", # When it was created (UTC)
    "image_hash":   "sha256:abc123...",     # SHA-256 of original pixel data
    "prompt_hash":  "sha256:xyz789...",     # SHA-256 of the generation prompt (privacy)
    "metadata":     { ... },                # Any extra context (model, resolution, etc.)
    "public_key":   "-----BEGIN PUBLIC...", # Public key (so verifier doesn't need a separate lookup)
    "signature":    "base64encodedSig..."   # RSA-PSS signature over all other fields
}

Why store public_key inside the manifest?
  - Makes the manifest self-contained: anyone can verify it without
    contacting a server or having the public key separately.
  - In a production system you'd chain this to a PKI / certificate authority.
    For our prototype, self-contained is clean and sufficient.
"""

import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import crypto_engine
from . import database


MANIFEST_VERSION = "1.0"


# ─────────────────────────────────────────────
# Core Factory
# ─────────────────────────────────────────────

def create_manifest(
    image_path: str | Path,
    creator: str = "unknown",
    prompt: str | None = None,
    metadata: dict | None = None,
    override_uuid: str | None = None,
) -> dict:
    """
    Create a fully signed manifest for an image.

    This is the main function you call when an image is first created.

    Steps:
      1. Generate UUID for this image
      2. Hash the image file (SHA-256)
      3. Hash the prompt if provided
      4. Build the manifest dict
      5. Sign it with the private key
      6. Save it to the manifest database
      7. Return the complete manifest

    Args:
        image_path: Path to the image file on disk
        creator:    Human-readable name of the creator (model name, username, etc.)
        prompt:     The generation prompt (will be hashed, not stored raw — privacy)
        metadata:   Any extra key-value pairs to include (e.g. {"model": "v2", "steps": 50})

    Returns:
        Complete signed manifest dict.

    Raises:
        FileNotFoundError: If keys haven't been generated yet (run crypto_engine.generate_keys())
        FileNotFoundError: If the image file doesn't exist
    """
    image_path = Path(image_path)
    if not image_path.exists():
        raise FileNotFoundError(f"Image not found: {image_path}")

    if not crypto_engine.keys_exist():
        raise FileNotFoundError(
            "RSA keys not found. Call crypto_engine.generate_keys() first."
        )

    # Step 1: Generate (or reuse) a unique ID for this image.
    # override_uuid is used by embed_and_register() so the UUID embedded
    # in the watermark and the UUID stored in the manifest are identical.
    image_uuid = override_uuid if override_uuid else str(uuid.uuid4())

    # Step 2: Hash the actual image bytes (this is the tamper detection fingerprint)
    image_hash = crypto_engine.hash_file(image_path)

    # Step 3: Hash the prompt (if provided) — we store the hash, not the raw prompt
    prompt_hash = crypto_engine.hash_string(prompt) if prompt else None

    # Step 4: Build the unsigned manifest
    manifest = {
        "uuid":        image_uuid,
        "version":     MANIFEST_VERSION,
        "creator":     creator,
        "timestamp":   datetime.now(timezone.utc).isoformat(),
        "image_hash":  image_hash,
        "prompt_hash": prompt_hash,
        "image_name":  image_path.name,
        "metadata":    metadata or {},
        "public_key":  crypto_engine.get_public_key_pem(),
    }

    # Step 5: Sign the manifest (signature is added as a new field)
    manifest["signature"] = crypto_engine.sign_manifest(manifest)

    # Step 6: Save to the database
    saved_path = database.save_manifest(image_uuid, manifest)
    print(f"[manifest] Created and saved: {image_uuid}")
    print(f"[manifest] Stored at: {saved_path}")

    return manifest


# ─────────────────────────────────────────────
# Retrieval
# ─────────────────────────────────────────────

def get_manifest(uuid_str: str) -> dict | None:
    """
    Load a manifest by UUID from the database.
    Returns None if not found.
    """
    return database.load_manifest(uuid_str)


def list_all_manifests() -> list[dict]:
    """Return summary of all stored manifests (from index)."""
    return database.list_manifests()


# ─────────────────────────────────────────────
# Display / Debug Helpers
# ─────────────────────────────────────────────

def describe_manifest(manifest: dict) -> str:
    """
    Return a human-readable summary of a manifest.
    Useful for CLI output or debug logging.
    Truncates long fields (hash, signature) for readability.
    """
    def truncate(s: str, n: int = 20) -> str:
        return s[:n] + "..." if len(s) > n else s

    lines = [
        "┌─ Manifest ───────────────────────────────────",
        f"│  UUID:         {manifest.get('uuid', 'N/A')}",
        f"│  Version:      {manifest.get('version', 'N/A')}",
        f"│  Creator:      {manifest.get('creator', 'N/A')}",
        f"│  Timestamp:    {manifest.get('timestamp', 'N/A')}",
        f"│  Image:        {manifest.get('image_name', 'N/A')}",
        f"│  Image hash:   {truncate(manifest.get('image_hash', 'N/A'), 40)}",
        f"│  Prompt hash:  {manifest.get('prompt_hash') or '(none)'}",
        f"│  Signature:    {truncate(manifest.get('signature', 'N/A'), 30)}",
        f"│  Metadata:     {manifest.get('metadata', {})}",
        "└──────────────────────────────────────────────",
    ]
    return "\n".join(lines)
