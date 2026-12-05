import time
import uuid

from app.core.config import Settings
from app.core.errors import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    PlanLimitError,
    RateLimitedError,
    UnprocessableError,
    ValidationError,
)
from app.db.base import uuid7


def test_uuid7_format_and_ordering() -> None:
    first = uuid7()
    time.sleep(0.002)
    second = uuid7()

    assert isinstance(first, uuid.UUID)
    assert first.version == 7
    assert first.variant == uuid.RFC_4122
    assert second.version == 7
    assert first < second


def test_error_subclasses_status_and_codes() -> None:
    assert ValidationError().status_code == 400
    assert ValidationError().code == "validation_error"
    assert AuthenticationError().status_code == 401
    assert PlanLimitError().status_code == 402
    assert PermissionDeniedError().status_code == 403
    assert NotFoundError().status_code == 404
    assert ConflictError().status_code == 409
    assert UnprocessableError().status_code == 422

    rate_err = RateLimitedError(retry_after=15)
    assert rate_err.status_code == 429
    assert rate_err.code == "rate_limited"
    assert rate_err.headers["Retry-After"] == "15"


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.app_name == "TenantForge"
    assert settings.jwt_algorithm == "HS256"
    assert settings.access_token_expire_minutes == 15
    assert settings.refresh_token_expire_days == 30
