from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import SYSTEM_ROLES
from app.db.session import set_tenant_context
from app.models.membership import Membership
from app.models.organization import Organization
from app.models.role import Role
from app.models.user import User
from tests.factories import auth_headers, create_org, create_user, create_verified_user, login_as


async def test_unverified_user_cannot_create_organization(client: AsyncClient) -> None:
    await create_user(client, email="unverified@example.com")
    tokens = await login_as(client, email="unverified@example.com")

    resp = await client.post(
        "/api/v1/organizations",
        json={"name": "Blocked Org"},
        headers=auth_headers(tokens["access_token"]),
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "email_not_verified"


async def test_create_organization_seeds_roles_subscription_and_membership(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await create_verified_user(client, db_session, email="owner@example.com")
    tokens = await login_as(client, email="owner@example.com")

    org = await create_org(client, tokens["access_token"], name="Acme Corporation")
    assert org["name"] == "Acme Corporation"
    assert org["slug"] == "acme-corporation"
    assert org["plan"]["code"] == "free"
    assert org["role"] == "owner"

    # Duplicate slug returns 409
    dup_resp = await client.post(
        "/api/v1/organizations",
        json={"name": "Another Acme", "slug": "acme-corporation"},
        headers=auth_headers(tokens["access_token"]),
    )
    assert dup_resp.status_code == 409
    assert dup_resp.json()["error"]["code"] == "conflict"

    # Verify all 4 system roles were seeded under RLS
    await set_tenant_context(db_session, org["id"])
    roles = (await db_session.execute(select(Role).where(Role.org_id == org["id"]))).scalars().all()
    assert {r.name for r in roles} == set(SYSTEM_ROLES.keys())
    assert all(r.is_system for r in roles)


async def test_list_my_organizations_and_get_update_settings(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client: Redis,
) -> None:
    await create_verified_user(client, db_session, email="builder@example.com")
    tokens = await login_as(client, email="builder@example.com")
    headers = auth_headers(tokens["access_token"])

    org = await create_org(client, tokens["access_token"], name="Builder Labs", slug="builder-labs")
    org_id = org["id"]

    # GET /users/me/organizations
    my_orgs_resp = await client.get("/api/v1/users/me/organizations", headers=headers)
    assert my_orgs_resp.status_code == 200
    my_orgs = my_orgs_resp.json()["data"]
    assert len(my_orgs) == 1
    assert my_orgs[0]["org_id"] == org_id
    assert my_orgs[0]["role_name"] == "owner"
    assert my_orgs[0]["plan_code"] == "free"

    # GET /organizations/{org_id} populates RBAC cache in Redis
    get_resp = await client.get(f"/api/v1/organizations/{org_id}", headers=headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["slug"] == "builder-labs"
    cached_keys = [k async for k in redis_client.scan_iter(match=f"rbac:perms:{org_id}:*")]
    assert len(cached_keys) == 1

    # PATCH /organizations/{org_id}
    patch_resp = await client.patch(
        f"/api/v1/organizations/{org_id}",
        json={"name": "Builder Labs Inc", "slug": "builder-inc"},
        headers=headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["name"] == "Builder Labs Inc"
    assert patch_resp.json()["slug"] == "builder-inc"

    # GET & PATCH settings
    settings_get = await client.get(f"/api/v1/organizations/{org_id}/settings", headers=headers)
    assert settings_get.status_code == 200
    assert settings_get.json()["timezone"] == "UTC"

    bad_tz = await client.patch(
        f"/api/v1/organizations/{org_id}/settings",
        json={"timezone": "Not/A_Timezone"},
        headers=headers,
    )
    assert bad_tz.status_code == 400

    bad_role = await client.patch(
        f"/api/v1/organizations/{org_id}/settings",
        json={"default_role": "owner"},
        headers=headers,
    )
    assert bad_role.status_code == 422

    settings_patch = await client.patch(
        f"/api/v1/organizations/{org_id}/settings",
        json={
            "default_role": "viewer",
            "allowed_email_domains": ["Example.COM", "corp.io"],
            "timezone": "Africa/Lagos",
        },
        headers=headers,
    )
    assert settings_patch.status_code == 200
    assert settings_patch.json() == {
        "default_role": "viewer",
        "allowed_email_domains": ["example.com", "corp.io"],
        "timezone": "Africa/Lagos",
    }


async def test_rbac_permission_denied_and_suspended_organization(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await create_verified_user(client, db_session, email="owner2@example.com")
    owner_tokens = await login_as(client, email="owner2@example.com")
    org = await create_org(client, owner_tokens["access_token"], name="RBAC Org")
    org_id = org["id"]

    # Add a second user directly with viewer role
    await create_verified_user(client, db_session, email="viewer@example.com")
    viewer_user = (
        await db_session.execute(select(User).where(User.email == "viewer@example.com"))
    ).scalar_one()
    await set_tenant_context(db_session, org_id)
    viewer_role = (
        await db_session.execute(select(Role).where(Role.org_id == org_id, Role.name == "viewer"))
    ).scalar_one()
    db_session.add(
        Membership(org_id=org_id, user_id=viewer_user.id, role_id=viewer_role.id, status="active")
    )
    await db_session.commit()

    viewer_tokens = await login_as(client, email="viewer@example.com")
    viewer_headers = auth_headers(viewer_tokens["access_token"])

    # Viewer can read org, cannot update org
    viewer_get = await client.get(f"/api/v1/organizations/{org_id}", headers=viewer_headers)
    assert viewer_get.status_code == 200
    denied = await client.patch(
        f"/api/v1/organizations/{org_id}",
        json={"name": "Hacked"},
        headers=viewer_headers,
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "permission_denied"
    assert denied.json()["error"]["details"]["required"] == "org:update"

    # Suspend org -> returns 403 organization_suspended
    org_row = (
        await db_session.execute(select(Organization).where(Organization.id == org_id))
    ).scalar_one()
    org_row.status = "suspended"
    await db_session.commit()

    suspended = await client.get(f"/api/v1/organizations/{org_id}", headers=viewer_headers)
    assert suspended.status_code == 403
    assert suspended.json()["error"]["code"] == "organization_suspended"


async def test_delete_organization_and_delete_account_protection(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client: Redis,
) -> None:
    await create_verified_user(client, db_session, email="cleanup@example.com")
    tokens = await login_as(client, email="cleanup@example.com")
    headers = auth_headers(tokens["access_token"])

    org = await create_org(client, tokens["access_token"], name="Temp Org", slug="temp-org")
    org_id = org["id"]

    # Deleting user while owning an org is blocked with 409
    blocked_user_del = await client.delete("/api/v1/users/me", headers=headers)
    assert blocked_user_del.status_code == 409
    assert blocked_user_del.json()["error"]["code"] == "conflict"

    # Wrong slug confirmation fails with 400
    wrong_slug = await client.request(
        "DELETE",
        f"/api/v1/organizations/{org_id}",
        json={"slug": "wrong-slug"},
        headers=headers,
    )
    assert wrong_slug.status_code == 400

    # Correct slug deletes org and drops RBAC cache
    await client.get(f"/api/v1/organizations/{org_id}", headers=headers)
    del_org = await client.request(
        "DELETE",
        f"/api/v1/organizations/{org_id}",
        json={"slug": "temp-org"},
        headers=headers,
    )
    assert del_org.status_code == 204
    cached_keys = [k async for k in redis_client.scan_iter(match=f"rbac:perms:{org_id}:*")]
    assert cached_keys == []

    # Deleted org returns 404 and disappears from /users/me/organizations
    assert (await client.get(f"/api/v1/organizations/{org_id}", headers=headers)).status_code == 404
    orgs_after = await client.get("/api/v1/users/me/organizations", headers=headers)
    assert orgs_after.json()["data"] == []

    # Now deleting user account succeeds and immediately revokes session
    user_del = await client.delete("/api/v1/users/me", headers=headers)
    assert user_del.status_code == 204
    assert (await client.get("/api/v1/users/me", headers=headers)).status_code == 401
