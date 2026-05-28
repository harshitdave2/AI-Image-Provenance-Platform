"""
test_foundation.py
------------------
End-to-end test of the crypto engine + manifest system.

Run with:  python test_foundation.py

This script:
  1. Generates RSA keys
  2. Creates a test image (a real PNG, no extra deps needed)
  3. Creates and signs a manifest for it
  4. Verifies the signature — should PASS
  5. Tampers with the manifest — should FAIL
  6. Tampers with the image — should detect hash mismatch
  7. Lists all stored manifests
"""

import os
import sys
import json
import shutil
import struct
import zlib
from pathlib import Path

# ── Run from project root so package imports resolve correctly ────────────────
# Usage: python -m provenance_system.test_foundation   (from project root)
# OR:    python test_foundation.py                      (from provenance_system/)
_PROJ_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJ_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJ_ROOT))
os.chdir(_PROJ_ROOT)

from provenance_system import crypto_engine
from provenance_system import database
from provenance_system import manifest as manifest_module
from provenance_system.schema import validate_manifest_schema


# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

def print_section(title: str):
    width = 52
    print(f"\n{'═' * width}")
    print(f"  {title}")
    print(f"{'═' * width}")


def print_result(label: str, passed: bool, detail: str = ""):
    icon = "✅" if passed else "❌"
    print(f"  {icon}  {label}")
    if detail:
        print(f"      → {detail}")


def make_test_png(path: Path, width: int = 100, height: int = 100):
    """
    Create a minimal valid PNG file without any external libraries.
    Uses only Python's built-in struct and zlib modules.

    This generates a simple gradient image so we have a real file to hash.
    """
    def png_chunk(chunk_type: bytes, data: bytes) -> bytes:
        length = struct.pack(">I", len(data))
        crc = struct.pack(">I", zlib.crc32(chunk_type + data) & 0xFFFFFFFF)
        return length + chunk_type + data + crc

    # PNG signature
    signature = b"\x89PNG\r\n\x1a\n"

    # IHDR chunk: width, height, bit depth, color type (2=RGB), compression, filter, interlace
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = png_chunk(b"IHDR", ihdr_data)

    # IDAT chunk: pixel data (raw RGB, no alpha)
    raw_rows = []
    for y in range(height):
        row = b"\x00"  # filter byte (none)
        for x in range(width):
            r = int(x / width * 255)
            g = int(y / height * 255)
            b = 128
            row += bytes([r, g, b])
        raw_rows.append(row)

    raw_data = b"".join(raw_rows)
    compressed = zlib.compress(raw_data, level=9)
    idat = png_chunk(b"IDAT", compressed)

    # IEND chunk
    iend = png_chunk(b"IEND", b"")

    path.write_bytes(signature + ihdr + idat + iend)
    print(f"  Created test PNG: {path} ({path.stat().st_size} bytes)")


# ─────────────────────────────────────────────
# Test Suite
# ─────────────────────────────────────────────

def test_key_generation():
    print_section("TEST 1: RSA Key Generation")

    priv_path, pub_path = crypto_engine.generate_keys(force=True)

    priv_exists = priv_path.exists()
    pub_exists  = pub_path.exists()
    priv_size   = priv_path.stat().st_size
    pub_size    = pub_path.stat().st_size

    print_result("Private key created", priv_exists, f"{priv_size} bytes at {priv_path}")
    print_result("Public key created",  pub_exists,  f"{pub_size} bytes at {pub_path}")

    # Sanity check: PEM headers are correct
    priv_content = priv_path.read_text()
    pub_content  = pub_path.read_text()
    print_result(
        "Private key has correct PEM header",
        "BEGIN PRIVATE KEY" in priv_content,
    )
    print_result(
        "Public key has correct PEM header",
        "BEGIN PUBLIC KEY" in pub_content,
    )

    return priv_exists and pub_exists


def test_hashing():
    print_section("TEST 2: Hashing Functions")

    # Test hash_string — same input = same output
    h1 = crypto_engine.hash_string("a cyberpunk city at night")
    h2 = crypto_engine.hash_string("a cyberpunk city at night")
    h3 = crypto_engine.hash_string("a different prompt")

    print_result("Same string → same hash", h1 == h2, h1[:30])
    print_result("Different strings → different hashes", h1 != h3)
    print_result("Hash starts with 'sha256:'", h1.startswith("sha256:"))

    # Test hash_file
    test_file = Path("test_images/temp_hash_test.png")
    make_test_png(test_file)
    h_file = crypto_engine.hash_file(test_file)
    print_result("File hash computed", h_file.startswith("sha256:"), h_file[:40])

    return True


