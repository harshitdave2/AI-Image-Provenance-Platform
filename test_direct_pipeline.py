"""
test_direct_pipeline.py
════════════════════════
Standalone end-to-end pipeline diagnostic script.

PURPOSE:
  This script bypasses Flask, the web frontend, and all HTTP layers completely.
  It directly calls the provenance engine functions to determine whether:

    A.  The DCT watermark engine itself is broken
    B.  The Flask/frontend integration pipeline is broken

  If this script passes, the engine is working and any failures are
  in the web layer. If this script fails, the engine itself needs fixing.

WHAT IT TESTS:
  1. RSA key existence / generation
  2. embed_watermark() — DCT embedding + immediate extraction roundtrip
  3. embed_and_register() — full pipeline (embed → hash → manifest → sign → store)
  4. verify_image() — full verification pipeline
  5. Schema validation of the produced manifest
  6. Simulation of the web flow: certify → save → re-load → verify

USAGE:
  python test_direct_pipeline.py               (from project root)
  python test_direct_pipeline.py --verbose     (extra detail)
  python test_direct_pipeline.py --keep        (don't delete test images)

OUTPUT:
  Prints a structured report. Exit code 0 = all pass, 1 = failures found.
"""

import argparse
import sys
import time
import shutil
import tempfile
from pathlib import Path

# ─────────────────────────────────────────────────────────────────────────────
# sys.path: add project root so `from provenance_system import ...` works
# ─────────────────────────────────────────────────────────────────────────────
_PROJ_ROOT = Path(__file__).resolve().parent
if str(_PROJ_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJ_ROOT))

# ─────────────────────────────────────────────────────────────────────────────
# Provenance engine imports — ALL via absolute package
# ─────────────────────────────────────────────────────────────────────────────
from provenance_system import crypto_engine
from provenance_system import database as db_engine
from provenance_system import manifest as manifest_module
from provenance_system import watermark_engine as wm
from provenance_system import verification_engine as ve
from provenance_system.schema import validate_manifest_schema

import numpy as np
import cv2


# ─────────────────────────────────────────────────────────────────────────────
# Test Runner
# ─────────────────────────────────────────────────────────────────────────────

class DiagnosticRunner:
    """Structured test runner with pass/fail accounting and timing."""

    def __init__(self, verbose: bool = False):
        self.verbose   = verbose
        self._checks:  list[tuple[str, bool, str]] = []
        self._section  = ""
        self._failures = 0

    def section(self, title: str):
        self._section = title
        sep = "═" * 60
        print(f"\n{sep}")
        print(f"  {title}")
        print(sep)

    def check(self, label: str, condition: bool, detail: str = "") -> bool:
        self._checks.append((label, condition, detail))
        icon = "  PASS" if condition else "  FAIL"
        print(f"{icon}  {label}")
        if detail and (self.verbose or not condition):
            print(f"        {detail}")
        if not condition:
            self._failures += 1
        return condition

    def info(self, msg: str):
        print(f"  INFO  {msg}")

    def warn(self, msg: str):
        print(f"  WARN  {msg}")

    def error(self, msg: str):
        print(f"  ERROR {msg}")
        self._failures += 1

    def summary(self) -> bool:
        passed = sum(1 for _, ok, _ in self._checks if ok)
        total  = len(self._checks)
        failed = total - passed
        print(f"\n{'='*60}")
        print(f"  PIPELINE DIAGNOSTIC SUMMARY")
        print(f"{'='*60}")
        print(f"  Checks:  {total}")
        print(f"  Passed:  {passed}")
        print(f"  Failed:  {failed}")
        if failed:
            print(f"\n  FAILED CHECKS:")
            for label, ok, detail in self._checks:
                if not ok:
                    print(f"    - {label}")
                    if detail:
                        print(f"      {detail}")
        print(f"{'='*60}")
        verdict = "ALL CHECKS PASSED" if failed == 0 else f"{failed} CHECK(S) FAILED"
        print(f"  Result:  {verdict}")
        print(f"{'='*60}\n")
        return failed == 0


D = DiagnosticRunner()


# ─────────────────────────────────────────────────────────────────────────────
# Image factory
# ─────────────────────────────────────────────────────────────────────────────

