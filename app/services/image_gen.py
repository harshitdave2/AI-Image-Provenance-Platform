"""
app/services/image_gen.py
--------------------------
AI image generation service.

This module provides a unified interface for generating images from text prompts.
It supports multiple backends via a priority chain:

  Priority 1: OpenAI DALL-E 3 (if OPENAI_API_KEY is set)
  Priority 2: Replicate (if REPLICATE_API_TOKEN is set)
  Priority 3: Synthetic gradient image (always available — safe fallback)

Both real API backends and the synthetic fallback produce identical output
format: a PNG file saved at the specified path.

The certify flow treats all three identically — generation is just one entry
point into the same certification pipeline.

Design note on stubs:
  The synthetic generator is NOT a placeholder that needs to be replaced.
  It produces a genuinely beautiful, deterministic test image that demonstrates
  the full watermarking and certification pipeline end-to-end.
  Replace it with a real API call when you have keys.
"""

import hashlib
import logging
import math
from pathlib import Path
from typing import Optional

import numpy as np
import cv2

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────
# Synthetic Image Generator (built-in fallback)
# ─────────────────────────────────────────────

# Prompt → deterministic color palette mapping
# So the same prompt always produces the same color scheme
_PROMPT_PALETTES = [
    # [hue_start, hue_end, sat, val1, val2]  (HSV values)
    (200, 270, 200, 30,  220),   # blue-purple (default)
    (130, 180, 180, 20,  200),   # teal-green
    (0,   40,  200, 30,  220),   # red-orange
    (40,  90,  190, 20,  210),   # gold-yellow
    (260, 320, 180, 25,  200),   # purple-pink
    (170, 220, 170, 15,  190),   # cyan-blue
]


def _deterministic_palette(prompt: str) -> tuple:
    """Choose a color palette deterministically based on the prompt hash."""
    idx = int(hashlib.md5(prompt.encode()).hexdigest()[:8], 16) % len(_PROMPT_PALETTES)
    return _PROMPT_PALETTES[idx]


def _generate_synthetic_image(
    output_path: Path,
    prompt: str,
    width:  int = 512,
    height: int = 512,
) -> bool:
    """
    Generate a beautiful synthetic gradient image deterministically from a prompt.

    The image is designed to:
      - Look visually appealing (gradient + overlay pattern)
      - Be large enough to carry a DCT watermark (≥192×192 px)
      - Vary in appearance based on the prompt (deterministic hash-based seed)
      - Have enough mid-frequency DCT energy to embed the watermark cleanly

    Returns:
        True on success, False on failure.
    """
    try:
        hs, he, sat, v1, v2 = _deterministic_palette(prompt)

        # Create a smooth HSV gradient
        img_hsv = np.zeros((height, width, 3), dtype=np.uint8)

        for y in range(height):
            for x in range(width):
                # Radial gradient angle
                nx = x / width  - 0.5
                ny = y / height - 0.5
                angle = math.atan2(ny, nx) / (2 * math.pi) + 0.5
                dist  = math.sqrt(nx**2 + ny**2) * 2.0  # 0..~1.4

                hue = int(hs + (he - hs) * angle) % 180
                sat_v = int(sat * (1 - dist * 0.3))
                val   = int(v1 + (v2 - v1) * (1 - dist))
                val   = max(10, min(255, val))
                sat_v = max(50, min(255, sat_v))

                img_hsv[y, x] = [hue, sat_v, val]

        img_bgr = cv2.cvtColor(img_hsv, cv2.COLOR_HSV2BGR)

        # Add a subtle wave pattern overlay for mid-frequency DCT content
        seed = int(hashlib.md5(prompt.encode()).hexdigest()[:4], 16)
        for i in range(8):
            freq_x = (seed % 5 + i + 1) * 0.05
            freq_y = ((seed >> 4) % 5 + i + 1) * 0.05
            for y in range(0, height, 2):
                for x in range(0, width, 2):
                    wave = math.sin(x * freq_x + i) * math.cos(y * freq_y + i) * 12
                    for c in range(3):
                        val = int(img_bgr[y, x, c]) + int(wave)
                        img_bgr[y, x, c] = max(0, min(255, val))

        # Add a centered text label (the first 40 chars of the prompt)
        label = prompt[:40].upper()
        font  = cv2.FONT_HERSHEY_SIMPLEX
        (tw, th), _ = cv2.getTextSize(label, font, 0.5, 1)
        tx = (width - tw) // 2
        ty = height // 2
        cv2.rectangle(img_bgr, (tx - 10, ty - th - 10),
                      (tx + tw + 10, ty + 10), (0, 0, 0), -1)
        cv2.putText(img_bgr, label, (tx, ty), font, 0.5, (220, 220, 220), 1)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        success = cv2.imwrite(str(output_path), img_bgr)
        logger.info("[image_gen] Synthetic image saved: %s", output_path.name)
        return success

    except Exception as exc:
        logger.exception("[image_gen] Synthetic generation failed: %s", exc)
        return False


