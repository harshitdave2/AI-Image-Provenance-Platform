"""
provenance_system/crypto_engine.py
────────────────────────────────────
All cryptographic primitives for the AI Provenance Platform.

Responsibilities:
  1. generate_keys()            — RSA-2048 key pair generation
  2. sign_manifest()            — RSA-PSS signing of manifest dicts
  3. verify_signature()         — Signature verification (trusts manifest-embedded key)
  4. verify_signature_from_pem()— Signature verification against a specific known key
  5. hash_bytes() / hash_string() / hash_file() — SHA-256 fingerprinting

─────────────────────────────────────────────────────────────────────
TRUST MODEL — READ THIS BEFORE MODIFYING verify_signature()
─────────────────────────────────────────────────────────────────────

The verifier MUST trust the public key embedded INSIDE the manifest.
NOT a locally stored public key file.

Why this matters:

  ❌ LOCAL KEY TRUST (old approach):
     verify_signature(manifest) → loads keys/public.pem from disk
     Problem: Only works on the machine that issued the manifest.
              A verifier at a different institution must obtain your public.pem
              through a side channel — which is not trustworthy.

  ✅ MANIFEST-EMBEDDED KEY TRUST (this implementation):
     verify_signature(manifest) → extracts manifest["public_key"]
     Benefit: The manifest is self-contained.
              Anyone, anywhere, with only the manifest file can verify it.
              This is the same trust model used by S/MIME, DKIM, and JWTs.

Security note on this design:
  An attacker who controls both the image and the manifest could swap
  the public_key field and re-sign with their own private key.
  In a production PKI system, you'd additionally verify that the embedded
  public key is certified by a trusted CA. For this prototype, the embedded
  key IS the trust anchor — which is appropriate for a self-sovereign
  provenance system where verifiers already know the issuer's identity.

─────────────────────────────────────────────────────────────────────

Cryptographic choices:
  RSA-2048   — industry standard, well-understood, widely implemented
  PSS padding — Probabilistic Signature Scheme; more secure than PKCS1v15
  SHA-256    — collision-resistant, deterministic, standard for image hashing
"""

import base64
import hashlib
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, RSAPublicKey


# ─────────────────────────────────────────────────────────────────────────────
# Key file locations (for the SIGNING side only)
# Verification does NOT use these paths — it reads the key from the manifest.
# ─────────────────────────────────────────────────────────────────────────────

BASE_DIR    = Path(__file__).parent
KEYS_DIR    = BASE_DIR / "keys"
PRIVATE_KEY = KEYS_DIR / "private.pem"
PUBLIC_KEY  = KEYS_DIR / "public.pem"


# ═════════════════════════════════════════════════════════════════════════════
# Key Management
# ═════════════════════════════════════════════════════════════════════════════

def generate_keys(force: bool = False) -> tuple[Path, Path]:
    """
    Generate an RSA-2048 key pair and save to keys/private.pem + keys/public.pem.

    Args:
        force: If True, regenerate even if keys already exist.
               Default False — never overwrite existing keys automatically,
               because doing so would invalidate all previously signed manifests.

    Returns:
        (private_key_path, public_key_path)

    Security:
        Private key is stored unencrypted (no password) for simplicity.
        In production, encrypt with serialization.BestAvailableEncryption().
    """
    KEYS_DIR.mkdir(parents=True, exist_ok=True)

    if PRIVATE_KEY.exists() and not force:
        print("[crypto] Keys already exist. Use force=True to regenerate.")
        return PRIVATE_KEY, PUBLIC_KEY

    print("[crypto] Generating RSA-2048 key pair...")

    private_key = rsa.generate_private_key(
        public_exponent=65537,   # universally safe standard value
        key_size=2048,
    )

    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )

    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    PRIVATE_KEY.write_bytes(private_pem)
    PUBLIC_KEY.write_bytes(public_pem)

    print(f"[crypto] Private key saved: {PRIVATE_KEY}")
    print(f"[crypto] Public key saved:  {PUBLIC_KEY}")
    return PRIVATE_KEY, PUBLIC_KEY