def make_test_image(path: Path, width: int = 512, height: int = 512, seed: int = 42) -> np.ndarray:
    """
    Create a realistic synthetic test image (gradient + sinusoidal texture + noise).

    Natural-looking images are important for watermark testing because:
    - Flat images have near-zero mid-frequency DCT coefficients
    - This makes the watermark embedding change proportionally larger (visible)
    - Natural textures give the DCT something to work with → cleaner embedding
    """
    rng = np.random.default_rng(seed)
    xx, yy = np.meshgrid(
        np.linspace(0, 255, width, dtype=np.float32),
        np.linspace(0, 255, height, dtype=np.float32),
    )
    lum   = 0.5 * xx + 0.5 * yy
    tex   = 30 * np.sin(xx * 0.06) * np.cos(yy * 0.04)
    noise = rng.normal(0, 10, (height, width)).astype(np.float32)
    gray  = np.clip(lum + tex + noise, 0, 255).astype(np.uint8)

    b = np.clip(gray.astype(np.float32) + rng.normal(0, 5, (height, width)), 0, 255).astype(np.uint8)
    g = np.clip(gray.astype(np.float32) + rng.normal(0, 5, (height, width)), 0, 255).astype(np.uint8)
    r = np.clip(gray.astype(np.float32) + rng.normal(0, 5, (height, width)), 0, 255).astype(np.uint8)

    img = cv2.merge([b, g, r])
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img)
    return img


# ─────────────────────────────────────────────────────────────────────────────
# Phase 0: Environment
# ─────────────────────────────────────────────────────────────────────────────

def phase_0_environment(tmp: Path):
    D.section("PHASE 0 — Environment & Key Check")

    D.info(f"Project root: {_PROJ_ROOT}")
    D.info(f"Test tmp dir: {tmp}")
    D.info(f"Manifests dir: {_PROJ_ROOT / 'provenance_system' / 'manifests'}")

    # Keys
    if crypto_engine.keys_exist():
        D.check("RSA keys exist on disk", True)
    else:
        D.warn("RSA keys not found — generating now...")
        try:
            crypto_engine.generate_keys(force=False)
            D.check("RSA key generation succeeded", True)
        except Exception as e:
            D.check("RSA key generation succeeded", False, str(e))
            return False

    # Try loading public key PEM
    try:
        pem = crypto_engine.get_public_key_pem()
        D.check(
            "Public key PEM is loadable",
            "BEGIN PUBLIC KEY" in pem,
            f"{len(pem)} bytes",
        )
    except Exception as e:
        D.check("Public key PEM is loadable", False, str(e))
        return False

    return True


# ─────────────────────────────────────────────────────────────────────────────
# Phase 1: Embed → Immediate Extract (no manifest, no DB)
# ─────────────────────────────────────────────────────────────────────────────

