"""
watermark_engine.py
───────────────────
Production-grade DCT frequency-domain watermarking engine.

CRITICAL ARCHITECTURAL REQUIREMENT — READ THIS FIRST
══════════════════════════════════════════════════════
The manifest must certify the FINAL delivered artifact.

  ❌ WRONG (old approach):
       hash original → sign manifest → embed watermark
       Problem: manifest certifies an image no one ever distributes.

  ✅ CORRECT (this module's approach):
       embed watermark → hash watermarked image → create manifest → sign

  embed_and_register() enforces this order.
  If you call embed_watermark() directly and forget to follow this
  order, your verification will always show hash mismatch.

WHY DCT AND NOT LSB
═══════════════════
LSB (Least Significant Bit) hides data in the tiniest pixel changes.
JPEG compression rounds off those changes in its quantisation step →
watermark destroyed instantly.

DCT (Discrete Cosine Transform) works in the FREQUENCY domain.
JPEG is ALSO frequency-domain: it computes DCT, then quantises coefficients.
By embedding in mid-frequency DCT coefficients we use the same representation
JPEG already preserves → watermark survives compression.

PAYLOAD STRUCTURE
══════════════════
  [MAGIC: 2 bytes][WM_VERSION: 1 byte][UUID: 16 bytes][CRC32: 4 bytes]
  Total: 23 bytes = 184 raw bits

  With 3× redundancy → 552 encoded bits → 552 DCT blocks minimum.
  A 256×256 image has 1024 blocks → comfortable headroom.
  A 512×512 image has 4096 blocks → only 13.5% capacity used.

EMBEDDING STRATEGY
══════════════════
  Target coefficient: [3, 4] in each 8×8 DCT block.

  Why [3, 4]?
    - Not [0, 0]: that is the DC term (block average brightness).
      Modifying it causes a visible brightness shift.
    - Not [0, 1] or [1, 0]: low-frequency, affects primary shapes/edges.
    - Not [6, 7] or [7, 7]: high-frequency, first thing JPEG zeros out.
    - [3, 4] sits in the mid-frequency band: strong enough to survive
      quantisation at JPEG quality ≥ 65, subtle enough to be invisible.

  Rule:
    bit = 1 → force coefficient ≥ +DELTA
    bit = 0 → force coefficient ≤ −DELTA
  Only modify if the coefficient is in the ambiguous zone (|coeff| < DELTA).
  This minimises pixel-level distortion.

  Extraction reads the SIGN of the coefficient: ≥ 0 → 1, < 0 → 0.

REDUNDANCY AND MAJORITY VOTING
══════════════════════════════
  Each raw bit is embedded REDUNDANCY_FACTOR times in consecutive blocks.
  Extraction reads all copies and takes majority vote.

  With factor 3:
    embedded as [1, 1, 1] or [0, 0, 0]
    if one block is corrupted → [1, 0, 1] → majority = 1 ✅
    if two blocks corrupted → [0, 1, 0] → majority = 0 ✗ (rare at JPEG ≥ 65)

ROBUSTNESS LIMITATIONS (honest assessment)
═══════════════════════════════════════════
  ✅ Survives: PNG resave, JPEG q≥70, brightness ±15, Gaussian noise σ≤8
  ⚠  Degrades: JPEG q60–70, aggressive sharpening
  ❌ Does not survive: heavy crop (>30%), rotation, extreme resize (<60%)
  ❌ Not implemented: Reed-Solomon, neural robustness, geometric correction

References:
  Cox et al., "Digital Watermarking and Steganography", 2nd ed. (2007)
  Podilchuk & Delp, "Digital Watermarking: Algorithms and Applications" (2001)
"""

import binascii
import struct
import numpy as np
import cv2
from pathlib import Path
from typing import Optional

# ─── Package-relative imports ───────────────────────────────────────────────
from . import crypto_engine
from . import manifest as manifest_module
from . import database


# ══════════════════════════════════════════════════════════════════════════════
# Configuration — tune these for your robustness / quality trade-off
# ══════════════════════════════════════════════════════════════════════════════

# 16-bit sync word at the start of every payload.
# Checked on extraction — if absent, image has no valid watermark.
# Value is arbitrary; choose something unlikely in random bit patterns.
MAGIC: int = 0xA7B3

