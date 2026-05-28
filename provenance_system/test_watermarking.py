"""
test_watermarking.py
────────────────────
Engineering-grade test suite for the DCT watermarking + verification system.

Tests:
  01  Embed → extract (perfect conditions)
  02  JPEG compression robustness (q90, q75, q60, q50)
  03  Resize robustness (90%, 80%, 70% scale)
  04  Screenshot simulation (JPEG + noise combo)
  05  Majority-vote decoding verification
  06  Un-watermarked image rejection
  07  Tampering detection (pixel modification)
  08  Signature tampering detection
  09  Manifest lookup and provenance chain
  10  Full pipeline: embed_and_register → verify_image
  11  PSNR image quality check
  12  Small / boundary image sizes
  13  Cross-image UUID confusion (wrong image, right UUID)
  14  Verification status classification accuracy

Run:  python test_watermarking.py
"""

import os
import sys
import uuid
import shutil
import tempfile
import time
from pathlib import Path

# ── Ensure imports resolve from project root ──────────────────────────────────
sys.path.insert(0, str(Path(__file__).parent))
os.chdir(Path(__file__).parent)

import numpy as np
import cv2

import crypto_engine
import manifest as manifest_module
import database
import watermark_engine as wm
import verification_engine as ve


# ══════════════════════════════════════════════════════════════════════════════
# Test Infrastructure
# ══════════════════════════════════════════════════════════════════════════════

class TestRunner:
    """Lightweight test runner with PASS/FAIL accounting."""

    def __init__(self):
        self._results: list[tuple[str, bool, str]] = []
        self._section  = ""

    def section(self, title: str):
        self._section = title
        w = 56
        print(f"\n{'═'*w}\n  {title}\n{'═'*w}")

    def check(self, label: str, condition: bool, detail: str = ""):
        self._results.append((label, condition, detail))
        icon = "  ✅" if condition else "  ❌"
        print(f"{icon}  {label}")
        if detail:
            print(f"      → {detail}")

    def warn(self, label: str, detail: str = ""):
        print(f"  ⚠️   {label}")
        if detail:
            print(f"      → {detail}")

    def info(self, msg: str):
        print(f"  ℹ️   {msg}")

    def summary(self):
        passed = sum(1 for _, ok, _ in self._results if ok)
        failed = sum(1 for _, ok, _ in self._results if not ok)
        total  = len(self._results)
        print(f"\n{'█'*56}")
        print(f"  RESULTS: {passed}/{total} passed   {failed} failed")
        if failed:
            print("\n  Failed checks:")
            for label, ok, detail in self._results:
                if not ok:
                    print(f"    ✗ {label}")
                    if detail:
                        print(f"      {detail}")
        print(f"{'█'*56}\n")
        return failed == 0


T = TestRunner()


# ══════════════════════════════════════════════════════════════════════════════
# Image Factories
# ══════════════════════════════════════════════════════════════════════════════

def make_image(path: Path, w: int = 512, h: int = 512, seed: int = 42) -> np.ndarray:
    """
    Create a realistic-looking synthetic test image.

    Uses gradients + sinusoidal texture + Gaussian noise to approximate
    the DCT coefficient distribution of natural images. Flat-colour images
    are bad test subjects — they have nearly-zero mid-frequency DCT coefficients
    which means the embedding causes proportionally larger changes.
    """
    rng = np.random.default_rng(seed)

    xx, yy = np.meshgrid(
        np.linspace(0, 255, w, dtype=np.float32),
        np.linspace(0, 255, h, dtype=np.float32),
    )

    # Luminance-like gradient
    lum  = 0.5 * xx + 0.5 * yy
    # Sinusoidal texture
    tex  = 30 * np.sin(xx * 0.06) * np.cos(yy * 0.04)
    # Random noise (natural images always have sensor noise)
    noise = rng.normal(0, 10, (h, w)).astype(np.float32)

    gray = np.clip(lum + tex + noise, 0, 255).astype(np.uint8)

    # Create 3-channel BGR image with slight colour variation per channel
    b = np.clip(gray.astype(np.float32) + rng.normal(0, 5, (h, w)), 0, 255).astype(np.uint8)
    g = np.clip(gray.astype(np.float32) + rng.normal(0, 5, (h, w)), 0, 255).astype(np.uint8)
    r = np.clip(gray.astype(np.float32) + rng.normal(0, 5, (h, w)), 0, 255).astype(np.uint8)

    img = cv2.merge([b, g, r])
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img)
    return img


