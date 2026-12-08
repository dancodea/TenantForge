import uuid
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import Request
from redis.exceptions import RedisError

from app.core.errors import RateLimitedError, ServiceUnavailableError
from app.core.rate_limit import (
    AUTH_RATE_LIMIT_RPM,
    RateLimitResult,
    check_token_bucket,
    enforce_auth_rate_limit,
)
from app.core.usage_metering import (
    get_monthly_request_count,
    pop_dirty_usage_buckets,
    record_usage_metric,
)


def _make_request(
    *,
    client_host: str = "198.51.100.10",
    forwarded_for: str | None = None,
) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if forwarded_for is not None:
        headers.append((b"x-forwarded-for", forwarded_for.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": headers,
        "client": (client_host, 12345),
    }
    return Request(scope)


def test_rate_limit_result_to_headers_allowed_and_blocked() -> None:
    allowed = RateLimitResult(
        allowed=True,
        limit=60,
        remaining=-3,
        reset_ts=1700000060,
        retry_after=0,
    )
    assert allowed.to_headers() == {
        "X-RateLimit-Limit": "60",
        "X-RateLimit-Remaining": "0",
        "X-RateLimit-Reset": "1700000060",
    }

    blocked = RateLimitResult(
        allowed=False,
        limit=10,
        remaining=0,
        reset_ts=1700000060,
        retry_after=0,
    )
    assert blocked.to_headers() == {
        "X-RateLimit-Limit": "10",
        "X-RateLimit-Remaining": "0",
        "X-RateLimit-Reset": "1700000060",
        "Retry-After": "1",
    }


async def test_check_token_bucket_allowed_and_rejected() -> None:
    redis = MagicMock()
    redis.eval = AsyncMock(side_effect=[[1, 9, 1700000060, 0], [0, 0, 1700000060, 6]])

    res = await check_token_bucket(
        redis,
        key="rl:auth:ip:1.2.3.4",
        limit=10,
        layer="auth_ip",
        fail_closed=True,
    )
    assert res is not None
    assert res.allowed is True
    assert res.remaining == 9

    with pytest.raises(RateLimitedError) as exc_info:
        await check_token_bucket(
            redis,
            key="rl:auth:ip:1.2.3.4",
            limit=10,
            layer="auth_ip",
            fail_closed=True,
        )
    assert exc_info.value.headers["Retry-After"] == "6"
    assert exc_info.value.headers["X-RateLimit-Limit"] == "10"


async def test_check_token_bucket_fail_closed_vs_fail_open_on_redis_error() -> None:
    redis = MagicMock()
    redis.eval = AsyncMock(side_effect=RedisError("connection refused"))

    with pytest.raises(ServiceUnavailableError):
        await check_token_bucket(
            redis,
            key="rl:auth:ip:1.2.3.4",
            limit=10,
            layer="auth_ip",
            fail_closed=True,
        )

    res = await check_token_bucket(
        redis,
        key="rl:org:123",
        limit=60,
        layer="org",
        fail_closed=False,
    )
    assert res is None


async def test_enforce_auth_rate_limit_prefers_x_forwarded_for() -> None:
    redis = MagicMock()
    redis.eval = AsyncMock(return_value=[1, AUTH_RATE_LIMIT_RPM - 1, 1700000060, 0])
    req = _make_request(client_host="10.0.0.1", forwarded_for="203.0.113.9, 10.0.0.1")

    await enforce_auth_rate_limit(req, redis)

    called_key = redis.eval.call_args[0][2]
    assert called_key == "rl:auth:ip:203.0.113.9"
    assert req.state.rate_limit_headers["X-RateLimit-Limit"] == str(AUTH_RATE_LIMIT_RPM)


async def test_enforce_auth_rate_limit_uses_client_host_fallback() -> None:
    redis = MagicMock()
    redis.eval = AsyncMock(return_value=[1, 9, 1700000060, 0])
    req = _make_request(client_host="198.51.100.77")

    await enforce_auth_rate_limit(req, redis)
    assert redis.eval.call_args[0][2] == "rl:auth:ip:198.51.100.77"


async def test_usage_metering_fail_open_on_redis_error() -> None:
    redis = MagicMock()
    pipe = SimpleNamespace(
        hincrby=MagicMock(),
        expire=MagicMock(),
        sadd=MagicMock(),
        incrby=MagicMock(),
        execute=AsyncMock(side_effect=RedisError("timeout")),
    )
    redis.pipeline = MagicMock(return_value=pipe)
    redis.get = AsyncMock(side_effect=RedisError("timeout"))

    org_id = uuid.uuid4()
    await record_usage_metric(redis, org_id=org_id, metric="api_requests")
    count = await get_monthly_request_count(redis, org_id)
    assert count == 0


async def test_pop_dirty_usage_buckets_parses_and_skips_malformed() -> None:
    org_id = uuid.uuid4()
    key_id = uuid.uuid4()
    redis = MagicMock()
    redis.smembers = AsyncMock(
        return_value={
            f"{org_id}:2026-12-07:user",
            f"{org_id}:2026-12-07:{key_id}",
            "bad-member",
        }
    )
    redis.srem = AsyncMock()

    def _eval_bucket(_script: str, _numkeys: int, h_key: str) -> list[str]:
        if h_key.endswith(":user"):
            return ["api_requests", "5", "api_errors", "1"]
        return ["projects_created", "2"]

    redis.eval = AsyncMock(side_effect=_eval_bucket)

    buckets = await pop_dirty_usage_buckets(redis)
    assert len(buckets) == 2
    by_tag = {b[2]: (b[0], b[1], b[3]) for b in buckets}
    assert by_tag[None] == (org_id, date(2026, 12, 7), {"api_requests": 5, "api_errors": 1})
    assert by_tag[key_id] == (org_id, date(2026, 12, 7), {"projects_created": 2})