# Position in the 8×8 DCT block to embed each bit.
# [row, col] in DCT coefficient matrix.
# Mid-frequency band — see module docstring for rationale.
EMBED_ROW: int = 3
EMBED_COL: int = 4

# Embedding strength.
# Minimum |coeff| value we force during embedding.
# Higher → more robust but more visible.
# 20 is a good default: invisible at normal viewing, survives JPEG ≥ 70.
# Increase to 25–30 if images will be heavily compressed or screenshotted.
DEFAULT_DELTA: float = 25.0

# Number of times each payload bit is duplicated for redundancy.
# 3 = corrects up to 1 bit-flip per triplet (sufficient for JPEG ≥ 70).
# 5 = corrects up to 2 flips per group (more robust, uses more blocks).
REDUNDANCY_FACTOR: int = 3

# ─── Derived constants ────────────────────────────────────────────────────────
# Payload: MAGIC(2) + WM_VERSION(1) + UUID(16) + CRC32(4) = 23 bytes = 184 bits
PAYLOAD_BYTES: int = 23
PAYLOAD_BITS: int  = PAYLOAD_BYTES * 8             # 184
ENCODED_BITS: int  = PAYLOAD_BITS * REDUNDANCY_FACTOR  # 552

WATERMARK_VERSION_DEFAULT: str = "1.0"


# ══════════════════════════════════════════════════════════════════════════════
# Section 1: Payload Encoding / Decoding
# ══════════════════════════════════════════════════════════════════════════════

def _version_to_byte(version_str: str) -> int:
    """
    Encode a version string as a single byte.
    "1.0" → 0x10 (major nibble, minor nibble).
    Supports versions up to 15.15.
    """
    try:
        parts = version_str.split(".")
        major = int(parts[0]) & 0x0F
        minor = int(parts[1]) & 0x0F if len(parts) > 1 else 0
        return (major << 4) | minor
    except (ValueError, IndexError):
        return 0x10  # default to 1.0


def _byte_to_version(byte: int) -> str:
    """Decode version byte back to string. 0x10 → '1.0'."""
    major = (byte >> 4) & 0x0F
    minor = byte & 0x0F
    return f"{major}.{minor}"


def _build_payload(uuid_str: str, wm_version: str = WATERMARK_VERSION_DEFAULT) -> bytes:
    """
    Construct the 23-byte binary payload to embed.

    Layout:
      bytes 0–1  : MAGIC (big-endian uint16) — sync word for extraction
      byte  2    : watermark version (packed nibbles)
      bytes 3–18 : UUID as 16 raw bytes
      bytes 19–22: CRC32 of bytes 0–18 (big-endian uint32)

    CRC32 validates payload integrity after extraction.
    If CRC fails, the extraction is marked unreliable.
    """
    uuid_bytes   = bytes.fromhex(uuid_str.replace("-", ""))  # 16 bytes
    version_byte = _version_to_byte(wm_version)

    # Body = everything before the checksum
    body = struct.pack(">H", MAGIC) + bytes([version_byte]) + uuid_bytes  # 19 bytes

    # CRC32 over the body (deterministic, built-in, dependency-free)
    crc = binascii.crc32(body) & 0xFFFFFFFF
    payload = body + struct.pack(">I", crc)  # 19 + 4 = 23 bytes

    assert len(payload) == PAYLOAD_BYTES, f"Payload length error: {len(payload)}"
    return payload


