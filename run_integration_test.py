"""
run_integration_test.py
Full HTTP integration test against the running Flask server.
Run with: python run_integration_test.py
"""

import sys
import json
import tempfile
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import requests
import cv2
import numpy as np

BASE = "http://localhost:5000"

def make_test_image(path: Path, w=512, h=512):
    """Make a realistic gradient PNG for testing."""
    rng = np.random.default_rng(42)
    xx, yy = np.meshgrid(
        np.linspace(0, 255, w, dtype=np.float32),
        np.linspace(0, 255, h, dtype=np.float32),
    )
    lum   = 0.5 * xx + 0.5 * yy
    tex   = 30 * np.sin(xx * 0.06) * np.cos(yy * 0.04)
    noise = rng.normal(0, 10, (h, w)).astype(np.float32)
    gray  = np.clip(lum + tex + noise, 0, 255).astype(np.uint8)
    b = np.clip(gray.astype(np.float32) + rng.normal(0, 5, (h, w)), 0, 255).astype(np.uint8)
    g = np.clip(gray.astype(np.float32) + rng.normal(0, 5, (h, w)), 0, 255).astype(np.uint8)
    r = np.clip(gray.astype(np.float32) + rng.normal(0, 5, (h, w)), 0, 255).astype(np.uint8)
    img = cv2.merge([b, g, r])
    cv2.imwrite(str(path), img)
    return img

def pf(label, ok, detail=""):
    icon = "PASS" if ok else "FAIL"
    print(f"  {icon}  {label}")
    if detail:
        print(f"        {detail}")
    return ok

def section(title):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print("="*60)

failures = 0
def check(label, cond, detail=""):
    global failures
    ok = pf(label, cond, detail)
    if not ok:
        failures += 1
    return ok

