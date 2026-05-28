# ProvenanceAI — AI Image Provenance Platform

> **Cryptographic authenticity and tamper detection for AI-generated images.**
> RSA-2048 signing · DCT watermarking · Full provenance trail · Web dashboard

---

## Overview

ProvenanceAI is a research-grade provenance platform that:

1. **Accepts** AI-generated or uploaded images
2. **Embeds** a robust DCT watermark (invisible, frequency-domain, survives JPEG)
3. **Creates & signs** a cryptographic manifest (RSA-2048 PSS)
4. **Stores** the provenance record in a tamper-evident database
5. **Verifies** authenticity, tampering, and provenance at any time
6. **Exposes** a clean web dashboard with login, history, and QR verification

---

## Architecture

```
ProvenanceAI/
├── provenance_system/          ← Core cryptographic engine
│   ├── crypto_engine.py        RSA-2048 key gen, PSS signing, SHA-256 hashing
│   ├── watermark_engine.py     DCT mid-frequency embedding + extraction
│   ├── verification_engine.py  Full pipeline: extract → lookup → verify → classify
│   ├── manifest.py             Manifest creation, signing, retrieval
│   └── database.py             JSON manifest store + SQLite user store
│
├── app/                        ← Flask web application
│   ├── auth/routes.py          Google OAuth + email/password login
│   ├── api/certify.py          POST /api/upload, /api/generate, /api/download
│   ├── api/verify.py           POST /api/verify
│   ├── api/manifests.py        GET /api/manifests, /api/manifest/<uuid>
│   ├── services/               Business logic (certification, verification, gen)
│   ├── models/user.py          User model with PBKDF2 password hashing
│   ├── templates/              Jinja2 HTML templates (dark premium UI)
│   └── static/                 CSS design system + JS client
│
├── main.py                     Entry point
├── requirements.txt
└── .env.example
```

### Critical Data Flow

```
Upload/Generate → embed_and_register() → certified watermarked PNG
                         │
                         ├─ Step 1: Generate UUID
                         ├─ Step 2: Embed DCT watermark with UUID
                         ├─ Step 3: Hash the WATERMARKED image (not original!)
                         ├─ Step 4: Build manifest (uuid + hash + creator + …)
                         ├─ Step 5: Sign manifest with RSA-2048 private key
                         └─ Step 6: Store manifest as signed JSON file

Verify → verify_image() → structured result
             │
             ├─ Step 1: Extract watermark → UUID
             ├─ Step 2: Load manifest from database by UUID
             ├─ Step 3: Verify RSA-PSS signature on manifest
             ├─ Step 4: Hash current image, compare with stored hash
             └─ Step 5: Classify: AUTHENTIC / PARTIALLY_MODIFIED / TAMPERED / NO_WATERMARK
```

---

## Watermarking Engine

| Property | Value |
|----------|-------|
| Algorithm | DCT (Discrete Cosine Transform) frequency-domain |
| Embedding position | Coefficient [3,4] in each 8×8 block (mid-frequency band) |
| Payload | MAGIC(2B) + VERSION(1B) + UUID(16B) + CRC32(4B) = 23 bytes = 184 bits |
| Redundancy | 3× repetition + majority vote error correction = 552 encoded bits |
| Min image size | 192×192 px (552 8×8 blocks needed) |
| Embedding strength | δ=25 (invisible; PSNR ≥38 dB typical) |
| JPEG robustness | Survives quality ≥70; degrades at q60-70 |

---

## Status Definitions

| Status | Meaning |
|--------|---------|
| **AUTHENTIC** | Watermark ✓ · Signature ✓ · Hash match ✓ — bit-for-bit identical to certified artifact |
| **PARTIALLY_MODIFIED** | Watermark ✓ · Signature ✓ · Hash mismatch — identity confirmed, image edited (JPEG, crop, etc.) |
| **TAMPERED** | Watermark found but signature invalid or UUID not in database |
| **NO_WATERMARK** | No valid watermark detected |
| **ERROR** | Technical failure (missing keys, corrupt file, etc.) |

---

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure environment (optional)

```bash
cp .env.example .env
# Edit .env with your settings (Google OAuth, API keys)
```

### 3. Run

```bash
python main.py
```

Open **http://localhost:5000** — on first run, RSA keys are generated automatically.

### 4. First steps

1. **Register** an account (or use Google login if configured)
2. **Upload** any image → get a certified watermarked PNG
3. **Download** the certified image
4. Go to **Verify** → re-upload the certified image → see `AUTHENTIC`
5. Upload a different/modified image → see `NO_WATERMARK` or `PARTIALLY_MODIFIED`

---

## API Reference

### POST `/api/upload`
Upload and certify an image.

```bash
curl -X POST http://localhost:5000/api/upload \
  -F "image=@photo.jpg" \
  -F "prompt=optional generation prompt" \
  -b "session=<your_session_cookie>"
```

Response:
```json
{
  "success": true,
  "uuid": "550e8400-e29b-...",
  "creator": "Jane Doe",
  "timestamp": "2026-05-28T10:30:00+00:00",
  "embed_info": { "psnr_db": 42.1, "capacity_pct": 13.5, ... },
  "download_url": "/api/download/550e8400-e29b-..."
}
```

### POST `/api/generate`
Generate an AI image and certify it.

```bash
curl -X POST http://localhost:5000/api/generate \
  -H "Content-Type: application/json" \
  -d '{"prompt": "A futuristic city at night"}' \
  -b "session=<your_session_cookie>"
```

### POST `/api/verify`
Verify any image (public endpoint — no login required).

```bash
curl -X POST http://localhost:5000/api/verify \
  -F "image=@suspect_image.jpg"
```

Response:
```json
{
  "status": "AUTHENTIC",
  "confidence": 0.94,
  "watermark_valid": true,
  "signature_valid": true,
  "hash_match": true,
  "uuid": "550e8400-...",
  "creator": "Jane Doe",
  "timestamp": "2026-05-28T10:30:00+00:00"
}
```

### GET `/api/manifest/<uuid>`
Get the full signed manifest for a UUID.

### GET `/api/manifests`
List your certified images.

---

## Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `SECRET_KEY` | **Yes (prod)** | Flask session secret |
| `FLASK_ENV` | No | `development` (default) or `production` |
| `GOOGLE_OAUTH_CLIENT_ID` | No | Enable Google login |
| `GOOGLE_OAUTH_CLIENT_SECRET` | No | Enable Google login |
| `OPENAI_API_KEY` | No | Enable DALL-E 3 image generation |
| `REPLICATE_API_TOKEN` | No | Enable Replicate image generation |

---

## Running Tests

```bash
# Core engine tests (no Flask needed)
cd provenance_system
python test_foundation.py
python test_watermarking.py
```

---

## Security Notes

- **Private key** (`provenance_system/keys/private.pem`) must be kept secret
- Manifests are signed — any tampering with a manifest field invalidates the signature
- Passwords use PBKDF2-HMAC-SHA256 with 260,000 iterations and a random salt
- Generation prompts are SHA-256 hashed before storage (privacy by default)
- The `/api/verify` endpoint is intentionally public — anyone should be able to verify

---

## License

MIT — See LICENSE file for details.
