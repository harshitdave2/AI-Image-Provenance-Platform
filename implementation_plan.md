# AI Image Provenance Platform — Implementation Plan

## Background & Current State

The existing codebase has a solid cryptographic and watermarking foundation:

| File | Status | Notes |
|------|--------|-------|
| `crypto_engine.py` | ✅ Production-quality | RSA-2048, PSS signing, SHA-256 hashing |
| `watermark_engine.py` | ✅ Production-quality | DCT mid-freq, redundancy, majority voting |
| `verification_engine.py` | ✅ Production-quality | Full pipeline, structured result |
| `database.py` | ✅ Adequate | JSON file-based, needs user fields |
| `provenance_system/manifest.py` | ✅ Correct | Has `override_uuid` parameter |
| `manifest.py` (root-level) | ❌ **Bug** | OLD version — missing `override_uuid` |
| `test_foundation.py` | ✅ Good | Unit tests for crypto + manifest |
| `test_watermarking.py` | ✅ Good | Watermark round-trip tests |

---

## Critical Fix: Manifest Module Duplication

> [!CAUTION]
> `d:\files\Ai tracebility\manifest.py` (root) is the OLD version — it lacks `override_uuid`.
> `d:\files\Ai tracebility\provenance_system\manifest.py` is the CORRECT version.
> The root-level file must be **deleted**. All code already imports from the `provenance_system/` package context.

**Fix**: Delete the root-level `manifest.py`. The `provenance_system/manifest.py` is authoritative.

---

## Proposed Project Structure

```
d:\files\Ai tracebility\
├── provenance_system/           ← Core engine (existing, cleaned up)
│   ├── crypto_engine.py         KEEP (unchanged)
│   ├── watermark_engine.py      KEEP (unchanged)
│   ├── verification_engine.py   KEEP (unchanged)
│   ├── manifest.py              KEEP (correct version)
│   ├── database.py              MODIFY (add user/session fields)
│   ├── keys/                    (auto-generated)
│   └── manifests/               (auto-generated)
│
├── app/                         ← NEW Flask web application
│   ├── __init__.py              Flask app factory
│   ├── config.py                Configuration (dev/prod)
│   ├── auth/                    Authentication module
│   │   ├── __init__.py
│   │   └── routes.py            /auth/login, /auth/callback, /auth/logout
│   ├── api/                     Backend API routes
│   │   ├── __init__.py
│   │   ├── certify.py           /certify, /upload, /generate
│   │   ├── verify.py            /verify
│   │   └── manifests.py         /manifests, /manifest/<uuid>, /history
│   ├── services/                Business logic layer
│   │   ├── __init__.py
│   │   ├── certification.py     Wraps embed_and_register()
│   │   ├── verification.py      Wraps verify_image()
│   │   └── image_gen.py         AI image generation (stub → real)
│   ├── models/                  Data models
│   │   ├── __init__.py
│   │   └── user.py              User session model
│   ├── static/                  Frontend assets
│   │   ├── css/
│   │   │   └── main.css         Dark premium UI
│   │   └── js/
│   │       └── app.js           Client-side interactivity
│   └── templates/               Jinja2 HTML templates
│       ├── base.html            Layout shell
│       ├── login.html           Login / signup
│       ├── dashboard.html       Main dashboard
│       ├── upload.html          Upload + certify flow
│       ├── verify.html          Verification page
│       ├── history.html         Manifest history table
│       └── manifest_detail.html Provenance detail view
│
├── main.py                      ← NEW Entry point (run Flask app)
├── requirements.txt             ← NEW Dependencies
└── README.md                    ← NEW Documentation
```

---

## Phase-by-Phase Plan

### Phase 1 — Fix Foundation (do first, no exceptions)

#### [DELETE] `manifest.py` (root-level)
Remove the old manifest file that's missing `override_uuid`. Everything imports from `provenance_system/manifest.py` — the package is already self-contained.

#### [MODIFY] `provenance_system/database.py`
Add `user_id`, `user_email`, `image_name`, and `source` (upload/generate) fields to the index entries and save/load APIs. This is backward compatible — old manifests just won't have these fields.

---

### Phase 2 — Core App Files

#### [NEW] `app/__init__.py`
Flask app factory. Registers all blueprints. Sets up session management.

#### [NEW] `app/config.py`
`DevelopmentConfig` and `ProductionConfig` classes. Handles:
- `SECRET_KEY`
- `PROVENANCE_SYSTEM_PATH`
- `GOOGLE_OAUTH_CLIENT_ID` / `SECRET`
- `UPLOAD_FOLDER` / `CERTIFIED_FOLDER`
- `MAX_CONTENT_LENGTH`

#### [NEW] `app/auth/routes.py`
Google OAuth 2.0 via `authlib` library:
- `GET /auth/login` → redirect to Google
- `GET /auth/callback` → exchange code, store user session
- `GET /auth/logout` → clear session

User identity is always from the OAuth provider — never typed manually.

Fallback: simple email/password with `werkzeug` for demo when OAuth is not configured.

#### [NEW] `app/services/certification.py`
Thin service layer that:
1. Validates the uploaded file (type, size)
2. Saves it to `uploads/`
3. Calls `embed_and_register()` with authenticated `creator` from session
4. Moves result to `certified/`
5. Returns structured result (uuid, manifest, embed stats)

#### [NEW] `app/services/verification.py`
Wraps `verification_engine.verify_image()` with:
- File validation
- Result enrichment (add display labels, QR generation)
- Error normalization

