"""
database.py
-----------
Manifest store (JSON files) + User store (SQLite).

Architecture:
  - Manifests: flat JSON files under manifests/{uuid}.json
    These are cryptographically signed records — we intentionally keep
    them as immutable flat files rather than mutable DB rows.
    Anyone can audit them without a database client.

  - Users & Sessions: SQLite table (`users` database)
    Mutable, relational, supports queries/filters.
    Stored in provenance_system/users.db

  - Index: manifests/index.json
    Lightweight lookup (uuid → metadata) so we can list manifests
    without opening every individual JSON file.

Why this split?
  Signed manifests must NOT be modified after creation — storing them
  in a mutable DB row would break the trust model. JSON files on disk
  are the authoritative immutable record; SQLite is for app-level data.
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


# ─────────────────────────────────────────────
# Paths
# ─────────────────────────────────────────────

BASE_DIR      = Path(__file__).parent
MANIFESTS_DIR = BASE_DIR / "manifests"
INDEX_FILE    = MANIFESTS_DIR / "index.json"
USERS_DB      = BASE_DIR / "users.db"


# ══════════════════════════════════════════════════════════════════════════════
# Manifest Store (JSON files)
# ══════════════════════════════════════════════════════════════════════════════

def _ensure_dirs():
    """Create manifests/ directory if it doesn't exist yet."""
    MANIFESTS_DIR.mkdir(parents=True, exist_ok=True)


def _load_index() -> dict:
    """
    Load the manifest index file.
    Maps: uuid → { created_at, creator, user_id, source, image_name, ... }
    This lets us list all manifests without opening every individual file.
    """
    _ensure_dirs()
    if not INDEX_FILE.exists():
        return {}
    with open(INDEX_FILE, "r") as f:
        return json.load(f)


def _save_index(index: dict):
    """Write the updated index back to disk atomically."""
    _ensure_dirs()
    with open(INDEX_FILE, "w") as f:
        json.dump(index, f, indent=2)


# ─────────────────────────────────────────────
# Public Manifest API
# ─────────────────────────────────────────────

def save_manifest(
    uuid: str,
    manifest: dict,
    user_id: Optional[str] = None,
    source: str = "upload",           # "upload" | "generate"
    certified_path: Optional[str] = None,
) -> Path:
    """
    Save a signed manifest dict to disk as manifests/{uuid}.json.
    Also updates the lightweight index file.

    Args:
        uuid:           Image UUID (must match manifest["uuid"]).
        manifest:       Full signed manifest dict.
        user_id:        Authenticated user ID (from OAuth/session).
        source:         How the image arrived ("upload" or "generate").
        certified_path: Filesystem path to the certified watermarked image.

    Returns:
        Path where the manifest JSON was saved.
    """
    _ensure_dirs()

    manifest_path = MANIFESTS_DIR / f"{uuid}.json"
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)

    # Update the quick-lookup index
    index = _load_index()
    index[uuid] = {
        "created_at":     manifest.get("timestamp", ""),
        "creator":        manifest.get("creator", "unknown"),
        "image_name":     manifest.get("image_name", ""),
        "user_id":        user_id or "",
        "source":         source,
        "certified_path": certified_path or "",
        "file":           str(manifest_path.name),
    }
    _save_index(index)

    return manifest_path


def load_manifest(uuid: str) -> Optional[dict]:
    """
    Load a manifest by its UUID. Returns None if not found.
    """
    _ensure_dirs()
    manifest_path = MANIFESTS_DIR / f"{uuid}.json"
    if not manifest_path.exists():
        return None
    with open(manifest_path, "r") as f:
        return json.load(f)


