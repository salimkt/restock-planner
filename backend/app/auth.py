"""API keys: ``rp_<prefix>_<secret>``. Only sha256(secret) is stored; lookup by prefix, constant-time compare.

The secret is 32 random bytes, so a fast hash is appropriate (no dictionary attack is possible); slow
password hashes are for low-entropy human passwords.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import ApiError
from .models import ApiKey, utcnow

KEY_PREFIX = "rp"


@dataclass(frozen=True)
class Principal:
    workspace_id: uuid.UUID
    key_prefix: str

    @property
    def actor(self) -> str:
        return f"key:{self.key_prefix}"


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_key() -> tuple[str, str, str]:
    """Return (full_key, prefix, hash)."""
    prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(32)
    return f"{KEY_PREFIX}_{prefix}_{secret}", prefix, hash_secret(secret)


def parse_key(raw: str) -> tuple[str, str] | None:
    parts = raw.strip().split("_", 2)
    if len(parts) != 3 or parts[0] != KEY_PREFIX or len(parts[1]) != 8 or len(parts[2]) < 20:
        return None
    return parts[1], parts[2]


def authenticate(session: Session, raw: str | None) -> Principal:
    if not raw:
        raise ApiError(401, "missing_api_key", "Send your workspace key in the X-API-Key header.")
    parsed = parse_key(raw)
    if parsed is None:
        raise ApiError(401, "invalid_api_key", "The API key is malformed.")
    prefix, secret = parsed
    key = session.scalar(select(ApiKey).where(ApiKey.prefix == prefix))
    if key is None or key.revoked_at is not None or not hmac.compare_digest(key.key_hash, hash_secret(secret)):
        raise ApiError(401, "invalid_api_key", "The API key is not valid.")
    now = utcnow()
    if key.last_used_at is None or (now - key.last_used_at).total_seconds() > 60:
        key.last_used_at = now  # throttled write
    return Principal(workspace_id=key.workspace_id, key_prefix=prefix)
