from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.config import Settings
from app.core.errors import AuthenticationError, ValidationError
from app.core.security import (
    constant_time_equals,
    create_access_token,
    decode_access_token,
    generate_api_key,
    generate_refresh_token,
    hash_password,
    hash_token,
    parse_api_key_prefix,
    validate_password_policy,
    verify_password,
)
from app.db.base import uuid7


def test_argon2id_password_hashing_and_verification() -> None:
    hashed = hash_password("correct-horse-battery")
    assert hashed.startswith("$argon2id$")
    assert verify_password("correct-horse-battery", hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("anything", "not-a-valid-hash") is False


def test_password_policy_rejects_weak_passwords() -> None:
    with pytest.raises(ValidationError) as short_exc:
        validate_password_policy("short123", "ada@example.com")
    assert short_exc.value.details["rule"] == "min_length"

    with pytest.raises(ValidationError) as long_exc:
        validate_password_policy("a" * 129, "ada@example.com")
    assert long_exc.value.details["rule"] == "max_length"

    with pytest.raises(ValidationError) as email_exc:
        validate_password_policy("Ada@Example.com", "ada@example.com")
    assert email_exc.value.details["rule"] == "not_email"

    with pytest.raises(ValidationError) as common_exc:
        validate_password_policy("password123", "ada@example.com")
    assert common_exc.value.details["rule"] == "common_password"

    validate_password_policy("correct-horse-battery", "ada@example.com")


def test_access_token_claims_and_expiry() -> None:
    settings = Settings(_env_file=None, jwt_secret_key="test-secret-key-32-chars-minimum!")
    user_id = uuid7()
    session_id = uuid7()

    token = create_access_token(
        user_id=user_id,
        session_id=session_id,
        is_platform_admin=True,
        settings=settings,
    )
    raw_claims = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    assert set(raw_claims.keys()) == {"sub", "sid", "jti", "iat", "exp", "adm"}

    claims = decode_access_token(token, settings)
    assert claims.user_id == user_id
    assert claims.session_id == session_id
    assert claims.is_platform_admin is True

    expired_payload = {
        **raw_claims,
        "exp": int((datetime.now(UTC) - timedelta(minutes=1)).timestamp()),
    }
    expired_token = jwt.encode(
        expired_payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(AuthenticationError) as exp_exc:
        decode_access_token(expired_token, settings)
    assert exp_exc.value.code == "token_expired"

    with pytest.raises(AuthenticationError) as bad_exc:
        decode_access_token(token + "tampered", settings)
    assert bad_exc.value.code == "unauthenticated"


def test_refresh_token_generation_and_hashing() -> None:
    raw = generate_refresh_token()
    assert len(raw) >= 40
    digest = hash_token(raw)
    assert len(digest) == 64
    assert digest == hash_token(raw)
    assert constant_time_equals("abc", "abc") is True
    assert constant_time_equals("abc", "abd") is False


def test_api_key_generation_and_prefix_parsing() -> None:
    full_key, prefix, key_hash = generate_api_key()
    assert full_key.startswith(f"tf_live_{prefix}_")
    assert len(prefix) == 8
    assert len(key_hash) == 64
    assert parse_api_key_prefix(full_key) == prefix
    assert parse_api_key_prefix("invalid_key") is None
    assert parse_api_key_prefix("tf_live_short_secret") is None