def _load_private_key() -> RSAPrivateKey:
    """
    Load the RSA private key from disk.
    Used ONLY for signing — never for verification.
    """
    if not PRIVATE_KEY.exists():
        raise FileNotFoundError(
            f"Private key not found at {PRIVATE_KEY}. "
            "Run crypto_engine.generate_keys() first."
        )
    with open(PRIVATE_KEY, "rb") as f:
        return serialization.load_pem_private_key(f.read(), password=None)


def get_public_key_pem() -> str:
    """
    Return the local public key as a PEM string, for embedding in manifests.
    Called during manifest creation (signing side).
    """
    if not PUBLIC_KEY.exists():
        raise FileNotFoundError(
            f"Public key not found at {PUBLIC_KEY}. "
            "Run crypto_engine.generate_keys() first."
        )
    return PUBLIC_KEY.read_text()


def keys_exist() -> bool:
    """Check whether the RSA key pair has been generated."""
    return PRIVATE_KEY.exists() and PUBLIC_KEY.exists()


# ═════════════════════════════════════════════════════════════════════════════
# Hashing
# ═════════════════════════════════════════════════════════════════════════════

def hash_bytes(data: bytes) -> str:
    """
    SHA-256 hash of raw bytes, returned as 'sha256:<hexdigest>'.

    The 'sha256:' prefix is a content-addressing convention that:
      - Makes the algorithm explicit (important for future SHA-3 upgrades)
      - Prevents accidental comparison of hashes from different algorithms
      - Matches the Docker/OCI content digest format

    Used for: image pixel data fingerprinting
    """
    digest = hashlib.sha256(data).hexdigest()
    return f"sha256:{digest}"


def hash_string(text: str) -> str:
    """
    SHA-256 hash of a UTF-8 string.
    Used for: prompt hashing (privacy-preserving — we prove 'this prompt was used'
    without revealing the prompt text itself).
    """
    return hash_bytes(text.encode("utf-8"))


def hash_file(path: str | Path) -> str:
    """
    SHA-256 hash of a file on disk.

    Reads in 64 KB chunks — correct behaviour for large image files
    without loading the entire file into memory.

    Returns: 'sha256:<hexdigest>'
    """
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            sha256.update(chunk)
    return f"sha256:{sha256.hexdigest()}"


# ═════════════════════════════════════════════════════════════════════════════
# Canonical Manifest Serialization
# ═════════════════════════════════════════════════════════════════════════════

def _manifest_to_signable_bytes(manifest: dict) -> bytes:
    """
    Produce canonical bytes of a manifest dict for signing or verification.

    Canonical form rules:
      1. Exclude the 'signature' field (cannot sign a field that contains its own signature)
      2. Sort keys alphabetically (eliminates Python dict insertion-order variability)
      3. No extra whitespace (compact separators)
      4. UTF-8 encoding

    This function is called identically on both the signing side and the
    verification side — any divergence would produce a different byte
    sequence and cause every signature to fail verification.
    """
    signable = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(signable, sort_keys=True, separators=(",", ":")).encode("utf-8")


# ═════════════════════════════════════════════════════════════════════════════
# Signing
# ═════════════════════════════════════════════════════════════════════════════

def sign_manifest(manifest: dict) -> str:
    """
    Sign a manifest dict with the local RSA-2048 private key.

    Algorithm: RSA-PSS with SHA-256 and maximum salt length.

    PSS is chosen over PKCS1v15 because:
      - PSS is probabilistic (different signatures for same message) — resistant
        to certain chosen-message attacks
      - PSS has a security proof under the random oracle model
      - PKCS1v15 is deterministic and has known weaknesses in some contexts

    Returns:
        Base64-encoded signature string (safe for JSON storage).

    Typical usage:
        manifest["signature"] = sign_manifest(manifest)
    """
    private_key = _load_private_key()
    manifest_bytes = _manifest_to_signable_bytes(manifest)

    signature_bytes = private_key.sign(
        manifest_bytes,
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=padding.PSS.MAX_LENGTH,
        ),
        hashes.SHA256(),
    )

    return base64.b64encode(signature_bytes).decode("utf-8")


