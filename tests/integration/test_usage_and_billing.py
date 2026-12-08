import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.usage_metering import monthly_quota_key
from app.db.session import set_tenant_context
from app.models.subscription import Subscription
from app.models.usage_daily import UsageDaily
from app.workers.tasks import flush_usage_to_db, roll_expired_subscriptions
from tests.factories import auth_headers, create_org, create_verified_user, login_as


def _session_factory_for(db_session: AsyncSession):
    @asynccontextmanager
    async def _factory() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    return _factory


async def _bootstrap_owner_and_org(
    client: AsyncClient,
    db_session: AsyncSession,
    *,
    email: str = "billing.owner@example.com",
    slug: str = "billing-org",
) -> tuple[dict[str, str], str]:
    await create_verified_user(client, db_session, email=email)
    tokens = await login_as(client, email=email)
    org = await create_org(client, tokens["access_token"], name="Billing Org", slug=slug)
    return tokens, str(org["id"])


async def test_auth_endpoint_ip_rate_limit_returns_429_after_10_requests(
    client: AsyncClient,
) -> None:
    headers = {"X-Forwarded-For": "203.0.113.55"}
    for idx in range(10):
        resp = await client.post(
            "/api/v1/auth/forgot-password",
            json={"email": f"nobody{idx}@example.com"},
            headers=headers,
        )
        assert resp.status_code == 202
        assert resp.headers["X-RateLimit-Limit"] == "10"

    blocked = await client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "nobody10@example.com"},
        headers=headers,
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert int(blocked.headers["Retry-After"]) >= 1

    # Different client IP still gets full allowance
    other_ip = await client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "other@example.com"},
        headers={"X-Forwarded-For": "203.0.113.99"},
    )
    assert other_ip.status_code == 202


async def test_free_plan_burst_100_requests_allows_60_then_429_and_meters_60(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client: Redis,
) -> None:
    tokens, org_id = await _bootstrap_owner_and_org(client, db_session, slug="burst-org")
    headers = auth_headers(tokens["access_token"])

    statuses: list[int] = []
    ok_remaining: list[int] = []
    for _ in range(100):
        resp = await client.get(f"/api/v1/organizations/{org_id}/projects", headers=headers)
        statuses.append(resp.status_code)
        if resp.status_code == 200:
            assert resp.headers["X-RateLimit-Limit"] == "60"
            ok_remaining.append(int(resp.headers["X-RateLimit-Remaining"]))
        else:
            assert resp.status_code == 429
            assert resp.json()["error"]["code"] == "rate_limited"
            assert int(resp.headers["Retry-After"]) >= 1

    ok_count = statuses.count(200)
    assert 60 <= ok_count <= 68
    assert statuses.count(429) == 100 - ok_count
    assert ok_remaining[0] == 59
    assert 0 in ok_remaining

    # Reset only the rate-limit key so we can inspect usage via the API
    await redis_client.delete(f"rl:org:{org_id}")
    usage_resp = await client.get(f"/api/v1/organizations/{org_id}/usage", headers=headers)
    assert usage_resp.status_code == 200
    assert usage_resp.json()["totals"]["api_requests"] == ok_count
    assert usage_resp.json()["totals"]["api_errors"] == 0


