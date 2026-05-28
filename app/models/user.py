"""
app/models/user.py
------------------
User model — thin wrapper around the database.py user functions.

Provides a clean object-oriented interface for the rest of the app.
Does NOT use SQLAlchemy to keep dependencies minimal.
"""

from dataclasses import dataclass, field
from typing import Optional
from datetime import datetime, timezone
import hashlib
import os
import sys

# database module lives in provenance_system/ package
from provenance_system import database as db_engine


@dataclass
class User:
    """
    Represents an authenticated user.

    Fields match the SQLite `users` table schema exactly so we can
    trivially convert between dict ↔ User without manual mapping.
    """
    id:            str
    email:         str
    provider:      str          = "local"
    display_name:  str          = ""
    avatar_url:    str          = ""
    created_at:    str          = ""
    last_login:    str          = ""
    password_hash: Optional[str] = field(default=None, repr=False)

    # ── Factory methods ───────────────────────────────────────────────────────

    @classmethod
    def from_dict(cls, d: dict) -> "User":
        """Build a User from a database row dict."""
        return cls(
            id=d["id"],
            email=d["email"],
            provider=d.get("provider", "local"),
            display_name=d.get("display_name", ""),
            avatar_url=d.get("avatar_url", ""),
            created_at=d.get("created_at", ""),
            last_login=d.get("last_login", ""),
            password_hash=d.get("password_hash"),
        )

    @classmethod
    def get(cls, user_id: str) -> Optional["User"]:
        """Load a user by ID. Returns None if not found."""
        data = db_engine.get_user(user_id)
        return cls.from_dict(data) if data else None

    @classmethod
    def get_by_email(cls, email: str) -> Optional["User"]:
        """Load a user by email. Returns None if not found."""
        data = db_engine.get_user_by_email(email)
        return cls.from_dict(data) if data else None

    @classmethod
    def create_local(cls, email: str, password: str, display_name: str = "") -> "User":
        """
        Create a new local (email/password) account.

        The password is hashed with PBKDF2-HMAC-SHA256 before storage.
        A random 16-byte salt is generated per user.

        Args:
            email:        User's email address.
            password:     Plain-text password (never stored).
            display_name: Optional display name.

        Returns:
            Newly created User object.

        Raises:
            ValueError: If email is already registered.
        """
        existing = db_engine.get_user_by_email(email)
        if existing:
            raise ValueError(f"Email already registered: {email}")

        # Generate a unique user ID for local accounts
        user_id = "local_" + hashlib.sha256(email.encode()).hexdigest()[:16]

        # Hash password with a random salt
        salt = os.urandom(16)
        dk   = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 260_000)
        # Store as "salt_hex:hash_hex" so we can verify later
        password_hash = salt.hex() + ":" + dk.hex()

        data = db_engine.upsert_user(
            user_id=user_id,
            email=email,
            display_name=display_name or email.split("@")[0],
            provider="local",
            password_hash=password_hash,
        )
        return cls.from_dict(data)

    @classmethod
    def from_google(cls, google_info: dict) -> "User":
        """
        Create or update a user from a Google OAuth userinfo response.

        Google userinfo keys:
          sub           → unique Google user ID
          email         → verified email
          name          → full display name
          picture       → avatar URL
        """
        data = db_engine.upsert_user(
            user_id=f"google_{google_info['sub']}",
            email=google_info["email"],
            display_name=google_info.get("name", ""),
            provider="google",
            avatar_url=google_info.get("picture", ""),
        )
        return cls.from_dict(data)

    # ── Instance methods ──────────────────────────────────────────────────────

    def verify_password(self, password: str) -> bool:
        """
        Verify a plain-text password against the stored PBKDF2 hash.
        Returns False for OAuth users (they don't have a password).
        """
        if not self.password_hash or self.provider != "local":
            return False

        try:
            salt_hex, hash_hex = self.password_hash.split(":", 1)
            salt  = bytes.fromhex(salt_hex)
            dk    = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 260_000)
            return dk.hex() == hash_hex
        except Exception:
            return False

    def to_session_dict(self) -> dict:
        """
        Serialize just the fields needed for Flask session storage.
        Never include the password hash in the session.
        """
        return {
            "user_id":      self.id,
            "email":        self.email,
            "display_name": self.display_name,
            "avatar_url":   self.avatar_url,
            "provider":     self.provider,
        }

    @property
    def initials(self) -> str:
        """Return user initials for avatar fallback (e.g. 'JD' for 'John Doe')."""
        parts = (self.display_name or self.email).split()
        if len(parts) >= 2:
            return (parts[0][0] + parts[-1][0]).upper()
        return (self.display_name or self.email)[:2].upper()