#### [NEW] `app/services/image_gen.py`
Stub that either:
- Returns a test gradient image (safe fallback)
- OR calls a real API (Stable Diffusion / Replicate / OpenAI DALL-E if configured)

Both paths feed into the same `certification.py` service.

#### [NEW] `app/api/certify.py` — Blueprint `/api`
- `POST /api/upload` — multipart image upload → certify → return manifest
- `POST /api/generate` — JSON `{prompt, model}` → generate → certify → return manifest
- `GET /api/download/<uuid>` — serve certified watermarked image

#### [NEW] `app/api/verify.py`
- `POST /api/verify` — upload image → verify → return structured result

#### [NEW] `app/api/manifests.py`
- `GET /api/manifests` — list manifests (filtered by user if logged in)
- `GET /api/manifest/<uuid>` — full manifest detail
- `GET /api/history` — history with pagination

---

### Phase 3 — Frontend

Dark, premium, security-oriented design. Inter font. Cards + glass panels.

Color palette:
- Background: `#0a0e1a` (deep navy)
- Surface: `#111827` (card bg)
- Accent: `#6366f1` (indigo-500)
- Success: `#10b981` (emerald)
- Warning: `#f59e0b` (amber)
- Danger: `#ef4444` (red)
- Text primary: `#f1f5f9`
- Text muted: `#64748b`

Status chips:
- `AUTHENTIC` → emerald badge
- `PARTIALLY_MODIFIED` → amber badge
- `TAMPERED` → red badge
- `NO_WATERMARK` → slate badge
- `ERROR` → red outlined badge

#### [NEW] `app/templates/base.html`
Shell with sidebar navigation: Dashboard, Upload, Generate, Verify, History. Shows logged-in user avatar.

#### [NEW] `app/templates/dashboard.html`
- Stats cards: total certified, verified today, AUTHENTIC rate
- Recent certifications table (image name, UUID, creator, timestamp, status)
- Quick action buttons

#### [NEW] `app/templates/upload.html`
- Drag-and-drop upload zone
- File preview
- Progress indicator
- On success: show UUID, manifest summary, download button

#### [NEW] `app/templates/verify.html`
- Upload zone
- Large status display (AUTHENTIC / TAMPERED / etc.)
- Confidence score bar
- Provenance details card
- Watermark extraction diagnostics accordion

#### [NEW] `app/templates/history.html`
- Paginated table: thumbnail, UUID, creator, timestamp, status chip
- Filter by status
- CSV export button (stub)

#### [NEW] `app/templates/manifest_detail.html`
- Full manifest JSON display
- Provenance timeline
- QR code (encodes verification URL)

---

### Phase 4 — Entry Point & Requirements

#### [NEW] `main.py`
Simple Flask runner. Ensures `provenance_system/` is on `sys.path`. Initializes keys on first run.

#### [NEW] `requirements.txt`
```
flask>=3.0
authlib>=1.3        # OAuth 2.0
requests>=2.31
cryptography>=42.0
numpy>=1.26
opencv-python-headless>=4.9
Pillow>=10.0
qrcode>=7.4
python-dotenv>=1.0
werkzeug>=3.0
```

#### [NEW] `README.md`
Architecture overview, setup instructions, environment variables, flow diagrams, screenshots.

---

## Open Questions

> [!IMPORTANT]
> **OAuth Provider**: Do you want real Google OAuth (requires Google Cloud Console client ID/secret), or should I implement a lightweight email+password login for now (simpler, zero external config)?
> *Recommendation: implement both — Google OAuth as primary, email/password as fallback.*

> [!IMPORTANT]
> **Image Generation**: Should `/generate` call a real external API (DALL-E / Replicate / Stable Diffusion), or use a synthetic test image as a placeholder for now?
> *Recommendation: implement the stub with a beautiful synthetic gradient, with a clear config hook for a real API key.*

> [!NOTE]
> **Database Backend**: Current JSON-file approach is fine for Phase 1–3. Should I upgrade to SQLite (via `sqlite3` stdlib, no extra dep) to support pagination and user-filtered queries properly?
> *Recommendation: Yes — SQLite for users + session table, keep JSON files for manifests (they're cryptographically signed, don't want to mix them into a mutable DB).*

---

## Verification Plan

### Automated
- Run `python test_foundation.py` — all tests should pass
- Run `python test_watermarking.py` — watermark round-trip should pass
- `flask run` should start without import errors

### Manual UI
1. Navigate to `/` → see login page
2. Login (OAuth or email) → see dashboard
3. Upload a PNG → see certified image with UUID + manifest
4. Download certified image → verify it has watermark
5. Re-upload certified image to `/verify` → should show `AUTHENTIC`
6. Open any other image → should show `NO_WATERMARK`
7. History page shows all entries
8. Manifest detail page shows full provenance

---

## Execution Order

1. `[x]` Delete root `manifest.py`
2. `[ ]` Enhance `database.py`
3. `[ ]` Create `app/config.py`
4. `[ ]` Create `app/__init__.py`
5. `[ ]` Create `app/models/user.py`
6. `[ ]` Create `app/auth/routes.py`
7. `[ ]` Create `app/services/certification.py`
8. `[ ]` Create `app/services/verification.py`
9. `[ ]` Create `app/services/image_gen.py`
10. `[ ]` Create `app/api/` blueprints
11. `[ ]` Create all templates + CSS + JS
12. `[ ]` Create `main.py`
13. `[ ]` Create `requirements.txt`
14. `[ ]` Create `README.md`
15. `[ ]` Verify end-to-end