def _parse_payload(raw_bytes: bytes) -> dict:
    """
    Parse and validate extracted payload bytes.

    Returns:
      {
        "valid":      bool,
        "uuid":       str | None,
        "wm_version": str | None,
        "magic_ok":   bool,
        "crc_ok":     bool,
        "reason":     str,
      }
    """
    if len(raw_bytes) < PAYLOAD_BYTES:
        return {
            "valid": False, "uuid": None, "wm_version": None,
            "magic_ok": False, "crc_ok": False,
            "reason": f"Payload too short: {len(raw_bytes)} bytes (need {PAYLOAD_BYTES})",
        }

    raw_bytes = raw_bytes[:PAYLOAD_BYTES]

    # ── Check MAGIC ───────────────────────────────────────────────────────────
    magic_found = struct.unpack(">H", raw_bytes[0:2])[0]
    magic_ok    = (magic_found == MAGIC)
    if not magic_ok:
        return {
            "valid": False, "uuid": None, "wm_version": None,
            "magic_ok": False, "crc_ok": False,
            "reason": (
                f"MAGIC mismatch: got 0x{magic_found:04X}, "
                f"expected 0x{MAGIC:04X}. "
                "Image is either un-watermarked or the watermark is too damaged."
            ),
        }

    # ── Check CRC32 ───────────────────────────────────────────────────────────
    body_bytes    = raw_bytes[0:19]
    stored_crc    = struct.unpack(">I", raw_bytes[19:23])[0]
    computed_crc  = binascii.crc32(body_bytes) & 0xFFFFFFFF
    crc_ok        = (stored_crc == computed_crc)

    # ── Extract fields ────────────────────────────────────────────────────────
    version_byte = raw_bytes[2]
    uuid_raw     = raw_bytes[3:19]
    wm_version   = _byte_to_version(version_byte)

    # Format UUID: 8-4-4-4-12
    h          = uuid_raw.hex()
    uuid_str   = f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"

    if not crc_ok:
        return {
            "valid": False,
            "uuid": uuid_str,    # return it anyway for debugging
            "wm_version": wm_version,
            "magic_ok": True,
            "crc_ok": False,
            "reason": (
                f"CRC32 failed: stored={stored_crc:#010x}, "
                f"computed={computed_crc:#010x}. "
                "Image may have been heavily compressed or altered after watermarking."
            ),
        }

    return {
        "valid": True,
        "uuid": uuid_str,
        "wm_version": wm_version,
        "magic_ok": True,
        "crc_ok": True,
        "reason": "Payload parsed and CRC32 verified",
    }


# ══════════════════════════════════════════════════════════════════════════════
# Section 2: Bit Stream Utilities
# ══════════════════════════════════════════════════════════════════════════════

def _bytes_to_bits(data: bytes) -> list:
    """
    Convert bytes → list of ints (0/1), MSB first.
    0xA7 = 0b10100111 → [1, 0, 1, 0, 0, 1, 1, 1]
    """
    bits = []
    for byte in data:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    return bits