# ═════════════════════════════════════════════════════════════════════════════
# Verification — TRUST MODEL: public key comes from the manifest
# ═════════════════════════════════════════════════════════════════════════════

def verify_signature(manifest: dict) -> dict:
    """
    Verify the RSA-PSS signature on a manifest.

    TRUST MODEL:
        The public key is read from manifest["public_key"].
        No local key files are consulted.

        This is the architecturally correct approach because:
          - Manifests are designed to be self-contained verifiable documents
          - Any party can verify any manifest without having the issuer's key
            stored locally — they use the key embedded in the manifest itself
          - This enables distributed verification, third-party auditing, and
            future multi-issuer provenance systems

    The tradeoff vs local-key verification:
        An adversary who forges BOTH the image and the manifest can replace the
        public_key field and re-sign with their own key. In a PKI system, the
        embedded key would be certified by a CA. Here, the security model is:
        "anyone who holds the original issuer's public key can detect forgery
        by comparing manifest["public_key"] against the known issuer key".
        See verify_signature_from_pem() for pinned-key verification.

    Returns:
        {
            "valid":  True | False,
            "reason": str           — human-readable explanation
        }

    Never raises — all errors are caught and returned as {"valid": False, ...}
    so the verification engine can always handle the result gracefully.
    """
    # Guard: signature field must be present
    if "signature" not in manifest:
        return {"valid": False, "reason": "No 'signature' field in manifest"}

    # Guard: public key must be embedded in manifest
    public_key_pem = manifest.get("public_key")
    if not public_key_pem:
        return {
            "valid": False,
            "reason": (
                "No 'public_key' embedded in manifest. "
                "Cannot verify without a trust anchor."
            ),
        }

    try:
        # Load the public key from the manifest — NOT from local disk
        public_key: RSAPublicKey = serialization.load_pem_public_key(
            public_key_pem.encode("utf-8")
        )

        manifest_bytes    = _manifest_to_signable_bytes(manifest)
        signature_bytes   = base64.b64decode(manifest["signature"])

        public_key.verify(
            signature_bytes,
            manifest_bytes,
            padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.MAX_LENGTH,
            ),
            hashes.SHA256(),
        )

        return {"valid": True, "reason": "Signature is valid"}

    except InvalidSignature:
        return {
            "valid":  False,
            "reason": (
                "Signature is INVALID — the manifest has been tampered with, "
                "or was signed with a different key than the one embedded in it."
            ),
        }
    except (ValueError, TypeError) as e:
        return {
            "valid":  False,
            "reason": f"Malformed public key or signature data: {e}",
        }
    except Exception as e:
        return {
            "valid":  False,
            "reason": f"Verification error ({type(e).__name__}): {e}",
        }


def verify_signature_from_pem(manifest: dict, trusted_public_key_pem: str) -> dict:
    """
    Verify a manifest signature against a SPECIFIC known public key (pinned-key mode).

    Use this when you want to verify that:
      (a) the signature is cryptographically valid, AND
      (b) it was created by the holder of a specific known private key

    This detects the "adversary replaces public_key + re-signs" attack that
    the standard verify_signature() cannot catch on its own.

    Args:
        manifest:              The manifest dict to verify.
        trusted_public_key_pem: PEM string of the issuer's known public key
                                (obtained through a trusted side channel, not from
                                the manifest itself).

    Returns:
        Same shape as verify_signature(): {"valid": bool, "reason": str}
    """
    if "signature" not in manifest:
        return {"valid": False, "reason": "No 'signature' field in manifest"}

    # Check that the embedded key matches the trusted key
    embedded_pem = manifest.get("public_key", "")
    # Normalise line endings before comparing
    if embedded_pem.strip() != trusted_public_key_pem.strip():
        return {
            "valid": False,
            "reason": (
                "The public key embedded in the manifest does NOT match the "
                "trusted issuer key. This manifest may have been re-signed by "
                "an unauthorized party."
            ),
        }

    # Keys match — now verify the cryptographic signature
    return verify_signature(manifest)