def main():
    global failures
    tmp = Path(tempfile.mkdtemp(prefix="provtest_http_"))
    print(f"\nProvenanceAI — HTTP Integration Test")
    print(f"  Base URL: {BASE}")
    print(f"  Tmp dir:  {tmp}\n")

    s = requests.Session()

    # ── Phase 0: Server reachability ──────────────────────────────────────────
    section("PHASE 0 — Server Reachability")
    try:
        r = s.get(BASE, allow_redirects=True, timeout=5)
        check("Server responds", r.status_code in (200, 302, 401), f"HTTP {r.status_code}")
        check("Login page served", "Sign In" in r.text or "login" in r.url.lower(), r.url)
    except Exception as e:
        check("Server responds", False, str(e))
        print(f"\n  ERROR: Cannot reach server at {BASE}. Is main.py running?")
        sys.exit(1)

    # ── Phase 1: Auth ─────────────────────────────────────────────────────────
    section("PHASE 1 — Authentication")

    # Register
    r = s.post(f"{BASE}/auth/register", data={
        "email": "integtest@example.com",
        "password": "integpass123",
        "display_name": "IntegTest",
        "confirm_password": "integpass123",
    }, allow_redirects=True)
    registered = r.status_code == 200 and "dashboard" in r.url.lower()
    if not registered:
        # May already exist — try login
        r = s.post(f"{BASE}/auth/login", data={
            "email": "integtest@example.com",
            "password": "integpass123",
        }, allow_redirects=True)
        logged_in = r.status_code == 200 and "dashboard" in r.url.lower()
    else:
        logged_in = True

    check("Authenticated (registered or logged in)", logged_in, f"Final URL: {r.url}")
    if not logged_in:
        print("  ABORT: Cannot authenticate. All remaining tests will fail.")
        sys.exit(1)

    # ── Phase 2: Image Upload & Certification ─────────────────────────────────
    section("PHASE 2 — Upload & Certify")

    src = tmp / "source.png"
    make_test_image(src)
    check("Test image created", src.exists(), f"{src.stat().st_size} bytes")

    with open(src, "rb") as f:
        r = s.post(f"{BASE}/api/upload",
                   files={"image": ("source.png", f, "image/png")},
                   timeout=30)

    check("POST /api/upload: HTTP 200", r.status_code == 200, f"HTTP {r.status_code}")

    try:
        data = r.json()
    except Exception as e:
        check("Response is valid JSON", False, str(e))
        sys.exit(1)

    check("success == true",       data.get("success") is True, str(data.get("error")))
    check("uuid returned",         bool(data.get("uuid")))
    check("download_url returned", bool(data.get("download_url")))
    check("embed_info present",    bool(data.get("embed_info")))

    img_uuid     = data.get("uuid")
    download_url = data.get("download_url")

    if data.get("embed_info"):
        ei = data["embed_info"]
        check("PSNR >= 35 dB", (ei.get("psnr_db") or 0) >= 35,
              f"PSNR = {ei.get('psnr_db')} dB")

    print(f"  INFO  UUID: {img_uuid}")
    print(f"  INFO  Creator: {data.get('creator')}")

    # ── Phase 3: Download Certified Image ────────────────────────────────────
    section("PHASE 3 — Download Certified Image")

    if not download_url:
        check("download_url present (required for phase 3)", False)
    else:
        r = s.get(f"{BASE}{download_url}", timeout=10)
        check("GET /api/download/<uuid>: HTTP 200", r.status_code == 200,
              f"HTTP {r.status_code}")
        check("Content-Type is image/png",
              "image/png" in r.headers.get("Content-Type", ""),
              r.headers.get("Content-Type"))
        check("Response body is non-empty", len(r.content) > 1000,
              f"{len(r.content)} bytes")

        cert_path = tmp / "certified.png"
        cert_path.write_bytes(r.content)
        check("Certified image saved locally", cert_path.exists())

        # Load with OpenCV to verify it's a real image
        img_check = cv2.imread(str(cert_path))
        check("Certified image is a valid PNG", img_check is not None)

    # ── Phase 4: Re-upload for Verification ───────────────────────────────────
    section("PHASE 4 — Re-upload & Verify (AUTHENTIC expected)")

    cert_path = tmp / "certified.png"
    if not cert_path.exists():
        check("Certified image available for re-upload", False)
    else:
        with open(cert_path, "rb") as f:
            r = s.post(f"{BASE}/api/verify",
                       files={"image": ("certified.png", f, "image/png")},
                       timeout=30)

        check("POST /api/verify: HTTP 200", r.status_code == 200, f"HTTP {r.status_code}")

        try:
            vdata = r.json()
        except Exception as e:
            check("Verify response is valid JSON", False, str(e))
            vdata = {}

        status = vdata.get("status")
        check("status == AUTHENTIC", status == "AUTHENTIC",
              f"got: {status}")
        check("watermark_valid == true", vdata.get("watermark_valid") is True)
        check("signature_valid == true", vdata.get("signature_valid") is True)
        check("hash_match == true",      vdata.get("hash_match") is True)
        check("confidence > 0.7",        (vdata.get("confidence") or 0) > 0.7,
              f"confidence = {vdata.get('confidence')}")
        check("uuid matches original",   vdata.get("uuid") == img_uuid,
              f"expected: {img_uuid}\n        got:      {vdata.get('uuid')}")

        ext = vdata.get("extraction", {})
        ber_val = ext.get("bit_error_pct")
        check("BER == 0%",   ber_val is not None and ber_val == 0.0,
              f"BER = {ext.get('bit_error_pct')}%")
        check("CRC valid",   ext.get("crc_ok") is True)
        check("MAGIC valid", ext.get("magic_ok") is True)

        print(f"  INFO  status_meta.label: {vdata.get('status_meta', {}).get('label')}")
        print(f"  INFO  reason: {vdata.get('reason', '')[:80]}")
        print(f"  INFO  confidence_pct: {vdata.get('confidence_pct')}%")
        print(f"  INFO  manifest_url: {vdata.get('manifest_url')}")

    # ── Phase 5: JPEG derivative → PARTIALLY_MODIFIED ─────────────────────────
    section("PHASE 5 — JPEG Derivative: PARTIALLY_MODIFIED expected")

    cert_path = tmp / "certified.png"
    jpeg_path = tmp / "jpeg_q80.jpg"
    if cert_path.exists():
        img_bgr = cv2.imread(str(cert_path))
        cv2.imwrite(str(jpeg_path), img_bgr, [cv2.IMWRITE_JPEG_QUALITY, 80])

        with open(jpeg_path, "rb") as f:
            r = s.post(f"{BASE}/api/verify",
                       files={"image": ("jpeg_q80.jpg", f, "image/jpeg")},
                       timeout=30)

        jvdata = r.json()
        jstatus = jvdata.get("status")
        # JPEG should produce PARTIALLY_MODIFIED (hash mismatch) OR AUTHENTIC at q=80
        check("JPEG variant: status is AUTHENTIC or PARTIALLY_MODIFIED",
              jstatus in ("AUTHENTIC", "PARTIALLY_MODIFIED"),
              f"got: {jstatus}")
        check("JPEG variant: watermark still valid", jvdata.get("watermark_valid") is True)
        print(f"  INFO  JPEG q=80 status: {jstatus} | BER: {jvdata.get('extraction', {}).get('bit_error_pct')}%")

    # ── Phase 6: Generate & Certify ───────────────────────────────────────────
    section("PHASE 6 — Generate & Certify")

    r = s.post(f"{BASE}/api/generate",
               json={"prompt": "A futuristic neon cityscape at night with rain"},
               headers={"Content-Type": "application/json"},
               timeout=60)

    check("POST /api/generate: HTTP 200", r.status_code == 200, f"HTTP {r.status_code}")
    gdata = r.json()
    check("success == true",       gdata.get("success") is True, str(gdata.get("error")))
    check("uuid returned",         bool(gdata.get("uuid")))
    check("download_url returned", bool(gdata.get("download_url")))
    print(f"  INFO  backend: {gdata.get('generation_backend')}")
    print(f"  INFO  uuid: {gdata.get('uuid')}")

    gen_uuid = gdata.get("uuid")
    gen_dl   = gdata.get("download_url")

    if gdata.get("success") and gen_dl:
        r = s.get(f"{BASE}{gen_dl}", timeout=10)
        check("Download generated certified image: HTTP 200",
              r.status_code == 200, f"HTTP {r.status_code}")

        gen_cert = tmp / "gen_certified.png"
        gen_cert.write_bytes(r.content)

        with open(gen_cert, "rb") as f:
            r = s.post(f"{BASE}/api/verify",
                       files={"image": ("gen_certified.png", f, "image/png")},
                       timeout=30)
        gvdata = r.json()
        check("Generated image verifies as AUTHENTIC",
              gvdata.get("status") == "AUTHENTIC",
              f"got: {gvdata.get('status')}")
        check("uuid extracted matches",
              gvdata.get("uuid") == gen_uuid,
              f"expected: {gen_uuid}\n        got: {gvdata.get('uuid')}")

    # ── Phase 7: Tamper Detection ─────────────────────────────────────────────
    section("PHASE 7 — Tamper Detection (never-watermarked image)")

    plain_path = tmp / "plain_photo.png"
    plain_img = np.random.randint(50, 200, (400, 400, 3), dtype=np.uint8)
    cv2.imwrite(str(plain_path), plain_img)

    with open(plain_path, "rb") as f:
        r = s.post(f"{BASE}/api/verify",
                   files={"image": ("plain_photo.png", f, "image/png")},
                   timeout=30)
    tvdata = r.json()
    check("Never-watermarked image: status == NO_WATERMARK",
          tvdata.get("status") == "NO_WATERMARK",
          f"got: {tvdata.get('status')}")
    check("watermark_valid == false", tvdata.get("watermark_valid") is False)

    # ── Phase 8: Manifest API ─────────────────────────────────────────────────
    section("PHASE 8 — Manifest API")

    if img_uuid:
        r = s.get(f"{BASE}/api/manifest/{img_uuid}", timeout=5)
        check("GET /api/manifest/<uuid>: HTTP 200", r.status_code == 200, f"HTTP {r.status_code}")
        mdata = r.json()
        check("manifest field present", "manifest" in mdata)
        if "manifest" in mdata:
            m = mdata["manifest"]
            check("manifest uuid matches", m.get("uuid") == img_uuid)
            check("manifest has signature", bool(m.get("signature")))
            check("manifest has public_key", "BEGIN PUBLIC KEY" in m.get("public_key", ""))
            check("manifest has image_hash", m.get("image_hash", "").startswith("sha256:"))

    r = s.get(f"{BASE}/api/manifests", timeout=5)
    check("GET /api/manifests: HTTP 200", r.status_code == 200, f"HTTP {r.status_code}")

    # ── Summary ───────────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print("  HTTP INTEGRATION TEST SUMMARY")
    print(f"{'='*60}")
    print(f"  Failures: {failures}")
    if failures == 0:
        print("  Result:  ALL CHECKS PASSED")
    else:
        print(f"  Result:  {failures} CHECK(S) FAILED")
    print(f"{'='*60}\n")

    # Cleanup
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

    return failures == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