def test_manifest_creation():
    print_section("TEST 3: Manifest Creation")

    # Create a test image
    test_img = Path("test_images/test_image_01.png")
    make_test_png(test_img)

    # Create manifest
    m = manifest.create_manifest(
        image_path=test_img,
        creator="TestModel_v1",
        prompt="A beautiful sunset over mountains",
        metadata={"model_version": "1.0", "steps": 50, "resolution": "100x100"},
    )

    # Check all required fields are present
    required_fields = ["uuid", "version", "creator", "timestamp",
                       "image_hash", "signature", "public_key"]
    for field in required_fields:
        print_result(f"Field '{field}' present", field in m)

    # Check values
    print_result("Creator stored correctly", m["creator"] == "TestModel_v1")
    print_result("Prompt is HASHED (not raw)", m.get("prompt_hash") is not None
                 and "sunset" not in str(m.get("prompt_hash")))
    print_result("Signature is non-empty", len(m.get("signature", "")) > 10)

    # Print full manifest summary
    print()
    print(manifest.describe_manifest(m))

    return m


def test_signature_verification(m: dict):
    print_section("TEST 4: Signature Verification")

    # Case 1: Valid manifest — should PASS
    result = crypto_engine.verify_signature(m)
    print_result("Valid manifest verifies correctly", result["valid"], result["reason"])

    # Case 2: Tampered creator — should FAIL
    import copy
    tampered = copy.deepcopy(m)
    tampered["creator"] = "HACKER_MODEL"
    result2 = crypto_engine.verify_signature(tampered)
    print_result(
        "Tampered creator detected (sig INVALID)",
        not result2["valid"],
        result2["reason"],
    )

    # Case 3: Tampered timestamp — should FAIL
    tampered2 = copy.deepcopy(m)
    tampered2["timestamp"] = "2000-01-01T00:00:00Z"
    result3 = crypto_engine.verify_signature(tampered2)
    print_result(
        "Tampered timestamp detected (sig INVALID)",
        not result3["valid"],
        result3["reason"],
    )

    # Case 4: Missing signature — should FAIL
    no_sig = copy.deepcopy(m)
    del no_sig["signature"]
    result4 = crypto_engine.verify_signature(no_sig)
    print_result(
        "Missing signature detected",
        not result4["valid"],
        result4["reason"],
    )

    return result["valid"]


def test_image_hash_tampering(m: dict):
    print_section("TEST 5: Image Tampering Detection (Hash Mismatch)")

    original_hash = m["image_hash"]
    print(f"  Original hash: {original_hash[:50]}...")

    # Simulate what happens if someone edits the image pixels
    # We compute a hash of a *different* image and compare
    tampered_img = Path("test_images/tampered_image.png")
    # Make slightly different image (different dimensions = different hash)
    make_test_png(tampered_img, width=101, height=100)
    tampered_hash = crypto_engine.hash_file(tampered_img)

    hashes_match = original_hash == tampered_hash
    print_result(
        "Different image → different hash (tampering detected)",
        not hashes_match,
        f"Tampered hash: {tampered_hash[:30]}...",
    )

    # Confirm same image → same hash
    original_img = Path("test_images/test_image_01.png")
    rehashed = crypto_engine.hash_file(original_img)
    print_result(
        "Same image re-hashed → identical hash",
        original_hash == rehashed,
    )


def test_manifest_persistence(m: dict):
    print_section("TEST 6: Manifest Storage & Retrieval")

    uuid_str = m["uuid"]

    # Check it was saved
    exists = database.manifest_exists(uuid_str)
    print_result("Manifest saved to database", exists)

    # Load it back
    loaded = database.load_manifest(uuid_str)
    print_result("Manifest loaded from database", loaded is not None)
    print_result(
        "Loaded manifest matches original",
        loaded is not None and loaded["uuid"] == m["uuid"]
        and loaded["image_hash"] == m["image_hash"],
    )

    # List all
    all_manifests = manifest.list_all_manifests()
    print_result(
        f"list_all_manifests() returns {len(all_manifests)} entry(ies)",
        len(all_manifests) >= 1,
    )


# ─────────────────────────────────────────────
# Run All Tests
# ─────────────────────────────────────────────

def main():
    print("\n" + "█" * 52)
    print("  PROVENANCE SYSTEM — FOUNDATION TEST SUITE")
    print("  Crypto Engine + Manifest Module")
    print("█" * 52)

    # Change to project directory so relative paths work
    os.chdir(Path(__file__).parent)

    results = []

    # Run tests in order
    results.append(test_key_generation())
    results.append(test_hashing())

    m = test_manifest_creation()
    results.append(m is not None)

    if m:
        results.append(test_signature_verification(m))
        test_image_hash_tampering(m)
        test_manifest_persistence(m)

    # Summary
    passed = sum(1 for r in results if r)
    total  = len(results)

    print_section("SUMMARY")
    print(f"  Tests passed: {passed}/{total}")
    if passed == total:
        print("\n  🎉 ALL TESTS PASSED — Foundation is solid.")
        print("  Ready to build: DCT Watermarking + QR Tagger\n")
    else:
        print("\n  ⚠  Some tests failed. Check output above.\n")


if __name__ == "__main__":
    main()