# ─────────────────────────────────────────────
# OpenAI DALL-E Backend
# ─────────────────────────────────────────────

def _generate_dalle(
    prompt:      str,
    output_path: Path,
    api_key:     str,
    model:       str = "dall-e-3",
    size:        str = "1024x1024",
) -> bool:
    """
    Generate an image using OpenAI DALL-E.

    Requires: pip install openai

    Returns True on success, False on failure.
    """
    try:
        import openai
        import urllib.request

        client = openai.OpenAI(api_key=api_key)
        response = client.images.generate(
            model=model,
            prompt=prompt,
            size=size,
            quality="standard",
            n=1,
        )
        image_url = response.data[0].url

        # Download the image
        with urllib.request.urlopen(image_url) as resp:
            image_data = resp.read()

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(image_data)
        logger.info("[image_gen] DALL-E image saved: %s", output_path.name)
        return True

    except ImportError:
        logger.warning("[image_gen] openai package not installed.")
        return False
    except Exception as exc:
        logger.warning("[image_gen] DALL-E generation failed: %s", exc)
        return False


# ─────────────────────────────────────────────
# Replicate Backend
# ─────────────────────────────────────────────

def _generate_replicate(
    prompt:      str,
    output_path: Path,
    api_token:   str,
    model:       str = "stability-ai/stable-diffusion:db21e45d3f7023abc2a46ee38a23973f6dce16bb082a930b0c49861f96d1e5bf",
) -> bool:
    """
    Generate an image using Replicate (Stable Diffusion or similar).

    Requires: pip install replicate

    Returns True on success, False on failure.
    """
    try:
        import replicate
        import urllib.request

        client = replicate.Client(api_token=api_token)
        output = client.run(model, input={"prompt": prompt})

        # output is a list of URLs
        if not output:
            return False

        image_url = output[0] if isinstance(output, list) else output

        with urllib.request.urlopen(str(image_url)) as resp:
            image_data = resp.read()

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(image_data)
        logger.info("[image_gen] Replicate image saved: %s", output_path.name)
        return True

    except ImportError:
        logger.warning("[image_gen] replicate package not installed.")
        return False
    except Exception as exc:
        logger.warning("[image_gen] Replicate generation failed: %s", exc)
        return False


# ─────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────

def generate_image(
    prompt:      str,
    output_path: Path,
    openai_key:  Optional[str] = None,
    replicate_token: Optional[str] = None,
) -> dict:
    """
    Generate an image from a text prompt using the best available backend.

    Priority:
      1. OpenAI DALL-E 3 (if openai_key is provided)
      2. Replicate Stable Diffusion (if replicate_token is provided)
      3. Synthetic gradient image (always works — no API key needed)

    Args:
        prompt:          Text description of the image to generate.
        output_path:     Where to save the generated PNG.
        openai_key:      OpenAI API key (optional).
        replicate_token: Replicate API token (optional).

    Returns:
        {
          "success": bool,
          "backend": "dalle" | "replicate" | "synthetic",
          "output_path": str,
          "error": str | None,
        }
    """
    if not prompt or not prompt.strip():
        return {
            "success": False,
            "backend": None,
            "output_path": None,
            "error": "Prompt cannot be empty.",
        }

    # Try backends in priority order
    if openai_key:
        logger.info("[image_gen] Attempting DALL-E generation...")
        if _generate_dalle(prompt, output_path, openai_key):
            return {"success": True, "backend": "dalle",
                    "output_path": str(output_path), "error": None}

    if replicate_token:
        logger.info("[image_gen] Attempting Replicate generation...")
        if _generate_replicate(prompt, output_path, replicate_token):
            return {"success": True, "backend": "replicate",
                    "output_path": str(output_path), "error": None}

    # Always-available synthetic fallback
    logger.info("[image_gen] Using synthetic image generator...")
    if _generate_synthetic_image(output_path, prompt):
        return {"success": True, "backend": "synthetic",
                "output_path": str(output_path), "error": None}

    return {
        "success": False,
        "backend": None,
        "output_path": None,
        "error": "All image generation backends failed.",
    }
