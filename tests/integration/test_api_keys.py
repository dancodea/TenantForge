from datetime import UTC, datetime, timedelta

from arq import ArqRedis
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import set_tenant_context
from app.models.api_key import ApiKey
from tests.factories import auth_headers, create_org, create_verified_user, login_as


async def test_api_key_lifecycle_scopes_last_used_and_user_only_guards(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client: Redis,
    arq_pool: ArqRedis,
) -> None:
    await create_verified_user(client, db_session, email="apikey.owner@example.com")
    tokens = await login_as(client, email="apikey.owner@example.com")
    headers = auth_headers(tokens["access_token"])

    org = await create_org(client, tokens["access_token"], name="Key Org", slug="key-org")
    org_id = org["id"]

    # Non-resource scope must be rejected
    bad_scope = await client.post(
        f"/api/v1/organizations/{org_id}/api-keys",
        json={"name": "Too powerful", "scopes": ["projects:read", "members:invite"]},
        headers=headers,
    )
    assert bad_scope.status_code == 403

    # Create a scoped API key
    create_resp = await client.post(
        f"/api/v1/organizations/{org_id}/api-keys",
        json={"name": "CI Bot", "scopes": ["projects:read", "tasks:write"]},
        headers=headers,
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    raw_key = created["key"]
    key_id = created["id"]
    assert raw_key.startswith(f"tf_live_{created['prefix']}_")

    # api_key_created notification email was queued without secret
    jobs = await arq_pool.queued_jobs()
    key_jobs = [j for j in jobs if j.kwargs.get("template_name") == "api_key_created"]
    assert len(key_jobs) == 1
    assert created["prefix"] in str(key_jobs[0].kwargs["context"]["prefix"])

    # Free plan allows 1 active API key -> 2nd create returns 402 plan_limit_reached
    limit_resp = await client.post(
        f"/api/v1/organizations/{org_id}/api-keys",
        json={"name": "Second Key", "scopes": ["projects:read"]},
        headers=headers,
    )
    assert limit_resp.status_code == 402
    assert limit_resp.json()["error"]["code"] == "plan_limit_reached"
    assert limit_resp.json()["error"]["details"]["limit"] == "api_keys"

    # List keys returns prefix only, never plaintext key
    list_resp = await client.get(f"/api/v1/organizations/{org_id}/api-keys", headers=headers)
    assert list_resp.status_code == 200
    assert len(list_resp.json()["data"]) == 1
    assert "key" not in list_resp.json()["data"][0]

    # Create a project as user first so API key (with projects:read, tasks:write) can add a task
    project = (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects",
            json={"name": "CI Project"},
            headers=headers,
        )
    ).json()

    key_headers = {"X-API-Key": raw_key}

    # API key succeeds on key-ok routes matching its scopes
    proj_list = await client.get(
        f"/api/v1/organizations/{org_id}/projects",
        headers=key_headers,
    )
    assert proj_list.status_code == 200

    task_create = await client.post(
        f"/api/v1/organizations/{org_id}/projects/{project['id']}/tasks",
        json={"title": "Automated task from CI"},
        headers=key_headers,
    )
    assert task_create.status_code == 201
    assert task_create.json()["created_by"] is None

    # Scope enforcement: key lacks projects:write and tasks:read
    assert (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects",
            json={"name": "Forbidden"},
            headers=key_headers,
        )
    ).status_code == 403
    assert (
        await client.get(
            f"/api/v1/organizations/{org_id}/tasks",
            headers=key_headers,
        )
    ).status_code == 403

    # Management and user-only routes reject API keys
    for path in (
        "/api/v1/users/me",
        f"/api/v1/organizations/{org_id}",
        f"/api/v1/organizations/{org_id}/members",
        f"/api/v1/organizations/{org_id}/api-keys",
    ):
        assert (await client.get(path, headers=key_headers)).status_code == 403

    # Verify last_used_at was populated and Redis throttle key exists
    detail_resp = await client.get(
        f"/api/v1/organizations/{org_id}/api-keys/{key_id}",
        headers=headers,
    )
    assert detail_resp.status_code == 200
    assert detail_resp.json()["last_used_at"] is not None
    assert await redis_client.exists(f"apikey:last_used:{key_id}") == 1


async def test_api_key_rotation_grace_period_expiry_and_revocation(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await create_verified_user(client, db_session, email="rotate.owner@example.com")
    tokens = await login_as(client, email="rotate.owner@example.com")
    headers = auth_headers(tokens["access_token"])

    org = await create_org(client, tokens["access_token"], name="Rotate Org", slug="rotate-org")
    org_id = org["id"]

    created = (
        await client.post(
            f"/api/v1/organizations/{org_id}/api-keys",
            json={"name": "Rotatable", "scopes": ["projects:read", "projects:write"]},
            headers=headers,
        )
    ).json()
    old_id = created["id"]
    old_key = created["key"]

    # Update name & scopes via PATCH
    patched = await client.patch(
        f"/api/v1/organizations/{org_id}/api-keys/{old_id}",
        json={"name": "Rotatable v2", "scopes": ["projects:read"]},
        headers=headers,
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Rotatable v2"
    assert patched.json()["scopes"] == ["projects:read"]

    # Rotate key -> returns new key and gives old key a 24h grace period
    rot_resp = await client.post(
        f"/api/v1/organizations/{org_id}/api-keys/{old_id}/rotate",
        headers=headers,
    )
    assert rot_resp.status_code == 200
    rotated = rot_resp.json()
    new_key = rotated["key"]
    new_id = rotated["id"]
    assert new_key != old_key

    # Both keys work during grace period
    assert (
        await client.get(
            f"/api/v1/organizations/{org_id}/projects",
            headers={"X-API-Key": old_key},
        )
    ).status_code == 200
    assert (
        await client.get(
            f"/api/v1/organizations/{org_id}/projects",
            headers={"X-API-Key": new_key},
        )
    ).status_code == 200

    # Once grace period expires, old key fails with 401 token_expired
    await set_tenant_context(db_session, org_id)
    old_row = (await db_session.execute(select(ApiKey).where(ApiKey.id == old_id))).scalar_one()
    assert old_row.expires_at is not None
    old_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    expired_resp = await client.get(
        f"/api/v1/organizations/{org_id}/projects",
        headers={"X-API-Key": old_key},
    )
    assert expired_resp.status_code == 401
    assert expired_resp.json()["error"]["code"] == "token_expired"

    # Revoke new key -> rejected immediately
    assert (
        await client.delete(
            f"/api/v1/organizations/{org_id}/api-keys/{new_id}",
            headers=headers,
        )
    ).status_code == 204

    revoked_resp = await client.get(
        f"/api/v1/organizations/{org_id}/projects",
        headers={"X-API-Key": new_key},
    )
    assert revoked_resp.status_code == 401
    assert revoked_resp.json()["error"]["code"] == "unauthenticated"