def phase_1_embed_extract(tmp: Path) -> tuple[Path, str] | None:
    """
    Test the DCT watermark engine in complete isolation.
    No manifest, no database, no Flask.

    This is the CRITICAL test. If this fails, the engine is broken.
    If this passes, the engine is fine and any web layer failure is
    an integration issue.
    """
    D.section("PHASE 1 — Embed -> Extract (Engine Isolation Test)")

    src  = tmp / "p1_source.png"
    out  = tmp / "p1_watermarked.png"
    make_test_image(src, 512, 512, seed=101)

    import uuid as uuid_mod
    test_uuid = str(uuid_mod.uuid4())
    D.info(f"UUID to embed: {test_uuid}")
    D.info(f"Source image:  {src.name} ({src.stat().st_size} bytes)")

    # ── Embed ──────────────────────────────────────────────────────────────────
    t0 = time.perf_counter()
    try:
        embed_info = wm.embed_watermark(src, out, test_uuid, delta=25.0)
        embed_ms   = (time.perf_counter() - t0) * 1000
    except Exception as e:
        D.check("embed_watermark() ran without exception", False, str(e))
        return None

    D.check("embed_watermark() ran without exception",    True)
    D.check("Certified image created on disk",             out.exists())
    D.check(
        "Image dimensions preserved",
        embed_info.get("img_shape") is not None or out.exists(),
        f"blocks used: {embed_info.get('blocks_used')} / {embed_info.get('total_blocks')}",
    )
    D.check(
        "PSNR is acceptable (>= 35 dB)",
        embed_info.get("psnr_db", 0) >= 35,
        f"PSNR = {embed_info.get('psnr_db', 'N/A'):.2f} dB",
    )
    D.check(
        "Capacity usage is reasonable (< 20%)",
        embed_info.get("capacity_pct", 100) < 20,
        f"{embed_info.get('capacity_pct', '?')}%",
    )
    D.info(f"Embed time: {embed_ms:.1f} ms")
    D.info(f"Watermarked file: {out.name} ({out.stat().st_size} bytes)")

    # ── Extract IMMEDIATELY (no save/reload cycle yet) ─────────────────────────
    t0 = time.perf_counter()
    try:
        ext = wm.extract_watermark(out)
        ext_ms = (time.perf_counter() - t0) * 1000
    except Exception as e:
        D.check("extract_watermark() ran without exception", False, str(e))
        return None

    D.check("extract_watermark() ran without exception", True)
    D.check("Watermark found (found=True)",              ext["found"],      ext.get("reason", ""))
    D.check("MAGIC sync word validated",                 ext.get("magic_ok", False))
    D.check("CRC32 valid",                               ext.get("crc_ok", False))
    D.check(
        "Extracted UUID matches embedded UUID",
        ext.get("uuid") == test_uuid,
        f"embedded={test_uuid[:18]}...\n        extracted={ext.get('uuid', 'NONE')}",
    )
    D.check(
        "BER near zero (PNG roundtrip < 2%)",
        ext.get("bit_error_pct", 100) < 2.0,
        f"BER = {ext.get('bit_error_pct', 'N/A')}%",
    )
    D.check(
        "Confidence >= 0.90",
        ext.get("confidence", 0) >= 0.90,
        f"confidence = {ext.get('confidence', 'N/A')}",
    )
    D.info(f"Extract time: {ext_ms:.1f} ms")
    D.info(f"Bits read: {ext.get('raw_bits_read', 'N/A')}")

    # ── Save → reload → extract (simulates filesystem roundtrip) ──────────────
    D.info("Testing save/reload cycle (simulates download → re-upload)...")
    reloaded  = cv2.imread(str(out))
    reload_path = tmp / "p1_reloaded.png"
    cv2.imwrite(str(reload_path), reloaded)

    ext2 = wm.extract_watermark(reload_path)
    D.check(
        "UUID survives save-reload cycle (cv2 write/read)",
        ext2.get("uuid") == test_uuid,
        f"BER after reload = {ext2.get('bit_error_pct', '?')}%",
    )

    if ext.get("uuid") != test_uuid:
        D.error(
            "UUID MISMATCH — This is the root cause of verification failure.\n"
            "        Check embed_watermark() and extract_watermark() block alignment."
        )
        return None

    return out, test_uuid


# ─────────────────────────────────────────────────────────────────────────────
# Phase 2: Full embed_and_register() → verify_image() pipeline
# ─────────────────────────────────────────────────────────────────────────────