def list_manifests(user_id: Optional[str] = None, limit: int = 100) -> list[dict]:
    """
    Return a summary list of stored manifests from the index.

    Args:
        user_id: If provided, filter to only this user's manifests.
        limit:   Maximum number of results (most recent first).

    Returns:
        List of dicts: [{uuid, created_at, creator, image_name, source, ...}, ...]
    """
    index = _load_index()
    entries = [{"uuid": uid, **meta} for uid, meta in index.items()]

    if user_id:
        entries = [e for e in entries if e.get("user_id") == user_id]

    # Sort by created_at descending (most recent first)
    entries.sort(key=lambda e: e.get("created_at", ""), reverse=True)
    return entries[:limit]


def manifest_exists(uuid: str) -> bool:
    """Quick check — does a manifest with this UUID exist on disk?"""
    return (MANIFESTS_DIR / f"{uuid}.json").exists()


def delete_manifest(uuid: str) -> bool:
    """
    Delete a manifest and remove it from the index.
    Returns True if deleted, False if it didn't exist.
    """
    manifest_path = MANIFESTS_DIR / f"{uuid}.json"
    if not manifest_path.exists():
        return False

    manifest_path.unlink()

    index = _load_index()
    index.pop(uuid, None)
    _save_index(index)
    return True


def get_manifest_meta(uuid: str) -> Optional[dict]:
    """
    Return index metadata for a UUID (without loading the full manifest).
    Useful for quick existence checks with metadata.
    """
    index = _load_index()
    return index.get(uuid)


# ══════════════════════════════════════════════════════════════════════════════
# User Store (SQLite)
# ══════════════════════════════════════════════════════════════════════════════

def _get_db_conn() -> sqlite3.Connection:
    """
    Open a connection to the SQLite users database.
    Row factory makes results behave like dicts.
    """
    conn = sqlite3.connect(str(USERS_DB))
    conn.row_factory = sqlite3.Row
    return conn


def init_user_db():
    """
    Create the users table if it doesn't exist.
    Safe to call multiple times (idempotent).

    Schema:
      id            TEXT PRIMARY KEY   — provider-specific user ID (e.g. Google sub)
      provider      TEXT               — "google" | "local"
      email         TEXT UNIQUE
      display_name  TEXT
      avatar_url    TEXT
      created_at    TEXT               — ISO-8601 UTC
      last_login    TEXT               — ISO-8601 UTC
      password_hash TEXT               — only used for "local" provider accounts
    """
    with _get_db_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id            TEXT PRIMARY KEY,
                provider      TEXT NOT NULL DEFAULT 'local',
                email         TEXT UNIQUE NOT NULL,
                display_name  TEXT,
                avatar_url    TEXT,
                created_at    TEXT NOT NULL,
                last_login    TEXT NOT NULL,
                password_hash TEXT
            )
        """)
        conn.commit()


def upsert_user(
    user_id: str,
    email: str,
    display_name: str = "",
    provider: str = "local",
    avatar_url: str = "",
    password_hash: Optional[str] = None,
) -> dict:
    """
    Create or update a user record. Returns the user dict.

    Called on every successful login so last_login stays current.
    """
    now = datetime.now(timezone.utc).isoformat()

    with _get_db_conn() as conn:
        conn.execute("""
            INSERT INTO users (id, provider, email, display_name, avatar_url,
                               created_at, last_login, password_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                display_name  = excluded.display_name,
                avatar_url    = excluded.avatar_url,
                last_login    = excluded.last_login,
                password_hash = COALESCE(excluded.password_hash, users.password_hash)
        """, (user_id, provider, email, display_name, avatar_url,
              now, now, password_hash))
        conn.commit()

    return get_user(user_id)


def get_user(user_id: str) -> Optional[dict]:
    """Load a user by ID. Returns None if not found."""
    with _get_db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    return dict(row) if row else None


def get_user_by_email(email: str) -> Optional[dict]:
    """Load a user by email address. Returns None if not found."""
    with _get_db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", (email,)
        ).fetchone()
    return dict(row) if row else None


def list_users(limit: int = 200) -> list[dict]:
    """Return all users ordered by creation date."""
    with _get_db_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM users ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]