async def test_api_key_rate_limit_is_half_of_org_plan_rpm(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    tokens, org_id = await _bootstrap_owner_and_org(client, db_session, slug="key-rl-org")
    owner_headers = auth_headers(tokens["access_token"])

    key_resp = await client.post(
        f"/api/v1/organizations/{org_id}/api-keys",
        json={"name": "Burst Key", "scopes": ["projects:read", "usage:read"]},
        headers=owner_headers,
    )
    assert key_resp.status_code == 201
    api_key = key_resp.json()["key"]

    # Free plan = 60 rpm => per-key limit = 30 rpm (1 call already consumed creating the key)
    key_statuses: list[int] = []
    for _ in range(35):
        resp = await client.get(
            f"/api/v1/organizations/{org_id}/projects",
            headers={"X-API-Key": api_key},
        )
        key_statuses.append(resp.status_code)
        if resp.status_code == 200:
            assert resp.headers["X-RateLimit-Limit"] == "30"

    assert key_statuses.count(200) == 30
    assert key_statuses.count(429) == 5

    # Org bucket still has remaining capacity for user sessions
    user_resp = await client.get(f"/api/v1/organizations/{org_id}/usage", headers=owner_headers)
    assert user_resp.status_code == 200
    assert user_resp.headers["X-RateLimit-Limit"] == "60"


async def test_usage_endpoints_and_worker_rollup_to_usage_daily(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client: Redis,
) -> None:
    tokens, org_id = await _bootstrap_owner_and_org(client, db_session, slug="usage-org")
    owner_headers = auth_headers(tokens["access_token"])

    # Create API key (user request #1)
    key_resp = await client.post(
        f"/api/v1/organizations/{org_id}/api-keys",
        json={"name": "Metered Key", "scopes": ["projects:write", "tasks:write", "usage:read"]},
        headers=owner_headers,
    )
    assert key_resp.status_code == 201
    api_key_id = key_resp.json()["id"]
    api_key = key_resp.json()["key"]

    # Create project via API key (api_requests +1, projects_created +1)
    proj_resp = await client.post(
        f"/api/v1/organizations/{org_id}/projects",
        json={"name": "Metered Project"},
        headers={"X-API-Key": api_key},
    )
    assert proj_resp.status_code == 201
    project_id = proj_resp.json()["id"]

    # Create task via user JWT (api_requests +1, tasks_created +1)
    task_resp = await client.post(
        f"/api/v1/organizations/{org_id}/projects/{project_id}/tasks",
        json={"title": "Metered Task"},
        headers=owner_headers,
    )
    assert task_resp.status_code == 201

    # Trigger 404 inside handler (api_requests +1, api_errors +1)
    missing_resp = await client.get(
        f"/api/v1/organizations/{org_id}/projects/{uuid.uuid4()}",
        headers=owner_headers,
    )
    assert missing_resp.status_code == 404

    # Validate /usage/daily strict query params & range validation
    bad_query = await client.get(
        f"/api/v1/organizations/{org_id}/usage/daily?bogus=1",
        headers=owner_headers,
    )
    assert bad_query.status_code == 400

    today = datetime.now(UTC).date()
    bad_range = await client.get(
        f"/api/v1/organizations/{org_id}/usage/daily"
        f"?start_date={today.isoformat()}&end_date={(today - timedelta(days=1)).isoformat()}",
        headers=owner_headers,
    )
    assert bad_range.status_code == 400

    # Check live unflushed totals before worker rollup
    monthly_before = await client.get(
        f"/api/v1/organizations/{org_id}/usage",
        headers=owner_headers,
    )
    assert monthly_before.status_code == 200
    totals_before = monthly_before.json()["totals"]
    assert totals_before == {
        "api_requests": 6,
        "api_errors": 3,
        "projects_created": 1,
        "tasks_created": 1,
    }

    # Flush Redis buckets into usage_daily via worker helper
    flushed_count = await flush_usage_to_db(redis_client, _session_factory_for(db_session))
    assert flushed_count >= 4

    await set_tenant_context(db_session, uuid.UUID(org_id))
    rows = (
        (await db_session.execute(select(UsageDaily).where(UsageDaily.org_id == uuid.UUID(org_id))))
        .scalars()
        .all()
    )
    assert len(rows) >= 4

    # Subsequent API reads combine persisted DB rows + new unflushed Redis without double counting
    by_key = await client.get(
        f"/api/v1/organizations/{org_id}/usage/by-api-key",
        headers={"X-API-Key": api_key},
    )
    assert by_key.status_code == 200
    key_entries = {item["api_key_id"]: item for item in by_key.json()["data"]}
    assert key_entries[api_key_id]["name"] == "Metered Key"
    assert key_entries[api_key_id]["totals"]["projects_created"] == 1

    daily = await client.get(
        f"/api/v1/organizations/{org_id}/usage/daily"
        f"?start_date={today.isoformat()}&end_date={today.isoformat()}",
        headers=owner_headers,
    )
    assert daily.status_code == 200
    assert len(daily.json()["data"]) == 1
    assert daily.json()["data"][0]["api_requests"] >= 5

    # Second flush exercises ON CONFLICT DO UPDATE (upsert increment)
    flushed_again = await flush_usage_to_db(redis_client, _session_factory_for(db_session))
    assert flushed_again >= 1

    limits = await client.get(
        f"/api/v1/organizations/{org_id}/limits",
        headers={"X-API-Key": api_key},
    )
    assert limits.status_code == 200
    limits_body = limits.json()
    assert limits_body["plan_code"] == "free"
    assert limits_body["projects"]["limit"] == 3
    assert limits_body["projects"]["current"] == 1
    assert limits_body["requests_per_month"]["limit"] == 10_000


async def test_monthly_request_quota_returns_402_but_exempts_billing_and_usage(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client: Redis,
) -> None:
    tokens, org_id = await _bootstrap_owner_and_org(client, db_session, slug="quota-org")
    headers = auth_headers(tokens["access_token"])

    month_str = datetime.now(UTC).date().isoformat()[:7]
    await redis_client.set(monthly_quota_key(uuid.UUID(org_id), month_str), "10000")

    blocked = await client.get(f"/api/v1/organizations/{org_id}/projects", headers=headers)
    assert blocked.status_code == 402
    assert blocked.json()["error"]["code"] == "plan_limit_reached"
    assert blocked.json()["error"]["details"]["limit"] == "requests_per_month"

    # Exempt endpoints still work so org can inspect usage/limits and upgrade
    assert (
        await client.get(f"/api/v1/organizations/{org_id}/limits", headers=headers)
    ).status_code == 200
    assert (
        await client.get(f"/api/v1/organizations/{org_id}/usage", headers=headers)
    ).status_code == 200
    assert (
        await client.put(
            f"/api/v1/organizations/{org_id}/subscription",
            json={"plan_code": "pro"},
            headers=headers,
        )
    ).status_code == 200

    # After upgrading to Pro (500,000 monthly limit), normal endpoints succeed again
    unblocked = await client.get(f"/api/v1/organizations/{org_id}/projects", headers=headers)
    assert unblocked.status_code == 200


async def test_subscription_lifecycle_downgrade_violations_cancel_resume_and_rollover(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    tokens, org_id = await _bootstrap_owner_and_org(client, db_session, slug="sub-org")
    headers = auth_headers(tokens["access_token"])

    # API key cannot access billing endpoints
    key_resp = await client.post(
        f"/api/v1/organizations/{org_id}/api-keys",
        json={"name": "Billing Denied Key", "scopes": ["projects:read", "usage:read"]},
        headers=headers,
    )
    api_key = key_resp.json()["key"]
    assert (
        await client.get(
            f"/api/v1/organizations/{org_id}/subscription",
            headers={"X-API-Key": api_key},
        )
    ).status_code == 403

    # Initial Free subscription cannot be cancelled
    sub_get = await client.get(f"/api/v1/organizations/{org_id}/subscription", headers=headers)
    assert sub_get.status_code == 200
    assert sub_get.json()["plan"]["code"] == "free"
    assert sub_get.json()["status"] == "active"

    cancel_free = await client.post(
        f"/api/v1/organizations/{org_id}/subscription/cancel",
        headers=headers,
    )
    assert cancel_free.status_code == 409

    # Upgrade to Pro
    up_pro = await client.put(
        f"/api/v1/organizations/{org_id}/subscription",
        json={"plan_code": "pro"},
        headers=headers,
    )
    assert up_pro.status_code == 200
    assert up_pro.json()["plan"]["code"] == "pro"
    assert up_pro.headers["X-RateLimit-Limit"] == "60"  # resolved pre-upgrade; next call is 600

    # Same-plan PUT fails with 409
    same_plan = await client.put(
        f"/api/v1/organizations/{org_id}/subscription",
        json={"plan_code": "pro"},
        headers=headers,
    )
    assert same_plan.status_code == 409

    # Create 4 projects (Pro allows 100, Free allows 3) -> verify 600 rpm header on Pro
    created_project_ids: list[str] = []
    for idx in range(4):
        p = await client.post(
            f"/api/v1/organizations/{org_id}/projects",
            json={"name": f"Pro Project {idx}"},
            headers=headers,
        )
        assert p.status_code == 201
        assert p.headers["X-RateLimit-Limit"] == "600"
        created_project_ids.append(p.json()["id"])

    # Downgrade to Free blocked with 409 and violations payload
    blocked_down = await client.put(
        f"/api/v1/organizations/{org_id}/subscription",
        json={"plan_code": "free"},
        headers=headers,
    )
    assert blocked_down.status_code == 409
    violations = blocked_down.json()["error"]["details"]["violations"]
    assert {"limit": "projects", "current": 4, "max": 3} in violations

    # Delete 1 project -> downgrade succeeds
    del_resp = await client.delete(
        f"/api/v1/organizations/{org_id}/projects/{created_project_ids[-1]}",
        headers=headers,
    )
    assert del_resp.status_code == 204
    ok_down = await client.put(
        f"/api/v1/organizations/{org_id}/subscription",
        json={"plan_code": "free"},
        headers=headers,
    )
    assert ok_down.status_code == 200
    assert ok_down.json()["plan"]["code"] == "free"

    # Upgrade back to Pro, cancel, fail double-cancel, resume, fail double-resume
    assert (
        await client.put(
            f"/api/v1/organizations/{org_id}/subscription",
            json={"plan_code": "pro"},
            headers=headers,
        )
    ).status_code == 200

    cancelled = await client.post(
        f"/api/v1/organizations/{org_id}/subscription/cancel",
        headers=headers,
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["cancel_at_period_end"] is True

    assert (
        await client.post(
            f"/api/v1/organizations/{org_id}/subscription/cancel",
            headers=headers,
        )
    ).status_code == 409

    resumed = await client.post(
        f"/api/v1/organizations/{org_id}/subscription/resume",
        headers=headers,
    )
    assert resumed.status_code == 200
    assert resumed.json()["cancel_at_period_end"] is False

    assert (
        await client.post(
            f"/api/v1/organizations/{org_id}/subscription/resume",
            headers=headers,
        )
    ).status_code == 409

    # Test daily rollover for expired non-cancelled Pro, then cancelled Pro -> Free
    await set_tenant_context(db_session, uuid.UUID(org_id))
    active_sub = (
        await db_session.execute(
            select(Subscription).where(
                Subscription.org_id == uuid.UUID(org_id),
                Subscription.status == "active",
            )
        )
    ).scalar_one()
    old_end = datetime.now(UTC) - timedelta(hours=1)
    active_sub.current_period_end = old_end
    await db_session.flush()

    rolled = await roll_expired_subscriptions(db_session)
    assert rolled == 1
    await db_session.refresh(active_sub)
    assert active_sub.status == "active"
    assert active_sub.current_period_start == old_end
    assert active_sub.current_period_end > old_end

    # Now schedule cancellation and expire period -> reverts to Free
    assert (
        await client.post(
            f"/api/v1/organizations/{org_id}/subscription/cancel",
            headers=headers,
        )
    ).status_code == 200
    await set_tenant_context(db_session, uuid.UUID(org_id))
    active_sub.current_period_end = datetime.now(UTC) - timedelta(minutes=5)
    await db_session.flush()

    rolled_cancel = await roll_expired_subscriptions(db_session)
    assert rolled_cancel == 1

    final_sub = await client.get(f"/api/v1/organizations/{org_id}/subscription", headers=headers)
    assert final_sub.status_code == 200
    assert final_sub.json()["plan"]["code"] == "free"
    assert final_sub.json()["cancel_at_period_end"] is False