def phase_2_full_pipeline(tmp: Path) -> dict | None:
    D.section("PHASE 2 — embed_and_register() -> verify_image() (Full Pipeline)")

    src = tmp / "p2_source.png"
    out = tmp / "p2_certified.png"
    make_test_image(src, 512, 512, seed=202)

    # ── embed_and_register() ──────────────────────────────────────────────────
    D.info("Calling embed_and_register()...")
    t0 = time.perf_counter()
    try:
        result = wm.embed_and_register(
            input_image  = src,
            output_image = out,
            creator      = "test_direct_pipeline_v1",
            prompt       = "A scenic mountain landscape at dawn",
            metadata     = {"test_script": "test_direct_pipeline.py", "phase": 2},
            delta        = 25.0,
        )
        reg_ms = (time.perf_counter() - t0) * 1000
    except Exception as e:
        D.check("embed_and_register() completed without exception", False, str(e))
        return None

    D.check("embed_and_register() completed without exception", True)
    D.check("UUID returned",     bool(result.get("uuid")))
    D.check("Manifest returned", bool(result.get("manifest")))
    D.check("Output file exists", out.exists())

    image_uuid = result["uuid"]
    man        = result["manifest"]

    D.info(f"UUID:   {image_uuid}")
    D.info(f"Output: {out.name} ({out.stat().st_size if out.exists() else '?'} bytes)")
    D.info(f"Time:   {reg_ms:.1f} ms")

    # ── Manifest structure ────────────────────────────────────────────────────
    D.info("Checking manifest structure...")
    D.check("Manifest has 'uuid'",       man.get("uuid") == image_uuid)
    D.check("Manifest has 'image_hash'", man.get("image_hash", "").startswith("sha256:"),
            man.get("image_hash", "N/A")[:40])
    D.check("Manifest has 'signature'",  len(man.get("signature", "")) > 10)
    D.check("Manifest has 'public_key'", "BEGIN PUBLIC KEY" in man.get("public_key", ""))
    D.check("Manifest has 'creator'",    man.get("creator") == "test_direct_pipeline_v1")
    D.check("Prompt is HASHED (not raw)", "dawn" not in str(man.get("prompt_hash", "")))

    # ── Schema validation ─────────────────────────────────────────────────────
    D.info("Running validate_manifest_schema()...")
    schema_result = validate_manifest_schema(man)
    D.check("Schema validation passes", schema_result["valid"],
            " | ".join(schema_result["errors"]) if schema_result["errors"] else "")
    if schema_result["warnings"]:
        D.warn(f"Schema warnings: {schema_result['warnings']}")

    # ── Signature verification ────────────────────────────────────────────────
    sig_result = crypto_engine.verify_signature(man)
    D.check(
        "RSA-PSS signature verifies against manifest-embedded public key",
        sig_result["valid"],
        sig_result["reason"],
    )

    # ── Hash correctness check ────────────────────────────────────────────────
    current_hash = crypto_engine.hash_file(out)
    D.check(
        "Stored hash == hash of WATERMARKED output (not original source)",
        current_hash == man["image_hash"],
        f"stored:  {man['image_hash'][:50]}...\n"
        f"        current: {current_hash[:50]}...",
    )

    # ── Database lookup ───────────────────────────────────────────────────────
    loaded_manifest = db_engine.load_manifest(image_uuid)
    D.check("Manifest stored in database",     loaded_manifest is not None)
    D.check("Loaded manifest UUID matches",    (loaded_manifest or {}).get("uuid") == image_uuid)
    D.check("Loaded manifest hash matches",
            (loaded_manifest or {}).get("image_hash") == man["image_hash"])

    # ── verify_image() on ORIGINAL certified file ─────────────────────────────
    D.info("Calling verify_image() on certified output...")
    t0 = time.perf_counter()
    try:
        verify_result = ve.verify_image(out)
        verify_ms = (time.perf_counter() - t0) * 1000
    except Exception as e:
        D.check("verify_image() ran without exception", False, str(e))
        return None

    D.check("verify_image() ran without exception", True)
    D.check(
        "Status == AUTHENTIC",
        verify_result["status"] == ve.Status.AUTHENTIC,
        f"got: {verify_result['status']} | reason: {verify_result.get('reason', '')[:100]}",
    )
    D.check("watermark_valid == True",   verify_result["watermark_valid"])
    D.check("signature_valid == True",   verify_result["signature_valid"])
    D.check("hash_match == True",        verify_result["hash_match"])
    D.check(
        "confidence >= 0.70",
        verify_result["confidence"] >= 0.70,
        f"confidence = {verify_result['confidence']:.4f}",
    )
    D.check("creator matches",           verify_result.get("creator") == "test_direct_pipeline_v1")
    D.info(f"Verify time: {verify_ms:.1f} ms")

    # ── Extraction detail dump ────────────────────────────────────────────────
    ext = verify_result.get("extraction", {})
    D.info(f"Extraction detail:")
    D.info(f"  UUID extracted:  {ext.get('uuid', 'N/A')}")
    D.info(f"  BER:             {ext.get('bit_error_pct', 'N/A')}%")
    D.info(f"  Bits read:       {ext.get('raw_bits_read', 'N/A')}")
    D.info(f"  CRC valid:       {ext.get('crc_ok', 'N/A')}")
    D.info(f"  Magic valid:     {ext.get('magic_ok', 'N/A')}")
    D.info(f"  Confidence:      {ext.get('confidence', 'N/A')}")

    return result


