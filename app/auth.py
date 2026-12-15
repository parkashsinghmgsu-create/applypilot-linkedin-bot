from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from app.database import Database
from app.models import UserAccount, UserRole

SESSION_COOKIE_NAME = "applypilot_session"
_PBKDF2_ITERATIONS = 120_000


def normalize_email(email: str) -> str:
    return email.strip().lower()


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), _PBKDF2_ITERATIONS
    ).hex()
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or "$" not in stored_hash:
        return False
    try:
        scheme, iter_s, salt, expected_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_s)
        candidate_hex = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
        ).hex()
        return hmac.compare_digest(candidate_hex, expected_hex)
    except Exception:
        return False


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class AuthService:
    """Handles Super Admin bootstrapping, password verification, and session tokens."""

    def __init__(
        self,
        db: Database,
        super_admin_email: str = "ravirko@gmail.com",
        super_admin_password: str = "",
        session_ttl_hours: int = 168,
    ) -> None:
        self.db = db
        self.super_admin_email = normalize_email(super_admin_email)
        self.session_ttl_hours = max(1, session_ttl_hours)
        self.ensure_super_admin(super_admin_password)

    def ensure_super_admin(self, bootstrap_password: str = "") -> None:
        pw_hash = hash_password(bootstrap_password) if bootstrap_password else None
        self.db.upsert_user(
            email=self.super_admin_email,
            role=UserRole.SUPER_ADMIN,
            password_hash=pw_hash,
            force_role=True,
        )

    def needs_setup(self) -> bool:
        record = self.db.get_user_auth(self.super_admin_email)
        return record is None or not record["password_hash"]

    def setup_super_admin(self, email: str, password: str) -> UserAccount:
        norm = normalize_email(email)
        if norm != self.super_admin_email:
            raise PermissionError(
                f"Initial setup is restricted to Super Admin ({self.super_admin_email})."
            )
        if not self.needs_setup():
            raise ValueError("Super Admin password is already configured. Please log in.")
        self.db.upsert_user(
            email=norm,
            role=UserRole.SUPER_ADMIN,
            password_hash=hash_password(password),
            force_role=True,
        )
        user = self.db.get_user(norm)
        assert user is not None
        return user

    def authenticate(self, email: str, password: str) -> UserAccount | None:
        norm = normalize_email(email)
        rec = self.db.get_user_auth(norm)
        if not rec or not rec["is_active"] or not rec["password_hash"]:
            return None
        if not verify_password(password, rec["password_hash"]):
            return None
        return self.db.get_user(norm)

    def create_session(self, email: str) -> str:
        raw_token = secrets.token_urlsafe(32)
        expires_at = (
            datetime.now(timezone.utc) + timedelta(hours=self.session_ttl_hours)
        ).isoformat()
        self.db.create_session(
            token_hash=hash_session_token(raw_token),
            email=normalize_email(email),
            expires_at=expires_at,
        )
        return raw_token

    def get_user_for_token(self, raw_token: str | None) -> UserAccount | None:
        if not raw_token:
            return None
        token_hash = hash_session_token(raw_token)
        session = self.db.get_session(token_hash)
        if not session:
            return None
        try:
            exp = datetime.fromisoformat(session["expires_at"])
            if exp <= datetime.now(timezone.utc):
                self.db.delete_session(token_hash)
                return None
        except Exception:
            return None
        user = self.db.get_user(session["email"])
        if not user or not user.is_active:
            return None
        return user

    def revoke_token(self, raw_token: str | None) -> None:
        if raw_token:
            self.db.delete_session(hash_session_token(raw_token))

    def create_or_update_user(
        self, email: str, password: str, role: UserRole
    ) -> UserAccount:
        norm = normalize_email(email)
        if norm == self.super_admin_email:
            role = UserRole.SUPER_ADMIN
        self.db.upsert_user(
            email=norm,
            role=role,
            password_hash=hash_password(password),
            force_role=True,
        )
        user = self.db.get_user(norm)
        assert user is not None
        return user

    def delete_user(self, email: str) -> bool:
        norm = normalize_email(email)
        if norm == self.super_admin_email:
            raise PermissionError("Cannot remove the primary Super Admin account.")
        return self.db.delete_user(norm)