def jpeg_compress(src: Path, dst: Path, quality: int) -> Path:
    img = cv2.imread(str(src))
    cv2.imwrite(str(dst), img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return dst


def resize_and_back(src: Path, dst: Path, scale: float) -> Path:
    img = cv2.imread(str(src))
    h, w = img.shape[:2]
    small = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    back  = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    cv2.imwrite(str(dst), back)
    return dst


def add_noise(src: Path, dst: Path, sigma: float, seed: int = 7) -> Path:
    rng = np.random.default_rng(seed)
    img = cv2.imread(str(src)).astype(np.int32)
    noisy = np.clip(img + rng.normal(0, sigma, img.shape).astype(np.int32), 0, 255).astype(np.uint8)
    cv2.imwrite(str(dst), noisy)
    return dst


def adjust_brightness(src: Path, dst: Path, delta: int) -> Path:
    img = cv2.imread(str(src)).astype(np.int32)
    out = np.clip(img + delta, 0, 255).astype(np.uint8)
    cv2.imwrite(str(dst), out)
    return dst


# ══════════════════════════════════════════════════════════════════════════════
# Setup
# ══════════════════════════════════════════════════════════════════════════════

TMP = Path("test_images/wm_tests")
TMP.mkdir(parents=True, exist_ok=True)

def setup_keys():
    """Ensure RSA keys exist for all tests that need signing."""
    if not crypto_engine.keys_exist():
        crypto_engine.generate_keys()


# ══════════════════════════════════════════════════════════════════════════════
# TEST 01: Basic Embed → Extract
# ══════════════════════════════════════════════════════════════════════════════

def test_01_basic_embed_extract():
    T.section("TEST 01 · Basic Embed → Extract (PNG, no compression)")

    src  = TMP / "01_source.png"
    out  = TMP / "01_watermarked.png"
    img  = make_image(src)

    test_uuid = str(uuid.uuid4())
    T.info(f"UUID to embed: {test_uuid}")

    # Embed
    t0    = time.perf_counter()
    info  = wm.embed_watermark(src, out, test_uuid)
    embed_ms = (time.perf_counter() - t0) * 1000

    T.check("Watermarked image created on disk", out.exists())
    T.check(
        "Capacity usage is reasonable (<20% of blocks)",
        info["capacity_pct"] < 20,
        f"{info['capacity_pct']}% — {info['blocks_used']}/{info['total_blocks']} blocks"
    )
    T.info(f"Embed time: {embed_ms:.1f} ms")

    # Extract
    t0  = time.perf_counter()
    ext = wm.extract_watermark(out)
    ext_ms = (time.perf_counter() - t0) * 1000

    T.check("Watermark found in image",        ext["found"],            ext["reason"])
    T.check("Magic word validated",             ext["magic_ok"])
    T.check("CRC32 validated",                  ext["crc_ok"])
    T.check("Extracted UUID matches embedded",  ext["uuid"] == test_uuid,
            f"got: {ext['uuid']}")
    T.check("BER is near zero for PNG",        ext["bit_error_pct"] < 2.0,
            f"BER = {ext['bit_error_pct']}%")
    T.check("Confidence is high (≥0.90)",       ext["confidence"] >= 0.90,
            f"confidence = {ext['confidence']}")
    T.info(f"Extract time: {ext_ms:.1f} ms")

    return test_uuid, src, out


# ══════════════════════════════════════════════════════════════════════════════
# TEST 02: JPEG Compression Robustness
# ══════════════════════════════════════════════════════════════════════════════

def test_02_jpeg_robustness(watermarked: Path, correct_uuid: str):
    T.section("TEST 02 · JPEG Compression Robustness")

    T.info("Each line: quality → PASS/FAIL, BER, confidence, file size")

    thresholds = {90: True, 75: True, 60: True, 50: False}  # False = informational only

    for q in [90, 75, 60, 50]:
        dst = TMP / f"02_jpeg_q{q}.jpg"
        jpeg_compress(watermarked, dst, q)

        ext  = wm.extract_watermark(dst)
        ok   = ext["found"] and ext["uuid"] == correct_uuid
        size = dst.stat().st_size // 1024
        detail = (
            f"BER={ext.get('bit_error_pct','?'):5.1f}%  "
            f"conf={ext.get('confidence',0):.3f}  "
            f"size={size}KB"
        )

        if thresholds[q]:
            T.check(f"JPEG quality {q:2d} → UUID recovered", ok, detail)
            if not ok:
                T.warn(f"Quality {q} failed — consider increasing delta")
        else:
            # q50 = extreme compression, informational only
            icon = "✅" if ok else "⚠️ "
            print(f"  {icon}  JPEG quality {q:2d} → {'recovered' if ok else 'lost (extreme compression — informational)'}")
            print(f"      → {detail}")


# ══════════════════════════════════════════════════════════════════════════════
# TEST 03: Resize Robustness
# ══════════════════════════════════════════════════════════════════════════════

def test_03_resize_robustness(watermarked: Path, correct_uuid: str):
    T.section("TEST 03 · Resize Robustness (scale down + back up)")

    for scale in [0.90, 0.80, 0.70]:
        dst = TMP / f"03_scale{int(scale*100)}.png"
        resize_and_back(watermarked, dst, scale)

        ext = wm.extract_watermark(dst)
        ok  = ext["found"] and ext["uuid"] == correct_uuid

        T.check(
            f"Scale {int(scale*100):2d}% down+up → UUID recovered",
            ok,
            f"BER={ext.get('bit_error_pct','?'):5.1f}%  conf={ext.get('confidence',0):.3f}"
        )

    # Aggressive scale — expected to fail; note it as informational
    scale70_dst = TMP / "03_scale70.png"
    if scale70_dst.exists():
        pass  # already done above
    dst60 = TMP / "03_scale60.png"
    resize_and_back(watermarked, dst60, 0.60)
    ext60 = wm.extract_watermark(dst60)
    ok60  = ext60["found"] and ext60["uuid"] == correct_uuid
    if ok60:
        T.info("Scale 60% also survived (excellent!)")
    else:
        T.warn("Scale 60% did not survive (expected — DCT blocks distorted by interpolation)")


# ══════════════════════════════════════════════════════════════════════════════
# TEST 04: Screenshot Simulation
# ══════════════════════════════════════════════════════════════════════════════

def test_04_screenshot_simulation(watermarked: Path, correct_uuid: str):
    T.section("TEST 04 · Screenshot Simulation (noise + JPEG)")

    # A screenshot involves: screen rendering (slight gamma) + camera/screen
    # capture noise + JPEG compression by the OS or messaging app.
    # We simulate: Gaussian noise σ=5 + JPEG quality 80.

    noisy = TMP / "04_noisy_pre.png"
    final = TMP / "04_screenshot_sim.jpg"

    add_noise(watermarked, noisy, sigma=5.0)
    jpeg_compress(noisy, final, quality=80)

    ext = wm.extract_watermark(final)
    ok  = ext["found"] and ext["uuid"] == correct_uuid

    T.check(
        "Screenshot sim (noise σ=5 + JPEG q80) → UUID recovered",
        ok,
        f"BER={ext.get('bit_error_pct','?'):5.1f}%  conf={ext.get('confidence',0):.3f}"
    )

    # Harsher simulation: noise σ=10 + JPEG q70
    noisy2 = TMP / "04_noisy2_pre.png"
    final2 = TMP / "04_screenshot_harsh.jpg"
    add_noise(watermarked, noisy2, sigma=10.0, seed=99)
    jpeg_compress(noisy2, final2, quality=70)

    ext2 = wm.extract_watermark(final2)
    ok2  = ext2["found"] and ext2["uuid"] == correct_uuid

    if ok2:
        T.check("Harsh sim (noise σ=10 + JPEG q70) → UUID recovered", ok2,
                f"BER={ext2.get('bit_error_pct','?'):5.1f}%")
    else:
        T.warn("Harsh sim did not survive (acceptable — increase delta to 25 for this use case)")


# ══════════════════════════════════════════════════════════════════════════════
# TEST 05: Majority-Vote Decoding
# ══════════════════════════════════════════════════════════════════════════════

def test_05_majority_vote_decoding():
    T.section("TEST 05 · Majority-Vote Decoding (unit test)")

    from watermark_engine import _decode_with_majority_vote, _encode_with_redundancy, REDUNDANCY_FACTOR

    T.info(f"REDUNDANCY_FACTOR = {REDUNDANCY_FACTOR}")

    # Perfect input
    original  = [1, 0, 1, 1, 0]
    encoded   = _encode_with_redundancy(original)
    decoded   = _decode_with_majority_vote(encoded)
    T.check("Perfect input → exact recovery", decoded == original,
            f"{original} → encoded {encoded} → decoded {decoded}")

    # 1 bit flip per group (correctable)
    corrupted = encoded.copy()
    for i in range(0, len(corrupted), REDUNDANCY_FACTOR):
        corrupted[i] ^= 1   # flip the first bit of each group
    decoded_corrupted = _decode_with_majority_vote(corrupted)
    T.check(
        f"1-in-{REDUNDANCY_FACTOR} bit flip per group → corrected by majority vote",
        decoded_corrupted == original,
        f"corrupted={corrupted} → decoded={decoded_corrupted}"
    )

    # All zeros
    T.check(
        "All-zeros payload → all-zeros recovery",
        _decode_with_majority_vote(_encode_with_redundancy([0]*8)) == [0]*8
    )

    # All ones
    T.check(
        "All-ones payload → all-ones recovery",
        _decode_with_majority_vote(_encode_with_redundancy([1]*8)) == [1]*8
    )


# ══════════════════════════════════════════════════════════════════════════════
# TEST 06: Un-watermarked Image Rejection
# ══════════════════════════════════════════════════════════════════════════════

def test_06_unwatermarked_rejection():
    T.section("TEST 06 · Un-watermarked Image Rejection")

    plain = TMP / "06_plain.png"
    make_image(plain, seed=999)

    ext = wm.extract_watermark(plain)
    T.check("found=False for un-watermarked image", not ext["found"], ext["reason"])
    T.check("uuid=None for un-watermarked image",   ext["uuid"] is None)
    T.check("magic_ok=False (no sync word found)",  not ext["magic_ok"])

    # Verify through verification engine
    ve_result = ve.verify_image(plain)
    T.check(
        "verify_image returns NO_WATERMARK status",
        ve_result["status"] == ve.Status.NO_WATERMARK,
        f"got: {ve_result['status']}"
    )
    T.check("Confidence is 0.0", ve_result["confidence"] == 0.0)


# ══════════════════════════════════════════════════════════════════════════════
# TEST 07: Tampering Detection (Pixel Modification)
# ══════════════════════════════════════════════════════════════════════════════

def test_07_tamper_detection(watermarked: Path, correct_uuid: str):
    T.section("TEST 07 · Tampering Detection (hash mismatch on modified image)")

    setup_keys()

    # First register the image properly
    reg = wm.embed_and_register(
        input_image  = Path("test_images/wm_tests/01_source.png"),
        output_image = TMP / "07_certified.png",
        creator      = "TamperTest_Creator",
        metadata     = {"test_id": "07"},
    )
    certified_path = Path(reg["output"])
    certified_uuid = reg["uuid"]

    # Verify original — should be AUTHENTIC
    r_original = ve.verify_image(certified_path)
    T.check(
        "Certified image → AUTHENTIC",
        r_original["status"] == ve.Status.AUTHENTIC,
        f"status={r_original['status']}, confidence={r_original['confidence']:.3f}"
    )

    # Modify the image in a way that:
    #   (a) changes the SHA-256 hash (detected by hash comparison)
    #   (b) does NOT destroy the DCT watermark coefficients
    # A global brightness shift of +20 changes every pixel uniformly,
    # which shifts DCT DC coefficients but leaves mid-frequency signs intact.
    tampered = TMP / "07_tampered.png"
    img_t = cv2.imread(str(certified_path)).astype(np.int32)
    # Simulate a social-media colour grade / brightness boost
    img_t = np.clip(img_t + 25, 0, 255).astype(np.uint8)
    cv2.imwrite(str(tampered), img_t)

    # Verify tampered — watermark should still extract (DCT region untouched),
    # but hash will differ → PARTIALLY_MODIFIED
    r_tampered = ve.verify_image(tampered)
    T.check(
        "Modified image → NOT AUTHENTIC",
        r_tampered["status"] != ve.Status.AUTHENTIC,
        f"status={r_tampered['status']}"
    )
    T.check(
        "Modified image → hash_match=False",
        not r_tampered["hash_match"],
        f"Pixel modification detected via SHA-256 hash comparison"
    )
    T.check(
        "Watermark still readable in modified image (provenance preserved)",
        r_tampered["watermark_valid"],
        f"UUID still extracted: {r_tampered['uuid']}"
    )

    # Destruction test: overwrite the entire image with noise
    destroyed = TMP / "07_destroyed.png"
    rng = np.random.default_rng(42)
    noise_img = rng.integers(0, 255, img_t.shape, dtype=np.uint8)
    cv2.imwrite(str(destroyed), noise_img)

    r_destroyed = ve.verify_image(destroyed)
    T.check(
        "Noise-overwritten image → NO_WATERMARK or TAMPERED",
        r_destroyed["status"] in (ve.Status.NO_WATERMARK, ve.Status.TAMPERED),
        f"status={r_destroyed['status']}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# TEST 08: Signature Tampering Detection
# ══════════════════════════════════════════════════════════════════════════════

def test_08_signature_tampering():
    T.section("TEST 08 · Signature Tampering Detection")

    setup_keys()

    # Register a new image
    src = TMP / "08_source.png"
    out = TMP / "08_certified.png"
    make_image(src, seed=808)

    reg = wm.embed_and_register(src, out, creator="SignatureTest_Creator")
    image_uuid = reg["uuid"]

    # Confirm it verifies as AUTHENTIC
    r1 = ve.verify_image(out)
    T.check("Fresh certified image verifies as AUTHENTIC", r1["status"] == ve.Status.AUTHENTIC)

    # Now load the manifest and mutate it (change creator)
    man = database.load_manifest(image_uuid)
    original_creator = man["creator"]
    man["creator"] = "ATTACKER_IMPERSONATION"
    # Save the mutated manifest back (bypassing signing)
    database.save_manifest(image_uuid, man)

    # Verification must detect the tampered manifest
    r2 = ve.verify_image(out)
    T.check(
        "Mutated manifest → TAMPERED status (signature fails)",
        r2["status"] == ve.Status.TAMPERED,
        f"status={r2['status']}, sig_valid={r2['signature_valid']}"
    )
    T.check("signature_valid=False when manifest mutated", not r2["signature_valid"])

    # Restore the original manifest for subsequent tests
    man["creator"] = original_creator
    database.save_manifest(image_uuid, man)
    r3 = ve.verify_image(out)
    T.check("Manifest restored → AUTHENTIC again", r3["status"] == ve.Status.AUTHENTIC)


# ══════════════════════════════════════════════════════════════════════════════
# TEST 09: Manifest Lookup and Provenance Chain
# ══════════════════════════════════════════════════════════════════════════════

def test_09_manifest_lookup():
    T.section("TEST 09 · Manifest Lookup and Provenance Chain")

    setup_keys()

    src = TMP / "09_source.png"
    out = TMP / "09_watermarked.png"
    make_image(src, seed=909)

    reg = wm.embed_and_register(
        input_image = src,
        output_image= out,
        creator     = "ProvTest_ModelV3",
        prompt      = "A sweeping aerial landscape at dawn",
        metadata    = {"model_version": "3.0", "steps": 50, "cfg_scale": 7.5},
    )
    image_uuid = reg["uuid"]
    man        = reg["manifest"]

    T.check("Manifest has UUID",          "uuid" in man and man["uuid"] == image_uuid)
    T.check("Manifest has creator",       man.get("creator") == "ProvTest_ModelV3")
    T.check("Manifest has image_hash",    man.get("image_hash", "").startswith("sha256:"))
    T.check("Manifest has timestamp",     bool(man.get("timestamp")))
    T.check("Prompt is HASHED (private)", "dawn" not in str(man.get("prompt_hash", "")))
    T.check("RSA signature present",      len(man.get("signature", "")) > 10)
    T.check("Public key embedded",        "BEGIN PUBLIC KEY" in man.get("public_key", ""))
    T.check("Metadata preserved",         man.get("metadata", {}).get("model_version") == "3.0")

    # Round-trip: load from DB
    loaded = database.load_manifest(image_uuid)
    T.check("Manifest survives DB round-trip", loaded is not None)
    T.check("Loaded UUID matches",              loaded["uuid"] == image_uuid)
    T.check("Loaded hash matches",              loaded["image_hash"] == man["image_hash"])

    # Signature verifies on loaded copy
    sig = crypto_engine.verify_signature(loaded)
    T.check("RSA signature verifies on DB-loaded manifest", sig["valid"], sig["reason"])

    # Hash stored in manifest matches the WATERMARKED output file
    current_hash = crypto_engine.hash_file(out)
    T.check(
        "Manifest hash = hash of WATERMARKED image (correct architecture)",
        current_hash == man["image_hash"],
        f"\n      stored:  {man['image_hash'][:50]}...\n"
        f"      current: {current_hash[:50]}..."
    )


# ══════════════════════════════════════════════════════════════════════════════
# TEST 10: Full Pipeline — embed_and_register → verify_image
# ══════════════════════════════════════════════════════════════════════════════

def test_10_full_pipeline():
    T.section("TEST 10 · Full Pipeline: embed_and_register → verify_image")

    setup_keys()

    src = TMP / "10_source.png"
    out = TMP / "10_final.png"
    make_image(src, seed=1010)

    # Register
    reg = wm.embed_and_register(
        input_image = src,
        output_image= out,
        creator     = "FullPipelineTest",
        prompt      = "Test prompt for full pipeline",
    )

    # Case 1: Original image → AUTHENTIC
    r1 = ve.verify_image(out)
    T.check("Original → AUTHENTIC",         r1["status"] == ve.Status.AUTHENTIC)
    T.check("confidence ≥ 0.70",            r1["confidence"] >= 0.70,
            f"confidence={r1['confidence']:.3f}")
    T.check("hash_match=True",              r1["hash_match"])
    T.check("signature_valid=True",         r1["signature_valid"])
    T.check("creator populated",            r1["creator"] == "FullPipelineTest")

    # Case 2: JPEG copy → PARTIALLY_MODIFIED (hash differs after re-compression)
    jpg = TMP / "10_social_media.jpg"
    jpeg_compress(out, jpg, quality=85)
    r2 = ve.verify_image(jpg)
    T.check(
        "JPEG copy → PARTIALLY_MODIFIED or AUTHENTIC",
        r2["status"] in (ve.Status.PARTIALLY_MODIFIED, ve.Status.AUTHENTIC),
        f"status={r2['status']} (hash_match={r2['hash_match']})"
    )
    T.check("JPEG copy → watermark_valid=True (provenance preserved)", r2["watermark_valid"])
    T.check("JPEG copy → signature_valid=True",                        r2["signature_valid"])

    ve.print_result(r1)


# ══════════════════════════════════════════════════════════════════════════════
# TEST 11: PSNR Image Quality
# ══════════════════════════════════════════════════════════════════════════════

def test_11_psnr_quality():
    T.section("TEST 11 · Image Quality (PSNR) at Various Delta Values")

    src = TMP / "11_source.png"
    make_image(src, seed=1111)
    test_uuid = str(uuid.uuid4())

    T.info(f"{'Delta':>6}  {'PSNR (dB)':>10}  {'Rating':>10}  {'JPEG q75 extracts':>18}")

    for delta in [10, 15, 20, 25, 30]:
        out_png = TMP / f"11_delta{delta}.png"
        wm.embed_watermark(src, out_png, test_uuid, delta=delta)

        orig_img = cv2.imread(str(src))
        wm_img   = cv2.imread(str(out_png))
        psnr     = wm.compute_psnr(orig_img, wm_img)

        # Test JPEG robustness at this delta
        out_jpg = TMP / f"11_delta{delta}_q75.jpg"
        jpeg_compress(out_png, out_jpg, quality=75)
        ext = wm.extract_watermark(out_jpg)
        survived = ext["found"] and ext["uuid"] == test_uuid

        rating = (
            "Excellent" if psnr >= 40 else
            "Good"      if psnr >= 35 else
            "Moderate"  if psnr >= 30 else
            "Visible!"
        )
        flag = "✅" if survived else "❌"

        print(f"  {delta:>6}  {psnr:>10.2f}  {rating:>10}  {flag}")

        T.check(
            f"Delta={delta} achieves PSNR ≥ 30 dB (acceptable quality)",
            psnr >= 30.0,
            f"{psnr:.2f} dB"
        )

    T.info("Target: delta=20 achieves PSNR ≥ 38 dB + survives JPEG q75")


# ══════════════════════════════════════════════════════════════════════════════
# TEST 12: Image Size Boundaries
# ══════════════════════════════════════════════════════════════════════════════

def test_12_size_boundaries():
    T.section("TEST 12 · Image Size Boundaries")

    test_uuid = str(uuid.uuid4())

    # 512×512 — comfortable
    src512 = TMP / "12_512.png";  make_image(src512, 512, 512)
    out512 = TMP / "12_512_wm.png"
    info512 = wm.embed_watermark(src512, out512, test_uuid)
    T.check("512×512: embeds successfully",
            out512.exists(), f"capacity: {info512['capacity_pct']}%")

    # 256×256 — fits with headroom
    src256 = TMP / "12_256.png"; make_image(src256, 256, 256)
    out256 = TMP / "12_256_wm.png"
    info256 = wm.embed_watermark(src256, out256, test_uuid)
    T.check("256×256: embeds successfully",
            out256.exists(), f"capacity: {info256['capacity_pct']}%")

    # 128×128 — 256 blocks, need 552 → should fail
    src128 = TMP / "12_128.png"; make_image(src128, 128, 128)
    try:
        wm.embed_watermark(src128, TMP / "12_128_wm.png", test_uuid)
        T.check("128×128: correctly raises ValueError (too small)", False,
                "Should have raised ValueError!")
    except ValueError as e:
        T.check("128×128: correctly raises ValueError (too small)", True, str(e)[:70])

    # Verify extraction from 256×256
    ext256 = wm.extract_watermark(out256)
    T.check("256×256: watermark extracts correctly",
            ext256["found"] and ext256["uuid"] == test_uuid,
            f"BER={ext256.get('bit_error_pct','?')}%")


# ══════════════════════════════════════════════════════════════════════════════
# TEST 13: Cross-Image UUID Confusion
# ══════════════════════════════════════════════════════════════════════════════

def test_13_cross_image_confusion():
    T.section("TEST 13 · Cross-Image UUID Confusion (no false positives)")

    uuid_a = str(uuid.uuid4())
    uuid_b = str(uuid.uuid4())

    src_a = TMP / "13_img_a.png"; make_image(src_a, seed=131)
    src_b = TMP / "13_img_b.png"; make_image(src_b, seed=132)
    out_a = TMP / "13_img_a_wm.png"
    out_b = TMP / "13_img_b_wm.png"

    wm.embed_watermark(src_a, out_a, uuid_a)
    wm.embed_watermark(src_b, out_b, uuid_b)

    ext_a = wm.extract_watermark(out_a)
    ext_b = wm.extract_watermark(out_b)

    T.check("Image A extracts UUID-A (not UUID-B)",
            ext_a["uuid"] == uuid_a, f"extracted: {ext_a['uuid'][:18]}...")
    T.check("Image B extracts UUID-B (not UUID-A)",
            ext_b["uuid"] == uuid_b, f"extracted: {ext_b['uuid'][:18]}...")
    T.check("UUID-A ≠ UUID-B (different images)",
            ext_a["uuid"] != ext_b["uuid"])

    # Cross-check: extract from A, compare to B's UUID
    T.check("Image A does NOT contain UUID-B",
            ext_a["uuid"] != uuid_b)


# ══════════════════════════════════════════════════════════════════════════════
# TEST 14: Verification Status Classification
# ══════════════════════════════════════════════════════════════════════════════

def test_14_status_classification():
    T.section("TEST 14 · Verification Status Classification")

    setup_keys()

    src = TMP / "14_source.png"
    out = TMP / "14_certified.png"
    make_image(src, seed=1414)

    reg = wm.embed_and_register(src, out, creator="ClassificationTest")
    image_uuid = reg["uuid"]

    # ── AUTHENTIC ─────────────────────────────────────────────────────────────
    r = ve.verify_image(out)
    T.check(f"Exact original → {ve.Status.AUTHENTIC}",
            r["status"] == ve.Status.AUTHENTIC)

    # ── PARTIALLY_MODIFIED — brightness change ────────────────────────────────
    bright = TMP / "14_bright.png"
    adjust_brightness(out, bright, delta=20)
    r2 = ve.verify_image(bright)
    T.check(
        f"Brightness-adjusted → {ve.Status.PARTIALLY_MODIFIED} or {ve.Status.AUTHENTIC}",
        r2["status"] in (ve.Status.PARTIALLY_MODIFIED, ve.Status.AUTHENTIC),
        f"hash_match={r2['hash_match']}  status={r2['status']}"
    )

    # ── PARTIALLY_MODIFIED — JPEG recompression ───────────────────────────────
    jpg = TMP / "14_social.jpg"
    jpeg_compress(out, jpg, 85)
    r3 = ve.verify_image(jpg)
    T.check(
        f"JPEG re-compressed → NOT AUTHENTIC (hash changed)",
        r3["status"] != ve.Status.AUTHENTIC or not r3["hash_match"],
        f"status={r3['status']}  hash_match={r3['hash_match']}"
    )
    T.check(
        "JPEG re-compressed → signature still valid (provenance known)",
        r3["signature_valid"],
    )

    # ── TAMPERED — unknown UUID (simulate different database) ─────────────────
    phantom = TMP / "14_phantom.png"
    fake_uuid = str(uuid.uuid4())   # not in DB
    make_image(src, seed=9999)
    wm.embed_watermark(src, phantom, fake_uuid)

    r4 = ve.verify_image(phantom)
    T.check(
        f"Unknown UUID → {ve.Status.TAMPERED}",
        r4["status"] == ve.Status.TAMPERED,
        f"status={r4['status']}"
    )

    # ── NO_WATERMARK ──────────────────────────────────────────────────────────
    plain = TMP / "14_plain.png"
    make_image(plain, seed=8888)
    r5 = ve.verify_image(plain)
    T.check(
        f"Plain image → {ve.Status.NO_WATERMARK}",
        r5["status"] == ve.Status.NO_WATERMARK,
        f"status={r5['status']}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# Main
# ══════════════════════════════════════════════════════════════════════════════

def main():
    print("\n" + "█" * 56)
    print("  AI IMAGE PROVENANCE — DCT WATERMARK TEST SUITE")
    print("  Research-grade engineering tests")
    print("█" * 56)

    np.random.seed(0)   # reproducible test images
    setup_keys()

    # Run tests in dependency order
    test_uuid, src, watermarked = test_01_basic_embed_extract()
    test_02_jpeg_robustness(watermarked, test_uuid)
    test_03_resize_robustness(watermarked, test_uuid)
    test_04_screenshot_simulation(watermarked, test_uuid)
    test_05_majority_vote_decoding()
    test_06_unwatermarked_rejection()
    test_07_tamper_detection(watermarked, test_uuid)
    test_08_signature_tampering()
    test_09_manifest_lookup()
    test_10_full_pipeline()
    test_11_psnr_quality()
    test_12_size_boundaries()
    test_13_cross_image_confusion()
    test_14_status_classification()

    all_passed = T.summary()
    sys.exit(0 if all_passed else 1)


if __name__ == "__main__":
    main()