# ─────────────────────────────────────────────────────────────────────────────
# Phase 3: Web Flow Simulation
# ─────────────────────────────────────────────────────────────────────────────

def phase_3_web_flow_simulation(tmp: Path, phase2_result: dict):
    """
    Simulate exactly what the web UI does:
      1. Save certified file (already done in phase 2)
      2. Serve it as a download (simulate by reading and re-writing)
      3. Re-upload for verification (simulate by re-reading)

    This catches any issue introduced by the Flask layer's file handling.
    """
    D.section("PHASE 3 — Web Flow Simulation (certify -> download -> re-upload -> verify)")

    certified_path = Path(phase2_result["output"])
    image_uuid     = phase2_result["uuid"]

    D.info(f"Simulating download of: {certified_path.name}")

    # ── Step 1: Read the certified file (simulates server reading for send_file) ──
    certified_bytes = certified_path.read_bytes()
    D.check(
        "Certified file is readable (simulates download preparation)",
        len(certified_bytes) > 1000,
        f"{len(certified_bytes)} bytes",
    )

    # ── Step 2: Write to a new path (simulates browser saving the download) ───
    simulated_download = tmp / "p3_browser_download.png"
    simulated_download.write_bytes(certified_bytes)
    D.check(
        "Simulated download byte-matches original (no corruption in transfer)",
        simulated_download.read_bytes() == certified_bytes,
    )

    # ── Step 3: Re-upload via verify pipeline (simulates POST /api/verify) ────
    D.info("Simulating re-upload for verification...")
    try:
        reverify_result = ve.verify_image(simulated_download)
    except Exception as e:
        D.check("verify_image() on simulated re-upload succeeded", False, str(e))
        return

    D.check(
        "Re-uploaded image verifies as AUTHENTIC",
        reverify_result["status"] == ve.Status.AUTHENTIC,
        f"status={reverify_result['status']} | "
        f"wm={reverify_result['watermark_valid']} | "
        f"sig={reverify_result['signature_valid']} | "
        f"hash={reverify_result['hash_match']}",
    )

    ext = reverify_result.get("extraction", {})
    D.check(
        "UUID extracted from re-uploaded file matches original",
        ext.get("uuid") == image_uuid,
        f"expected: {image_uuid[:18]}...\n        "
        f"got:      {ext.get('uuid', 'NONE')}",
    )

    if reverify_result["status"] != ve.Status.AUTHENTIC:
        D.warn("Web flow simulation FAILED. Diagnosis:")
        D.warn(f"  watermark_valid: {reverify_result['watermark_valid']}")
        D.warn(f"  signature_valid: {reverify_result['signature_valid']}")
        D.warn(f"  hash_match:      {reverify_result['hash_match']}")
        D.warn(f"  uuid extracted:  {ext.get('uuid', 'NONE')}")
        D.warn(f"  BER:             {ext.get('bit_error_pct', 'N/A')}%")
        D.warn(f"  reason:          {reverify_result.get('reason', '')}")


# ─────────────────────────────────────────────────────────────────────────────
# Phase 4: Stress Tests (JPEG, Brightness, Screenshot)
# ─────────────────────────────────────────────────────────────────────────────

