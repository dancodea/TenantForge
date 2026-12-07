import hashlib
import hmac
import re
import secrets
import string
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings
from app.core.errors import AuthenticationError, ValidationError
from app.db.base import uuid7

_PASSWORD_HASHER = PasswordHasher()
_COMMON_PASSWORDS_PATH = Path(__file__).with_name("common_passwords.txt")


def _load_common_passwords() -> frozenset[str]:
    if not _COMMON_PASSWORDS_PATH.exists():
        return frozenset()
    lines = _COMMON_PASSWORDS_PATH.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip().lower() for line in lines if line.strip())


COMMON_PASSWORDS: frozenset[str] = _load_common_passwords()
DUMMY_PASSWORD_HASH: str = _PASSWORD_HASHER.hash("tenantforge-dummy-constant-time-check")


@dataclass(frozen=True)
class AccessTokenClaims:
    """Decoded claims from a verified access JWT."""

    user_id: uuid.UUID
    session_id: uuid.UUID
    jti: uuid.UUID
    is_platform_admin: bool
    issued_at: datetime
    expires_at: datetime


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash in constant time."""
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def validate_password_policy(password: str, email: str) -> None:
    """Enforce password policy: >=10 chars, <=128 chars, != email, not common."""
    if len(password) < 10:
        raise ValidationError(
            "Password must be at least 10 characters long.",
            details={"field": "password", "rule": "min_length"},
        )
    if len(password) > 128:
        raise ValidationError(
            "Password must not exceed 128 characters.",
            details={"field": "password", "rule": "max_length"},
        )
    if password.strip().lower() == email.strip().lower():
        raise ValidationError(
            "Password cannot be the same as your email address.",
            details={"field": "password", "rule": "not_email"},
        )
    if password.lower() in COMMON_PASSWORDS:
        raise ValidationError(
            "Password is too common. Please choose a stronger password.",
            details={"field": "password", "rule": "common_password"},
        )


def create_access_token(
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    is_platform_admin: bool,
    settings: Settings,
) -> str:
    """Encode a short-lived HS256 JWT access token with zero org/role claims."""
    now = datetime.now(UTC)
    exp = now + timedelta(minutes=settings.access_token_expire_minutes)
    payload = {
        "sub": str(user_id),
        "sid": str(session_id),
        "jti": str(uuid7()),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "adm": is_platform_admin,
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, settings: Settings) -> AccessTokenClaims:
    """Decode and validate an access JWT."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "sid", "jti", "iat", "exp", "adm"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError(
            "Access token has expired.",
            code="token_expired",
        ) from exc
    except jwt.PyJWTError as exc:
        raise AuthenticationError(
            "Invalid access token.",
            code="unauthenticated",
        ) from exc

    try:
        return AccessTokenClaims(
            user_id=uuid.UUID(str(payload["sub"])),
            session_id=uuid.UUID(str(payload["sid"])),
            jti=uuid.UUID(str(payload["jti"])),
            is_platform_admin=bool(payload["adm"]),
            issued_at=datetime.fromtimestamp(int(payload["iat"]), tz=UTC),
            expires_at=datetime.fromtimestamp(int(payload["exp"]), tz=UTC),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise AuthenticationError(
            "Invalid access token claims.",
            code="unauthenticated",
        ) from exc


def generate_refresh_token() -> str:
    """Generate a 256-bit cryptographically random opaque refresh token."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Return lowercase SHA-256 hex digest of an opaque token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    """Compare two strings using constant-time equality."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


_API_KEY_ALPHABET = string.ascii_letters + string.digits
_API_KEY_PATTERN = re.compile(r"^tf_live_([A-Za-z0-9]{8})_([A-Za-z0-9]{32})$")


def generate_api_key() -> tuple[str, str, str]:
    """Generate an API key returning (full_key, 8-char prefix, sha256_hash)."""
    prefix = "".join(secrets.choice(_API_KEY_ALPHABET) for _ in range(8))
    secret = "".join(secrets.choice(_API_KEY_ALPHABET) for _ in range(32))
    full_key = f"tf_live_{prefix}_{secret}"
    return full_key, prefix, hash_token(full_key)


def parse_api_key_prefix(raw_key: str) -> str | None:
    """Extract the 8-character prefix from a tf_live_<8>_<32> key or return None."""
    match = _API_KEY_PATTERN.match(raw_key.strip())
    if match is None:
        return None
    return match.group(1)