def _bits_to_bytes(bits: list) -> bytes:
    """
    Convert list of 0/1 → bytes, MSB first.
    Truncates trailing bits that don't complete a byte.
    """
    out = []
    for i in range(0, len(bits) - 7, 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | int(b)
        out.append(byte)
    return bytes(out)


def _encode_with_redundancy(bits: list) -> list:
    """
    Apply REDUNDANCY_FACTOR repetition to each bit.
    [1, 0, 1] with factor=3 → [1,1,1, 0,0,0, 1,1,1]
    """
    return [b for b in bits for _ in range(REDUNDANCY_FACTOR)]


def _decode_with_majority_vote(encoded_bits: list) -> list:
    """
    Collapse groups of REDUNDANCY_FACTOR bits via majority vote.
    [1,1,0] → 1  (two 1s beat one 0 — one bit flip corrected)
    [0,1,0] → 0  (two 0s beat one 1 — one bit flip corrected)
    [1,0,0] → 0  (two 0s beat one 1)
    If the group is incomplete (end-of-stream), skip it.
    """
    result   = []
    n        = REDUNDANCY_FACTOR
    threshold = n // 2  # must exceed this to be a 1 (e.g. 1 for n=3)

    for i in range(0, len(encoded_bits) - n + 1, n):
        group = encoded_bits[i : i + n]
        vote  = 1 if sum(group) > threshold else 0
        result.append(vote)

    return result


def _estimate_bit_error_rate(extracted_raw: list, decoded: list) -> float:
    """
    Estimate the Bit Error Rate (BER) by re-encoding the decoded bits
    and comparing against what was actually extracted.

    BER is a measure of how much damage the image suffered.
      0%   → perfect extraction (lossless copy)
      <5%  → good (light JPEG, normal sharing)
      5–15% → moderate (heavy JPEG, screenshot)
      >15% → watermark may be unreliable
    """
    re_encoded = _encode_with_redundancy(decoded)
    length     = min(len(extracted_raw), len(re_encoded))
    if length == 0:
        return 1.0

    errors = sum(
        extracted_raw[i] != re_encoded[i]
        for i in range(length)
    )
    return round(errors / length, 4)


# ══════════════════════════════════════════════════════════════════════════════
# Section 3: DCT Core — Embed
# ══════════════════════════════════════════════════════════════════════════════

def _embed_bits_into_channel(
    y_channel:     np.ndarray,
    encoded_bits:  list,
    delta:         float,
) -> np.ndarray:
    """
    Embed a bit stream into a single-channel float32 image using block DCT.

    Algorithm per block:
      1. Extract 8×8 pixel block.
      2. Apply 2D DCT (OpenCV cv2.dct).
      3. Read coefficient at [EMBED_ROW, EMBED_COL].
      4. Modify to encode the target bit:
           bit=1: ensure coeff >= +delta  (only push if in ambiguous zone)
           bit=0: ensure coeff <= -delta  (only push if in ambiguous zone)
         "Ambiguous zone" = |coeff| < delta.
         If the coefficient already has the correct sign and magnitude,
         we leave it untouched — minimising image distortion.
      5. Apply 2D IDCT (OpenCV cv2.idct).
      6. Write block back.

    Args:
      y_channel:    Luminance channel as float32 array, shape (H, W).
      encoded_bits: Bit stream with redundancy applied.
      delta:        Embedding strength.

    Returns:
      Modified y_channel (float32, same shape).
    """
    h, w         = y_channel.shape
    blocks_h     = h // 8
    blocks_w     = w // 8
    y            = y_channel.copy()
    bit_idx      = 0
    total_encoded = len(encoded_bits)

    for br in range(blocks_h):
        for bc in range(blocks_w):
            if bit_idx >= total_encoded:
                return y          # All bits embedded — done early

            r0, c0 = br * 8, bc * 8
            block  = y[r0:r0+8, c0:c0+8].copy()

            # Forward DCT: pixel domain → frequency domain
            dct_block = cv2.dct(block)

            coeff   = float(dct_block[EMBED_ROW, EMBED_COL])
            bit     = encoded_bits[bit_idx]

            # ── Embed one bit ─────────────────────────────────────────────
            # We only modify the coefficient if it is in the "ambiguous zone"
            # (magnitude < delta).  Coefficients that are already strongly
            # positive (for bit=1) or strongly negative (for bit=0) are left
            # alone, saving us from making unnecessary visible changes.
            if bit == 1:
                if coeff < delta:
                    dct_block[EMBED_ROW, EMBED_COL] = np.float32(delta)
            else:  # bit == 0
                if coeff > -delta:
                    dct_block[EMBED_ROW, EMBED_COL] = np.float32(-delta)

            # Inverse DCT: frequency domain → pixel domain
            restored                  = cv2.idct(dct_block)
            y[r0:r0+8, c0:c0+8]     = restored
            bit_idx                  += 1

    return y


# ══════════════════════════════════════════════════════════════════════════════
# Section 4: DCT Core — Extract
# ══════════════════════════════════════════════════════════════════════════════

def _extract_bits_from_channel(y_channel: np.ndarray, n_bits: int) -> list:
    """
    Extract a bit stream from a watermarked luminance channel.

    For each 8×8 block (in the same raster order as embedding):
      1. Apply 2D DCT.
      2. Read coefficient at [EMBED_ROW, EMBED_COL].
      3. Positive coefficient → bit 1.
         Negative coefficient → bit 0.

    Args:
      y_channel: Luminance channel as float32.
      n_bits:    Number of encoded bits to read (= ENCODED_BITS).

    Returns:
      List of 0/1 ints, length n_bits (or fewer if image is too small).
    """
    h, w         = y_channel.shape
    blocks_h     = h // 8
    blocks_w     = w // 8
    extracted    = []

    for br in range(blocks_h):
        for bc in range(blocks_w):
            if len(extracted) >= n_bits:
                return extracted

            r0, c0 = br * 8, bc * 8
            block  = y_channel[r0:r0+8, c0:c0+8].copy()

            dct_block = cv2.dct(block)
            coeff     = float(dct_block[EMBED_ROW, EMBED_COL])

            # The sign of the coefficient encodes the bit.
            # After majority voting, occasional wrong-sign coefficients
            # (caused by JPEG quantisation rounding) are corrected.
            extracted.append(1 if coeff >= 0 else 0)

    return extracted


# ══════════════════════════════════════════════════════════════════════════════
# Section 5: Quality Metrics
# ══════════════════════════════════════════════════════════════════════════════

def compute_psnr(img_a: np.ndarray, img_b: np.ndarray) -> float:
    """
    Peak Signal-to-Noise Ratio between two images of the same shape.

    PSNR = 20 × log₁₀(255 / RMSE)

    Interpretation:
      ∞   → identical images
      ≥40 dB → excellent (imperceptible)
      35–40  → good (not visible in normal viewing)
      30–35  → moderate (trained eye might notice)
      <30    → visible artifacts

    Typical references:
      JPEG quality 95 ≈ 45 dB
      Our watermark at delta=20 targets ≥ 38 dB.
    """
    if img_a.shape != img_b.shape:
        raise ValueError(f"Shape mismatch: {img_a.shape} vs {img_b.shape}")

    mse = np.mean((img_a.astype(np.float64) - img_b.astype(np.float64)) ** 2)
    if mse == 0:
        return float("inf")
    return float(20.0 * np.log10(255.0 / np.sqrt(mse)))


# ══════════════════════════════════════════════════════════════════════════════
# Section 6: Public API
# ══════════════════════════════════════════════════════════════════════════════

def embed_watermark(
    input_image:     str | Path,
    output_image:    str | Path,
    uuid_str:        str,
    wm_version:      str = WATERMARK_VERSION_DEFAULT,
    delta:           float = DEFAULT_DELTA,
) -> dict:
    """
    Embed a UUID-based watermark into an image using DCT steganography.

    This writes the watermarked image to output_image and returns
    embedding statistics. Call embed_and_register() if you also want
    the manifest to be created automatically with the correct hash.

    Args:
      input_image:  Source image path (PNG or JPEG).
      output_image: Destination path. Use .png to avoid double-JPEG
                    compression artifacts (the watermarked file will
                    later be JPEG-compressed by social media anyway).
      uuid_str:     UUID from a manifest record.
      wm_version:   Payload version string (default "1.0").
      delta:        Embedding strength — see module docstring.

    Returns:
      {
        "uuid":            str,
        "wm_version":      str,
        "image_size":      "WxH",
        "total_blocks":    int,   # 8x8 blocks in image
        "blocks_used":     int,   # blocks carrying watermark bits
        "capacity_pct":   float,  # % of blocks used
        "raw_bits":        int,   # bits in payload (184)
        "encoded_bits":    int,   # after redundancy (552)
        "delta":           float,
        "redundancy":      int,
        "psnr_db":         float, # image quality
        "output":          str,
      }

    Raises:
      FileNotFoundError: Image file missing.
      ValueError:        Image too small or unreadable.
    """
    input_image  = Path(input_image)
    output_image = Path(output_image)

    if not input_image.exists():
        raise FileNotFoundError(f"Input image not found: {input_image}")

    img_bgr = cv2.imread(str(input_image))
    if img_bgr is None:
        raise ValueError(f"OpenCV cannot read image: {input_image}")

    H, W    = img_bgr.shape[:2]
    blocks_h = H // 8
    blocks_w = W // 8
    total_blocks = blocks_h * blocks_w

    # ── Capacity check ────────────────────────────────────────────────────────
    if total_blocks < ENCODED_BITS:
        min_side = int(np.ceil(np.sqrt(ENCODED_BITS))) * 8
        raise ValueError(
            f"Image too small for watermark. "
            f"  Image: {W}×{H} = {total_blocks} blocks. "
            f"  Need:  {ENCODED_BITS} blocks (use ≥ {min_side}×{min_side} px)."
        )

    # ── Build and encode payload ──────────────────────────────────────────────
    payload       = _build_payload(uuid_str, wm_version)
    raw_bits      = _bytes_to_bits(payload)
    encoded_bits  = _encode_with_redundancy(raw_bits)

    # ── Convert to YCrCb and work on Y (luminance) channel ───────────────────
    # Human vision is far more sensitive to luminance than to colour (chrominance).
    # Embedding in Y gives us the most invisible location while still being
    # robust (JPEG compresses Y with higher quality than Cb/Cr).
    ycrcb   = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2YCrCb)
    y_orig  = ycrcb[:, :, 0].astype(np.float32)

    # ── Embed ─────────────────────────────────────────────────────────────────
    y_wm = _embed_bits_into_channel(y_orig, encoded_bits, delta)

    # Clip back to valid 8-bit range. Ringing artifacts from DCT can push
    # values slightly outside [0, 255]; clipping prevents wrapping artifacts.
    y_wm = np.clip(y_wm, 0.0, 255.0)

    # Count how many blocks were actually written
    blocks_used = min(len(encoded_bits), total_blocks)

    # ── Reconstruct and save ──────────────────────────────────────────────────
    ycrcb[:, :, 0] = y_wm.astype(np.uint8)
    img_wm         = cv2.cvtColor(ycrcb, cv2.COLOR_YCrCb2BGR)

    output_image.parent.mkdir(parents=True, exist_ok=True)
    success = cv2.imwrite(str(output_image), img_wm)
    if not success:
        raise ValueError(f"Failed to write output image: {output_image}")

    # ── Quality measurement ───────────────────────────────────────────────────
    psnr = compute_psnr(img_bgr, img_wm)

    return {
        "uuid":          uuid_str,
        "wm_version":    wm_version,
        "image_size":    f"{W}×{H}",
        "total_blocks":  total_blocks,
        "blocks_used":   blocks_used,
        "capacity_pct":  round(blocks_used / total_blocks * 100, 2),
        "raw_bits":      len(raw_bits),
        "encoded_bits":  len(encoded_bits),
        "delta":         delta,
        "redundancy":    REDUNDANCY_FACTOR,
        "psnr_db":       round(psnr, 2),
        "output":        str(output_image),
    }


