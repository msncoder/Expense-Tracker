"""Password hashing (Argon2id), JWT access tokens, and refresh token helpers."""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
import jwt
from jwt import InvalidTokenError

from app.core.config import settings
from app.core.exceptions import UnauthorizedException

_password_hasher = PasswordHasher()


def _hash_password_sync(plain_password: str) -> str:
    return _password_hasher.hash(plain_password)


def _verify_password_sync(plain_password: str, password_hash: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


async def hash_password(plain_password: str) -> str:
    """Hash a password with Argon2 off the asyncio event loop."""
    return await asyncio.to_thread(_hash_password_sync, plain_password)


async def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2 hash off the asyncio event loop."""
    return await asyncio.to_thread(_verify_password_sync, plain_password, password_hash)


def create_access_token(user_id: uuid.UUID, email: str) -> str:
    """Create a short-lived signed JWT access token (15 minutes by default)."""
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "email": email,
        "type": "access",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return jwt.encode(
        payload,
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and validate a JWT access token, raising 401 on any failure."""
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["sub", "exp", "iat", "type"]},
        )
    except InvalidTokenError as exc:
        raise UnauthorizedException(
            message="Invalid or expired access token",
            code="INVALID_TOKEN",
        ) from exc

    if payload.get("type") != "access":
        raise UnauthorizedException(
            message="Invalid token type",
            code="INVALID_TOKEN",
        )

    try:
        uuid.UUID(str(payload["sub"]))
    except (KeyError, ValueError) as exc:
        raise UnauthorizedException(
            message="Invalid token subject",
            code="INVALID_TOKEN",
        ) from exc

    return payload


def generate_refresh_token() -> str:
    """Generate a cryptographically secure opaque refresh token."""
    return secrets.token_urlsafe(48)


def hash_token(raw_token: str) -> str:
    """Return deterministic SHA-256 hex digest for storing tokens safely in DB."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def refresh_token_expiry() -> datetime:
    """Return UTC expiration timestamp for a newly issued refresh token."""
    return datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