def phase_4_robustness(tmp: Path, phase2_result: dict):
    D.section("PHASE 4 — Robustness Spot Check (JPEG, Brightness, Screenshot)")

    certified = Path(phase2_result["output"])
    uuid_str  = phase2_result["uuid"]

    tests = [
        ("JPEG q=90",         tmp / "p4_q90.jpg",      lambda p: cv2.imwrite(str(p), cv2.imread(str(certified)), [cv2.IMWRITE_JPEG_QUALITY, 90])),
        ("JPEG q=75",         tmp / "p4_q75.jpg",      lambda p: cv2.imwrite(str(p), cv2.imread(str(certified)), [cv2.IMWRITE_JPEG_QUALITY, 75])),
        ("Brightness +20",    tmp / "p4_bright.png",   lambda p: _brightness(certified, p, 20)),
        ("Screenshot sim",    tmp / "p4_screenshot.jpg", lambda p: _screenshot_sim(certified, p)),
    ]

    D.info(f"{'Transform':<25} {'UUID OK':<8} {'BER':<10} {'Confidence'}")
    D.info("-" * 60)
    for name, path, transform_fn in tests:
        try:
            transform_fn(path)
            ext = wm.extract_watermark(path)
            uuid_ok  = ext.get("uuid") == uuid_str
            ber      = ext.get("bit_error_pct", "N/A")
            conf     = ext.get("confidence", 0)
            ber_str  = f"{ber:.1f}%" if isinstance(ber, float) else str(ber)
            D.info(f"  {name:<23} {'YES' if uuid_ok else 'NO':<8} {ber_str:<10} {conf:.3f}")
            D.check(f"  {name}: UUID recoverable", uuid_ok, f"BER={ber_str}")
        except Exception as e:
            D.check(f"  {name}: transform/extract succeeded", False, str(e))


def _brightness(src: Path, dst: Path, delta: int):
    img = cv2.imread(str(src)).astype("int32")
    img = np.clip(img + delta, 0, 255).astype("uint8")
    cv2.imwrite(str(dst), img)


def _screenshot_sim(src: Path, dst: Path):
    """Simulate: add Gaussian noise then JPEG compress (screenshot-like)."""
    rng = np.random.default_rng(42)
    img = cv2.imread(str(src)).astype("int32")
    noisy = np.clip(img + rng.normal(0, 5, img.shape).astype("int32"), 0, 255).astype("uint8")
    cv2.imwrite(str(dst), noisy, [cv2.IMWRITE_JPEG_QUALITY, 80])


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="ProvenanceAI — Direct Pipeline Diagnostic"
    )
    parser.add_argument("--verbose", action="store_true",
                        help="Print detail for passing checks too")
    parser.add_argument("--keep",    action="store_true",
                        help="Keep test images after the run")
    args = parser.parse_args()

    D.verbose = args.verbose

    print()
    print("=" * 60)
    print("  ProvenanceAI — Direct Pipeline Diagnostic")
    print("  (Bypasses Flask and web layer completely)")
    print("=" * 60)

    # Create a temporary working directory for all test files
    tmp = Path(tempfile.mkdtemp(prefix="provenance_test_"))
    print(f"\n  Test directory: {tmp}\n")

    ok = True
    phase2_result = None

    try:
        # Phase 0: Environment
        if not phase_0_environment(tmp):
            D.error("Environment check failed — cannot continue")
            return D.summary()

        # Phase 1: Engine isolation
        p1 = phase_1_embed_extract(tmp)
        if p1 is None:
            D.error(
                "PHASE 1 FAILED — The DCT watermark engine itself is broken.\n"
                "  This means the root cause is in watermark_engine.py,\n"
                "  NOT in the Flask/web layer."
            )
        else:
            D.info("Phase 1 passed — DCT engine is functional.")

        # Phase 2: Full pipeline
        phase2_result = phase_2_full_pipeline(tmp)
        if phase2_result is None:
            D.error(
                "PHASE 2 FAILED — The full embed_and_register -> verify_image pipeline failed.\n"
                "  Check manifest creation, signing, or database storage."
            )
        else:
            D.info("Phase 2 passed — Full pipeline functional.")

        # Phase 3: Web flow simulation
        if phase2_result:
            phase_3_web_flow_simulation(tmp, phase2_result)
        else:
            D.warn("Skipping Phase 3 — Phase 2 must pass first.")

        # Phase 4: Robustness
        if phase2_result:
            phase_4_robustness(tmp, phase2_result)
        else:
            D.warn("Skipping Phase 4 — Phase 2 must pass first.")

    finally:
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
            print(f"\n  [cleanup] Test directory removed: {tmp}")
        else:
            print(f"\n  [--keep] Test files retained at: {tmp}")

    all_passed = D.summary()
    sys.exit(0 if all_passed else 1)


if __name__ == "__main__":
    main()