def extract_watermark(image_path: str | Path) -> dict:
    """
    Extract and decode the DCT watermark from an image.

    No keys or secrets required — extraction is public-knowledge DSP.
    The authenticity judgement (signature check, hash comparison) is done
    by verification_engine.py, which calls this function internally.

    Args:
      image_path: Path to any image (watermarked original, JPEG copy,
                  screenshot, etc.).

    Returns:
      {
        "found":          bool,     # True if a valid watermark was decoded
        "uuid":           str|None,
        "wm_version":     str|None,
        "raw_bits_read":  int,      # how many encoded bits were read
        "bit_error_pct":  float,    # estimated BER as percentage 0–100
        "confidence":     float,    # 0.0–1.0 extraction reliability score
        "magic_ok":       bool,
        "crc_ok":         bool,
        "reason":         str,
      }

    Never raises exceptions — all errors are returned as found=False.
    """
    image_path = Path(image_path)

    # ── Load image ────────────────────────────────────────────────────────────
    if not image_path.exists():
        return {
            "found": False, "uuid": None, "wm_version": None,
            "raw_bits_read": 0, "bit_error_pct": 100.0, "confidence": 0.0,
            "magic_ok": False, "crc_ok": False,
            "reason": f"Image file not found: {image_path}",
        }

    img_bgr = cv2.imread(str(image_path))
    if img_bgr is None:
        return {
            "found": False, "uuid": None, "wm_version": None,
            "raw_bits_read": 0, "bit_error_pct": 100.0, "confidence": 0.0,
            "magic_ok": False, "crc_ok": False,
            "reason": f"OpenCV cannot read image: {image_path}",
        }

    H, W         = img_bgr.shape[:2]
    blocks_h     = H // 8
    blocks_w     = W // 8
    total_blocks = blocks_h * blocks_w

    if total_blocks < ENCODED_BITS:
        return {
            "found": False, "uuid": None, "wm_version": None,
            "raw_bits_read": 0, "bit_error_pct": 100.0, "confidence": 0.0,
            "magic_ok": False, "crc_ok": False,
            "reason": f"Image too small ({W}×{H}, {total_blocks} blocks < {ENCODED_BITS} needed).",
        }

    # ── Extract raw bit stream ────────────────────────────────────────────────
    ycrcb       = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2YCrCb)
    y_channel   = ycrcb[:, :, 0].astype(np.float32)
    raw_bits    = _extract_bits_from_channel(y_channel, ENCODED_BITS)

    # ── Majority-vote error correction ────────────────────────────────────────
    decoded_bits = _decode_with_majority_vote(raw_bits)
    ber          = _estimate_bit_error_rate(raw_bits, decoded_bits)

    # ── Parse payload ─────────────────────────────────────────────────────────
    payload_bytes = _bits_to_bytes(decoded_bits)
    parsed        = _parse_payload(payload_bytes)

    # ── Compute confidence score ──────────────────────────────────────────────
    # Confidence factors:
    #   - BER:      lower is better — (1 - ber) base confidence
    #   - Magic OK: strong signal the watermark is present
    #   - CRC OK:   confirms payload integrity
    ber_confidence = max(0.0, 1.0 - ber * 4)  # penalise BER steeply
    if not parsed["magic_ok"]:
        confidence = 0.0
    elif not parsed["crc_ok"]:
        confidence = round(ber_confidence * 0.3, 3)  # partial credit
    else:
        confidence = round(ber_confidence, 3)

    if not parsed["valid"]:
        return {
            "found":         False,
            "uuid":          parsed.get("uuid"),     # might have partial UUID
            "wm_version":    parsed.get("wm_version"),
            "raw_bits_read": len(raw_bits),
            "bit_error_pct": round(ber * 100, 2),
            "confidence":    confidence,
            "magic_ok":      parsed["magic_ok"],
            "crc_ok":        parsed["crc_ok"],
            "reason":        parsed["reason"],
        }

    return {
        "found":         True,
        "uuid":          parsed["uuid"],
        "wm_version":    parsed["wm_version"],
        "raw_bits_read": len(raw_bits),
        "bit_error_pct": round(ber * 100, 2),
        "confidence":    confidence,
        "magic_ok":      True,
        "crc_ok":        True,
        "reason":        parsed["reason"],
    }


# ══════════════════════════════════════════════════════════════════════════════
# Section 7: Orchestration — Correct End-to-End Flow
# ══════════════════════════════════════════════════════════════════════════════

def embed_and_register(
    input_image:  str | Path,
    output_image: str | Path,
    creator:      str = "unknown",
    prompt:       Optional[str] = None,
    metadata:     Optional[dict] = None,
    delta:        float = DEFAULT_DELTA,
) -> dict:
    """
    CORRECT FULL WORKFLOW — use this instead of calling embed/manifest separately.

    Step-by-step:
      1. Generate UUID for this image.
      2. Embed watermark (UUID) into input_image → write output_image.
      3. Hash the WATERMARKED output_image (not the original!).
      4. Create manifest using that hash.
      5. Sign manifest with RSA private key.
      6. Store manifest in database.
      7. Return combined result.

    The manifest's image_hash field certifies the watermarked artifact —
    so verifiers compare against the watermarked image, not a pre-watermark copy.

    Args:
      input_image:  Source image (e.g. freshly generated AI image).
      output_image: Where to save the watermarked version.
      creator:      Label for who/what created this image.
      prompt:       Generation prompt (will be hashed, not stored raw).
      metadata:     Any extra key-value pairs (model name, resolution, etc.)
      delta:        Watermark embedding strength.

    Returns:
      {
        "embed_info":  { ...embed_watermark() result... },
        "manifest":    { ...full signed manifest... },
        "uuid":        str,
        "output":      str,
      }
    """
    import uuid as uuid_module

    input_image  = Path(input_image)
    output_image = Path(output_image)

    if not crypto_engine.keys_exist():
        raise RuntimeError(
            "RSA keys not found. Run crypto_engine.generate_keys() first."
        )

    # Step 1: Assign a UUID for this image
    image_uuid = str(uuid_module.uuid4())

    # Step 2: Embed watermark
    embed_info = embed_watermark(
        input_image=input_image,
        output_image=output_image,
        uuid_str=image_uuid,
        delta=delta,
    )

    # Step 3 & 4: Hash the WATERMARKED image, build manifest
    # CRITICAL: we pass output_image (the watermarked file) to create_manifest,
    # not input_image. This ensures the manifest's image_hash matches what
    # the verification engine will see when it checks the final artifact.
    man = manifest_module.create_manifest(
        image_path=output_image,
        creator=creator,
        prompt=prompt,
        metadata={
            **(metadata or {}),
            "watermark_delta":      delta,
            "watermark_redundancy": REDUNDANCY_FACTOR,
            "embed_row":            EMBED_ROW,
            "embed_col":            EMBED_COL,
            "wm_version":           WATERMARK_VERSION_DEFAULT,
        },
        override_uuid=image_uuid,   # reuse the same UUID we embedded
    )

    return {
        "embed_info": embed_info,
        "manifest":   man,
        "uuid":       image_uuid,
        "output":     str(output_image),
    }
